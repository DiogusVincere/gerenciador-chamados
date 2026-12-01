import csv
import io
import json
import os
import shutil
import socket
import sqlite3
import base64
from contextlib import closing
from datetime import datetime
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import qrcode
from openpyxl import Workbook

from app.config_loader import ensure_data_directories, load_config
from app.database import get_connection, now_iso


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def export_layouts(template_id: Optional[int] = None) -> Dict[str, Any]:
    conn = get_connection()
    try:
        if template_id:
            rows = conn.execute("SELECT * FROM ticket_templates WHERE id = ?", (template_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ticket_templates ORDER BY sort_order ASC, id ASC").fetchall()

        templates = []
        for row in rows:
            item = dict(row)
            item["structure"] = json.loads(item.pop("structure_json") or "{}")
            templates.append(item)

        type_rows = conn.execute("SELECT * FROM entity_types ORDER BY sort_order ASC, id ASC").fetchall()
        entity_types = []
        for row in type_rows:
            item = dict(row)
            item["fields"] = json.loads(item.pop("fields_schema") or "[]")
            item["statuses"] = json.loads(item.pop("statuses_schema") or "[]")
            entity_types.append(item)

        payload = {
            "format": "gerenciador-chamados-layouts",
            "version": 1,
            "exported_at": now_iso(),
            "ticket_templates": templates,
            "entity_types": entity_types,
        }
        filename = f"layout_chamado_{template_id}.json" if template_id else "layouts_e_tipos_ativos.json"
        return {"filename": filename, "content": _json_bytes(payload)}
    finally:
        conn.close()


def _validate_entity_type(item: Dict[str, Any]) -> None:
    fields = item.get("fields")
    statuses = item.get("statuses")
    if fields is None:
        fields = json.loads(item.get("fields_schema") or "[]")
    if statuses is None:
        statuses = json.loads(item.get("statuses_schema") or "[]")
    if not isinstance(fields, list) or not isinstance(statuses, list):
        raise ValueError("Tipo de ativo possui campos ou status em formato inválido.")
    for field in fields:
        if not isinstance(field, dict) or not str(field.get("key", "")).strip():
            raise ValueError("Existe um campo de ativo sem identificador válido.")
    for status in statuses:
        if not isinstance(status, dict) or not str(status.get("key", "")).strip():
            raise ValueError("Existe um status de ativo sem identificador válido.")


def _unique_keys(items: Any, key: str, label: str) -> set[str]:
    if not isinstance(items, list):
        raise ValueError(f"A lista de {label} é inválida.")
    keys = set()
    for item in items:
        value = item.get(key) if isinstance(item, dict) else None
        if not isinstance(value, str) or not value.strip() or value in keys:
            raise ValueError(f"Cada item de {label} precisa de um identificador único.")
        keys.add(value)
    return keys


def _validate_template(item: Dict[str, Any]) -> None:
    structure = item.get("structure")
    if structure is None:
        structure = json.loads(item.get("structure_json") or "{}")
    if not isinstance(structure, dict):
        raise ValueError("Modelo de chamado possui estrutura inválida.")
    for list_key in ("required_asset_types", "expected_asset_roles"):
        values = structure.get(list_key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("Tipos ou papéis de ativos inválidos no modelo.")

    phases = structure.get("phases", [])
    _unique_keys(phases, "id", "fases")
    for phase in phases:
        tasks, fields, rules = (phase.get(key, []) for key in ("tasks", "fields", "rules"))
        _unique_keys(tasks, "id", "tarefas")
        field_keys = _unique_keys(fields, "key", "campos")
        _unique_keys(rules, "id", "regras")
        if any(not isinstance(task.get("label"), str) or not task["label"].strip() for task in tasks):
            raise ValueError("Informe o nome de cada tarefa do modelo.")
        valid_field_types = {"text", "number", "date", "select", "boolean", "textarea", "hierarchy_select", "person"}
        for field in fields:
            if field.get("field_type") not in valid_field_types:
                raise ValueError("O modelo contém um tipo de campo inválido.")
        for rule in rules:
            for reference in ("set_holder_from_field", "set_hierarchy_from_field", "copy_from_phase_field"):
                field = rule.get(reference)
                if field and field not in field_keys and not (reference == "set_holder_from_field" and field == "__CLEAR__"):
                    raise ValueError("Uma regra aponta para um campo que não existe na sua fase.")


def import_layouts(raw_json: bytes) -> Dict[str, Any]:
    try:
        payload = json.loads(raw_json.decode("utf-8-sig"))
    except Exception:
        raise ValueError("Arquivo JSON inválido.")

    if not isinstance(payload, dict):
        raise ValueError("O pacote deve conter os modelos e tipos de ativo.")

    templates = payload.get("ticket_templates", [])
    entity_types = payload.get("entity_types", [])
    if not isinstance(templates, list) or not isinstance(entity_types, list):
        raise ValueError("Estrutura JSON incompatível: ticket_templates e entity_types devem ser listas.")

    ts = now_iso()
    template_count = 0
    type_count = 0
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in entity_types:
            if not isinstance(item, dict) or not item.get("slug") or not item.get("name"):
                raise ValueError("Cada item importado precisa de um nome e um identificador.")
            _validate_entity_type(item)
            fields = item.get("fields", json.loads(item.get("fields_schema", "[]")))
            statuses = item.get("statuses", json.loads(item.get("statuses_schema", "[]")))
            existing = conn.execute("SELECT id FROM entity_types WHERE slug = ?", (str(item["slug"]),)).fetchone()
            if existing:
                allowed_statuses = {status["key"] for status in statuses}
                used_statuses = {row["status_key"] for row in conn.execute(
                    "SELECT DISTINCT status_key FROM assets WHERE type_id = ?", (existing["id"],),
                )}
                if used_statuses - allowed_statuses:
                    raise ValueError("O tipo importado removeria um status usado por ativos cadastrados.")
                conn.execute(
                    """UPDATE entity_types SET name=?, icon=?, description=?, fields_schema=?, statuses_schema=?, updated_at=? WHERE slug=?""",
                    (
                        str(item["name"]), str(item.get("icon") or "smartphone"), str(item.get("description") or ""),
                        json.dumps(fields, ensure_ascii=False), json.dumps(statuses, ensure_ascii=False), ts, str(item["slug"]),
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO entity_types
                    (slug,name,icon,description,fields_schema,statuses_schema,sort_order,created_at,updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(item["slug"]), str(item["name"]), str(item.get("icon") or "smartphone"),
                        str(item.get("description") or ""), json.dumps(fields, ensure_ascii=False),
                        json.dumps(statuses, ensure_ascii=False), int(item.get("sort_order") or 0), ts, ts,
                    ),
                )
            type_count += 1

        for item in templates:
            if not isinstance(item, dict) or not item.get("slug") or not item.get("name"):
                raise ValueError("Cada item importado precisa de um nome e um identificador.")
            _validate_template(item)
            structure = item.get("structure", json.loads(item.get("structure_json", "{}")))
            slugs = {row["slug"] for row in conn.execute("SELECT slug FROM entity_types")}
            if set(structure.get("required_asset_types", [])) - slugs:
                raise ValueError("O modelo exige um tipo de ativo que não está cadastrado.")
            existing = conn.execute("SELECT id FROM ticket_templates WHERE slug = ?", (str(item["slug"]),)).fetchone()
            values = (
                str(item["name"]), str(item.get("category") or "Telefonia & Internet"),
                str(item.get("description") or ""), str(item.get("icon") or "clipboard-list"),
                json.dumps(structure, ensure_ascii=False), int(item.get("is_active", 1)),
                int(item.get("sort_order") or 0), ts,
            )
            if existing:
                conn.execute(
                    """UPDATE ticket_templates SET name=?, category=?, description=?, icon=?, structure_json=?,
                    is_active=?, sort_order=?, updated_at=? WHERE slug=?""",
                    values + (str(item["slug"]),),
                )
            else:
                conn.execute(
                    """INSERT INTO ticket_templates
                    (slug,name,category,description,icon,structure_json,is_active,sort_order,created_at,updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(item["slug"]), str(item["name"]), str(item.get("category") or "Telefonia & Internet"),
                        str(item.get("description") or ""), str(item.get("icon") or "clipboard-list"),
                        json.dumps(structure, ensure_ascii=False), int(item.get("is_active", 1)),
                        int(item.get("sort_order") or 0), ts, ts,
                    ),
                )
            template_count += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {"template_count": template_count, "type_count": type_count}


def _cell_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def export_assets_xlsx() -> bytes:
    conn = get_connection()
    try:
        types = conn.execute("SELECT id, name, fields_schema FROM entity_types ORDER BY id").fetchall()
        type_fields: Dict[int, List[Dict[str, Any]]] = {}
        for type_row in types:
            type_fields[type_row["id"]] = json.loads(type_row["fields_schema"] or "[]")

        rows = conn.execute(
            """SELECT a.*, et.name AS type_name, h.name AS hierarchy_name, h.code AS hierarchy_code
            FROM assets a
            JOIN entity_types et ON et.id=a.type_id
            LEFT JOIN hierarchy_nodes h ON h.id=a.hierarchy_id
            ORDER BY a.id"""
        ).fetchall()
        wb = Workbook()
        ws = wb.active
        ws.title = "Ativos"
        headers = ["ID", "Tipo", "Código", "Nome", "Status", "Responsável", "Localização", "Observações", "Código do CR"]
        dynamic_keys: List[str] = []
        for fields in type_fields.values():
            for field in fields:
                key = str(field.get("key", ""))
                label = str(field.get("label") or key)
                if key and key not in dynamic_keys:
                    dynamic_keys.append(key)
                    headers.append(label)

        ws.append(headers)
        for row in rows:
            item = dict(row)
            custom = json.loads(item["custom_data"] or "{}")
            base = [
                item["id"], item["type_name"], item["tag_code"], item["display_name"], item["status_key"],
                item["current_holder"], item["hierarchy_name"], item["notes"], item["hierarchy_code"],
            ]
            ws.append(base + [_cell_value(custom.get(key, "")) for key in dynamic_keys])
        output = io.BytesIO()
        wb.save(output)
        return output.getvalue()
    finally:
        conn.close()


def export_movements_xlsx() -> bytes:
    conn = get_connection()
    try:
        rows = conn.execute(
            """SELECT m.*, a.tag_code, a.display_name
            FROM asset_movements m LEFT JOIN assets a ON a.id=m.asset_id
            ORDER BY m.created_at DESC, m.id DESC"""
        ).fetchall()
        wb = Workbook()
        ws = wb.active
        ws.title = "Movimentacoes"
        ws.append(["ID", "Ativo ID", "Código", "Ativo", "Tipo", "Status anterior", "Status novo", "Responsável anterior", "Responsável novo", "Chamado ID", "Técnico", "Observações", "Detalhes", "Data"])
        for row in rows:
            item = dict(row)
            ws.append([item["id"], item["asset_id"], item["tag_code"], item["display_name"], item["movement_type"], item["from_status"], item["to_status"], item["from_holder"], item["to_holder"], item["ticket_id"], item["technician"], item["notes"], item["details_json"], item["created_at"]])
        output = io.BytesIO()
        wb.save(output)
        return output.getvalue()
    finally:
        conn.close()


def export_tickets_xlsx() -> bytes:
    conn = get_connection()
    try:
        rows = conn.execute(
            """SELECT t.*, (SELECT COUNT(*) FROM ticket_assets ta WHERE ta.ticket_id=t.id) AS ativos_vinculados
            FROM tickets t ORDER BY t.created_at DESC"""
        ).fetchall()
        wb = Workbook()
        ws = wb.active
        ws.title = "Chamados"
        ws.append(["ID", "Chamado externo", "Modelo", "Título", "Solicitante", "Técnico", "Status", "Fase atual", "Ativos vinculados", "Observações", "Criado em", "Atualizado em", "Concluído em"])
        for row in rows:
            item = dict(row)
            ws.append([item["id"], item["external_ref"], item["template_name_snapshot"], item["title"], item["requester_name"], item["technician"], item["status"], item["current_phase_index"], item["ativos_vinculados"], item["notes"], item["created_at"], item["updated_at"], item["completed_at"]])
        output = io.BytesIO()
        wb.save(output)
        return output.getvalue()
    finally:
        conn.close()


def export_table_csv(table: str) -> bytes:
    allowed = {"assets": "Ativos", "asset_movements": "Movimentacoes", "tickets": "Chamados"}
    if table not in allowed:
        raise ValueError("Tipo de exportação CSV inválido.")

    if table == "assets":
        conn = get_connection()
        try:
            rows = conn.execute("""SELECT a.*, et.name AS type_name, h.code AS cr_code, h.name AS cr_name
                                   FROM assets a JOIN entity_types et ON et.id=a.type_id
                                   LEFT JOIN hierarchy_nodes h ON h.id=a.hierarchy_id ORDER BY a.id""").fetchall()
            header = ["id", "tipo", "codigo", "nome", "status", "responsavel", "localizacao_id", "observacoes", "dados_personalizados", "cr_codigo", "cr_nome"]
            data = [[r["id"], r["type_name"], r["tag_code"], r["display_name"], r["status_key"], r["current_holder"], r["hierarchy_id"], r["notes"], r["custom_data"], r["cr_code"], r["cr_name"]] for r in rows]
        finally:
            conn.close()
    else:
        conn = get_connection()
        try:
            rows = conn.execute(f"SELECT * FROM {table} ORDER BY id") .fetchall()
            header = list(rows[0].keys()) if rows else [c[1] for c in conn.execute(f"PRAGMA table_info({table})")]
            data = [[_cell_value(row[k]) for k in header] for row in rows]
        finally:
            conn.close()

    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(data)
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def create_backup() -> Dict[str, Any]:
    dirs = ensure_data_directories()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"sistema_backup_{timestamp}.zip"
    destination = dirs["backups_dir"] / filename

    with TemporaryDirectory(dir=dirs["backups_dir"]) as staging:
        folder = Path(staging)
        snapshot = folder / "sistema.db"
        staged_files = []
        with closing(get_connection()) as guard, closing(get_connection()) as source:
            guard.execute("BEGIN IMMEDIATE")
            with closing(sqlite3.connect(snapshot)) as backup:
                source.backup(backup)
                rows = backup.execute("SELECT DISTINCT stored_filename FROM attachments").fetchall()
            for (stored_name,) in rows:
                if not stored_name or Path(stored_name).name != stored_name:
                    raise ValueError("Um anexo possui nome inválido. Corrija o cadastro para gerar o backup.")
                file = dirs["anexos_dir"] / stored_name
                if not file.is_file():
                    raise ValueError(f"Anexo ausente: {stored_name}. Recupere o arquivo antes de gerar o backup.")
                staged = folder / "anexos" / stored_name
                staged.parent.mkdir(exist_ok=True)
                try:
                    os.link(file, staged)
                except OSError:
                    shutil.copy2(file, staged)
                staged_files.append(staged)
            guard.rollback()

        archive = folder / filename
        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
            bundle.write(snapshot, "sistema.db")
            for staged in staged_files:
                bundle.write(staged, staged.relative_to(folder).as_posix())
        archive.replace(destination)

    return {"filename": filename, "path": str(destination), "size": destination.stat().st_size}


def list_backups() -> List[Dict[str, Any]]:
    backup_dir = ensure_data_directories()["backups_dir"]
    files = sorted(
        (p for p in backup_dir.glob("sistema_backup_*") if p.is_file() and p.suffix in {".db", ".zip"}),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    return [{"filename": p.name, "path": str(p), "size": p.stat().st_size, "modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")} for p in files]


def get_backup_path(filename: str) -> Optional[Path]:
    if Path(filename).name != filename:
        return None
    path = ensure_data_directories()["backups_dir"] / filename
    return path if path.is_file() and path.suffix in {".db", ".zip"} and path.name.startswith("sistema_backup_") else None


def get_local_network_info() -> Dict[str, Any]:
    candidates: Iterable[str] = []
    try:
        hostname = socket.gethostname()
        candidates = socket.gethostbyname_ex(hostname)[2]
    except Exception:
        hostname = "localhost"
        candidates = []

    ips = [ip for ip in candidates if not ip.startswith("127.")]
    if not ips:
        ips = ["127.0.0.1"]

    port = int(load_config().get("port", 8000))
    ip = ips[0]
    return {
        "hostname": hostname, "ips": ips, "ip": ip, "port": port,
        "url": f"http://{ip}:{port}", "enabled": bool(os.environ.get("SUPORTE_TI_PASSWORD")),
    }


def network_qr_png(url: str) -> bytes:
    output = io.BytesIO()
    qrcode.make(url).save(output, format="PNG")
    return output.getvalue()


def generate_assets_qr(asset_ids: List[int]) -> Dict[str, Any]:
    if not asset_ids:
        raise ValueError("Selecione ao menos um ativo.")
    unique_ids = list(dict.fromkeys(asset_ids))
    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id, tag_code, display_name FROM assets WHERE id IN ({placeholders}) ORDER BY id",
            unique_ids,
        ).fetchall()
        assets = [dict(row) for row in rows]
    finally:
        conn.close()

    if not assets:
        raise ValueError("Nenhum ativo encontrado.")

    network = get_local_network_info()
    for asset in assets:
        image = qrcode.make(f"{network['url']}/ativos/{asset['id']}")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        asset["qr_base64"] = base64.b64encode(buffer.getvalue()).decode("ascii")

    return {"assets": assets}
