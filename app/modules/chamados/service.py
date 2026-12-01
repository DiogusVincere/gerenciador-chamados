import json
import re
from typing import Any, Dict, List, Optional

from app.modules.ativos.service import (get_available_asset, get_registered_user, is_phone_asset,
                                        validate_single_phone_holder)
from app.database import db_session, now_iso
from app.modules.chamados.rules_engine import execute_phase_rules, validate_phase_completion
from app.modules.modelos_chamado import service as modelos_service


def _build_initial_state_from_template(template: Dict[str, Any]) -> Dict[str, Any]:
    """Cria uma cópia viva (snapshot independente) da estrutura do layout para a instância do chamado."""
    structure = template["structure"]
    phases_copy: List[Dict[str, Any]] = []

    for idx, ph in enumerate(structure.get("phases", [])):
        tasks_copy = []
        for t in ph.get("tasks", []):
            tasks_copy.append(
                {
                    "id": t["id"],
                    "label": t["label"],
                    "required": bool(t.get("required", False)),
                    "tip": t.get("tip", ""),
                    "done": False,
                    "done_at": "",
                    "done_by": "",
                }
            )

        phases_copy.append(
            {
                "id": ph["id"],
                "title": ph["title"],
                "description": ph.get("description", ""),
                "help_text": ph.get("help_text", ""),
                "requires_items": bool(ph.get("requires_items")),
                "show_labels": bool(ph.get("show_labels")),
                "closing_text": ph.get("closing_text", ""),
                "status": "em_andamento" if idx == 0 else "pendente",
                "completed_at": "",
                "completed_by": "",
                "phase_notes": "",
                "tasks": tasks_copy,
                "fields": ph.get("fields", []),
                "field_values": {},
                "rules": ph.get("rules", []),
                "rules_execution_log": [],
            }
        )

    return {
        "expected_asset_roles": structure.get("expected_asset_roles", ["Ativo Principal"]),
        "required_asset_types": structure.get("required_asset_types", []),
        "allowed_asset_types": structure.get("allowed_asset_types", []),
        "require_item_recipients": structure.get("require_item_recipients", False),
        "asset_source": structure.get("asset_source", "stock"),
        "item_recipients": {},
        "phases": phases_copy,
        "timeline": [
            {
                "timestamp": now_iso(),
                "actor": "Sistema",
                "message": f"Atendimento iniciado a partir do layout '{template['name']}'.",
            }
        ],
    }


def kit_recipient(state) -> str:
    """Matrícula escolhida num campo do tipo "pessoa": quem recebe todos os itens do kit."""
    for phase in state.get("phases", []):
        for field in phase.get("fields", []):
            if field.get("field_type") == "person":
                value = str(phase.get("field_values", {}).get(field["key"]) or "").strip()
                if value:
                    return value
    return ""


def _linkable_asset(conn, state, asset_id: int):
    if state.get("asset_source") == "holder":
        return conn.execute("""
            SELECT a.tag_code, a.display_name FROM assets a WHERE a.id = ? AND NOT EXISTS (
                SELECT 1 FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
                WHERE ta.asset_id = a.id AND t.status IN ('em_andamento', 'pausado'))
        """, (asset_id,)).fetchone()
    return get_available_asset(conn, asset_id, type_slugs=accepted_asset_types(state))


def accepted_asset_types(structure):
    return structure.get("allowed_asset_types") or structure.get("required_asset_types", [])


def _set_item_recipient(conn, state, asset_id: int, registration: str):
    recipients = state.setdefault("item_recipients", {})
    key = str(asset_id)
    if not registration:
        recipients.pop(key, None)
        return None
    recipient = get_registered_user(conn, registration)
    if not recipient:
        raise ValueError("Selecione um usuário cadastrado.")
    validate_single_phone_holder(conn, asset_id, recipient["holder"])
    if is_phone_asset(conn, asset_id) and any(
        other != key and assigned == registration and is_phone_asset(conn, int(other))
        for other, assigned in recipients.items()
    ):
        raise ValueError("Essa pessoa já foi escolhida para outro aparelho neste atendimento.")
    recipients[key] = registration
    return recipient


# ---------------------------------------------------------------------
# Chip dentro do aparelho: aparelho -> chip (ICCID) -> linha
# state["item_chip_device"] = {"<id do chip>": <id do aparelho>}
# ---------------------------------------------------------------------
def _is_chip(conn, asset_id: int) -> bool:
    row = conn.execute("""
        SELECT et.fields_schema FROM assets a JOIN entity_types et ON et.id = a.type_id WHERE a.id = ?
    """, (asset_id,)).fetchone()
    return bool(row) and any(field["key"] == "iccid" for field in json.loads(row["fields_schema"] or "[]"))


def _chips_of(state, device_id: int) -> List[int]:
    return [int(chip) for chip, device in state.get("item_chip_device", {}).items() if int(device) == int(device_id)]


def _sync_chip_recipients(conn, state, device_id: int) -> None:
    """O chip vai para a mesma pessoa que recebe o aparelho onde ele está."""
    registration = state.get("item_recipients", {}).get(str(device_id), "")
    for chip_id in _chips_of(state, device_id):
        _set_item_recipient(conn, state, chip_id, registration)


def pair_chip_with_device(ticket_id: int, device_id: int, chip_id: int, technician: str) -> None:
    """Coloca o chip (ICCID) dentro do aparelho. chip_id = 0 tira o chip do aparelho."""
    if chip_id:
        with db_session() as conn:
            linked = conn.execute("SELECT 1 FROM ticket_assets WHERE ticket_id = ? AND asset_id = ?",
                                  (ticket_id, chip_id)).fetchone()
        if not linked:
            link_asset_to_ticket(ticket_id, chip_id, "Chip", technician)
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT status, state_json FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket or ticket["status"] not in ("em_andamento", "pausado"):
            raise ValueError("O atendimento está encerrado.")
        ids = {row["asset_id"] for row in conn.execute("SELECT asset_id FROM ticket_assets WHERE ticket_id = ?", (ticket_id,))}
        if device_id not in ids or _is_chip(conn, device_id):
            raise ValueError("Escolha um aparelho deste chamado.")
        state = json.loads(ticket["state_json"])
        pairs = state.setdefault("item_chip_device", {})
        if conn.execute("SELECT 1 FROM asset_movements WHERE ticket_id = ? AND asset_id IN (?, ?) AND movement_type = 'Entrega'",
                        (ticket_id, chip_id, device_id)).fetchone():
            raise ValueError("Este item já foi entregue.")
        for other in _chips_of(state, device_id):
            pairs.pop(str(other), None)
        if chip_id:
            if chip_id not in ids or not _is_chip(conn, chip_id):
                raise ValueError("Escolha um chip.")
            pairs[str(chip_id)] = device_id
            _sync_chip_recipients(conn, state, device_id)
            tags = {row["id"]: row["tag_code"] for row in conn.execute(
                "SELECT id, tag_code FROM assets WHERE id IN (?, ?)", (chip_id, device_id))}
            message = f"Chip {tags.get(chip_id)} colocado no aparelho {tags.get(device_id)}."
        else:
            message = "Chip retirado do aparelho."
        conn.execute("UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(state, ensure_ascii=False), now_iso(), ticket_id))
        _append_timeline_in_conn(conn, ticket_id, technician, message)


def _bind_delivered_chips(conn, ticket_id: int, state) -> List[str]:
    """Na entrega, grava a linha no chip e liga chip e aparelho no cadastro do estoque."""
    logs = []
    bound = set(state.setdefault("bound_chips", []))
    delivered = {row["asset_id"] for row in conn.execute(
        "SELECT asset_id FROM asset_movements WHERE ticket_id = ? AND movement_type = 'Entrega'", (ticket_id,))}
    chips = [int(a["asset_id"]) for a in conn.execute("SELECT asset_id FROM ticket_assets WHERE ticket_id = ?", (ticket_id,))
             if _is_chip(conn, a["asset_id"])]
    for chip_id in chips:
        if chip_id in bound or chip_id not in delivered:
            continue
        line = state.get("item_lines", {}).get(str(chip_id), "")
        device_id = state.get("item_chip_device", {}).get(str(chip_id))
        chip = conn.execute("SELECT tag_code, custom_data FROM assets WHERE id = ?", (chip_id,)).fetchone()
        data = json.loads(chip["custom_data"] or "{}")
        if line:
            data["numero_linha"] = line
        device = None
        if device_id:
            device = conn.execute("""
                SELECT a.tag_code, a.custom_data, et.fields_schema FROM assets a JOIN entity_types et ON et.id = a.type_id
                WHERE a.id = ?
            """, (device_id,)).fetchone()
            data["aparelho_vinculado"] = device["tag_code"]
        conn.execute("UPDATE assets SET custom_data = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False), now_iso(), chip_id))
        if device and line and any(f["key"] == "linha_vinculada" for f in json.loads(device["fields_schema"] or "[]")):
            device_data = json.loads(device["custom_data"] or "{}")
            device_data["linha_vinculada"] = line
            conn.execute("UPDATE assets SET custom_data = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(device_data, ensure_ascii=False), now_iso(), device_id))
        bound.add(chip_id)
        parts = [f"Chip {chip['tag_code']}"]
        if device:
            parts.append(f"no aparelho {device['tag_code']}")
        if line:
            parts.append(f"com a linha {line}")
        logs.append(" ".join(parts) + " vinculado no estoque.")
    state["bound_chips"] = sorted(bound)
    return logs


def set_item_recipient(ticket_id: int, asset_id: int, registration: str, technician: str,
                       *, item_notes: Optional[str] = None, item_line: Optional[str] = None,
                       item_iccid: Optional[str] = None) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT status, state_json FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket or ticket["status"] not in ("em_andamento", "pausado"):
            raise ValueError("O atendimento está encerrado.")
        asset = conn.execute("""
            SELECT a.tag_code, a.custom_data, et.fields_schema FROM ticket_assets ta JOIN assets a ON a.id = ta.asset_id
            JOIN entity_types et ON et.id = a.type_id
            WHERE ta.ticket_id = ? AND ta.asset_id = ?
        """, (ticket_id, asset_id)).fetchone()
        if not asset:
            raise ValueError("Este item não está no atendimento.")
        if conn.execute("""
            SELECT 1 FROM asset_movements WHERE ticket_id = ? AND asset_id = ? AND movement_type = 'Entrega'
        """, (ticket_id, asset_id)).fetchone():
            raise ValueError("Este item já foi entregue.")
        state = json.loads(ticket["state_json"])
        recipient = _set_item_recipient(conn, state, asset_id, registration)
        _sync_chip_recipients(conn, state, asset_id)
        if item_notes is not None:
            conn.execute("UPDATE ticket_assets SET notes = ? WHERE ticket_id = ? AND asset_id = ?",
                         (item_notes.strip(), ticket_id, asset_id))
        if item_line is not None:
            lines = state.setdefault("item_lines", {})
            if item_line:
                fields = {field["key"] for field in json.loads(asset["fields_schema"])}
                if "numero_linha" not in fields:
                    raise ValueError("Este tipo de item não tem um campo para linha.")
                current_line = str(json.loads(asset["custom_data"] or "{}").get("numero_linha") or "")
                if item_line != current_line and not conn.execute(
                    "SELECT 1 FROM app_settings WHERE key = ?", (f"phone_line:{item_line}",),
                ).fetchone():
                    raise ValueError("Selecione uma linha cadastrada.")
                lines[str(asset_id)] = item_line
            else:
                lines.pop(str(asset_id), None)
        if item_iccid is not None:
            fields = {field["key"] for field in json.loads(asset["fields_schema"])}
            if "iccid" not in fields:
                raise ValueError("Este item não tem campo de ICCID.")
            iccid = re.sub(r"[\s-]+", "", item_iccid)
            if iccid and (not iccid.isascii() or not iccid.isdecimal() or len(iccid) > 32):
                raise ValueError("Informe apenas os dígitos do ICCID.")
            iccids = state.setdefault("item_iccids", {})
            if iccid:
                iccids[str(asset_id)] = iccid
            else:
                iccids.pop(str(asset_id), None)
        conn.execute("UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(state, ensure_ascii=False), now_iso(), ticket_id))
        label = recipient["holder"] if recipient else "Sem destinatário"
        _append_timeline_in_conn(conn, ticket_id, technician, f"Destino do item {asset['tag_code']}: {label}.")


def _compute_progress(state: Dict[str, Any]) -> Dict[str, Any]:
    phases = state.get("phases", [])
    total_phases = len(phases)
    completed_phases = sum(1 for p in phases if p.get("status") == "concluida")
    total_tasks = sum(len(p.get("tasks", [])) for p in phases)
    done_tasks = sum(1 for p in phases for t in p.get("tasks", []) if t.get("done"))

    if total_tasks > 0:
        pct = int(round((done_tasks / total_tasks) * 100))
    elif total_phases > 0:
        pct = int(round((completed_phases / total_phases) * 100))
    else:
        pct = 100

    return {
        "total_phases": total_phases,
        "completed_phases": completed_phases,
        "total_tasks": total_tasks,
        "done_tasks": done_tasks,
        "percent": pct,
    }


# =====================================================================
# 1. LISTAGEM E CONSULTA DE CHAMADOS (tickets)
# =====================================================================
def list_tickets(
    status_filter: str = "",
    search: str = "",
    template_id: Optional[int] = None,
    page: int = 1,
    per_page: int = 25,
    technician: str = "",
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    per_page = max(10, min(100, int(per_page or 25)))
    where = ["1=1"]
    params: List[Any] = []

    if status_filter:
        where.append("t.status = ?")
        params.append(status_filter)
    if template_id:
        where.append("t.template_id = ?")
        params.append(template_id)
    if technician:
        where.append("t.technician = ?")
        params.append(technician)
    many = split_terms(search) if search else []
    if len(many) > 1:
        # Vários números de chamado de uma vez
        where.append(f"t.external_ref IN ({', '.join('?' for _ in many)})")
        params.extend(many)
        search = ""
    if search:
        term = f"%{search.strip()}%"
        where.append(
            "(t.external_ref LIKE ? OR t.title LIKE ? OR t.requester_name LIKE ? OR t.template_name_snapshot LIKE ? OR t.notes LIKE ?)"
        )
        params.extend([term, term, term, term, term])

    sql_where = " AND ".join(where)
    with db_session() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS c FROM tickets t WHERE {sql_where}", params).fetchone()["c"]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = conn.execute(
            f"""
            SELECT t.*, h.name AS hierarchy_name,
                   (SELECT COUNT(*) FROM ticket_assets ta WHERE ta.ticket_id = t.id) AS assets_count
            FROM tickets t
            LEFT JOIN hierarchy_nodes h ON h.id = t.hierarchy_id
            WHERE {sql_where}
            ORDER BY
                CASE WHEN t.status = 'em_andamento' THEN 0 WHEN t.status = 'pausado' THEN 1 ELSE 2 END ASC,
                t.updated_at DESC, t.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [per_page, (page - 1) * per_page],
        ).fetchall()

    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            st = json.loads(d.get("state_json") or "{}")
        except Exception:
            st = {}
        d["state"] = st
        d["progress"] = _compute_progress(st)
        phases = st.get("phases", [])
        idx = int(d.get("current_phase_index") or 0)
        d["current_phase_title"] = (
            phases[idx]["title"] if (0 <= idx < len(phases)) else ("Concluído" if d["status"] == "concluido" else "-")
        )
        items.append(d)

    # Para quem é cada chamado (pessoa do kit) e quantos há em cada situação
    with db_session() as conn:
        names = {}
        for d in items:
            reg = kit_recipient(d["state"])
            if reg and reg not in names:
                names[reg] = (get_registered_user(conn, reg) or {}).get("name", "")
            d["kit_name"] = names.get(reg, "") if reg else ""
        counts = {row["status"]: row["c"] for row in conn.execute("SELECT status, COUNT(*) AS c FROM tickets GROUP BY status")}

    return {
        "items": items,
        "total": total,
        "page": page,
        "pages": pages,
        "per_page": per_page,
        "counts": counts,
    }


def get_ticket(ticket_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT t.*, h.name AS hierarchy_name
            FROM tickets t
            LEFT JOIN hierarchy_nodes h ON h.id = t.hierarchy_id
            WHERE t.id = ?
            """,
            (ticket_id,),
        ).fetchone()
        if not row:
            return None

        d = dict(row)
        try:
            st = json.loads(d.get("state_json") or "{}")
        except Exception:
            st = {"expected_asset_roles": [], "phases": [], "timeline": []}

        d["state"] = st
        d["progress"] = _compute_progress(st)

        # Ativos vinculados ao chamado (Múltiplos ativos: ex: Aparelho + Chip + Modem)
        linked = conn.execute(
            """
            SELECT ta.id AS link_id, ta.asset_id, ta.asset_role, ta.notes AS link_notes, ta.created_at AS linked_at,
                   a.tag_code, a.display_name, a.status_key, a.current_holder, a.custom_data,
                   et.name AS type_name, et.slug AS type_slug, et.statuses_schema, et.fields_schema,
                   h.name AS asset_hierarchy_name,
                   delivered.to_holder AS delivered_to, delivered.to_hierarchy_id AS delivered_cr,
                   delivered.created_at AS delivered_at
            FROM ticket_assets ta
            JOIN assets a ON a.id = ta.asset_id
            JOIN entity_types et ON et.id = a.type_id
            LEFT JOIN hierarchy_nodes h ON h.id = a.hierarchy_id
            LEFT JOIN asset_movements delivered ON delivered.id = (
                SELECT m.id FROM asset_movements m
                WHERE m.asset_id = a.id AND m.ticket_id = ta.ticket_id AND m.movement_type = 'Entrega'
                ORDER BY m.id DESC LIMIT 1
            )
            WHERE ta.ticket_id = ?
            ORDER BY ta.id ASC
            """,
            (ticket_id,),
        ).fetchall()

        linked_assets: List[Dict[str, Any]] = []
        for lr in linked:
            la = dict(lr)
            statuses = json.loads(la.get("statuses_schema") or "[]")
            st_obj = next((s for s in statuses if s["key"] == la["status_key"]), None)
            la["status_label"] = st_obj["label"] if st_obj else la["status_key"]
            la["status_color"] = st_obj.get("color", "slate") if st_obj else "slate"
            registration = st.get("item_recipients", {}).get(str(la["asset_id"]), "")
            la["recipient_registration"] = registration
            la["recipient"] = get_registered_user(conn, registration) if registration else None
            fields = {field["key"] for field in json.loads(la["fields_schema"])}
            custom_data = json.loads(la["custom_data"] or "{}")
            asset_key = str(la["asset_id"])
            la["can_set_line"] = "numero_linha" in fields
            la["can_set_iccid"] = "iccid" in fields
            la["planned_line"] = st.get("item_lines", {}).get(asset_key, "")
            la["registered_line"] = str(custom_data.get("numero_linha") or "") if la["can_set_line"] else ""
            la["item_line"] = la["planned_line"] or la["registered_line"]
            la["item_iccid"] = st.get("item_iccids", {}).get(asset_key) or custom_data.get("iccid", "")
            linked_assets.append(la)

        kit = kit_recipient(st)
        d["kit_person"] = get_registered_user(conn, kit) if kit else None
        d["kit_label"] = next((f["label"] for ph in st.get("phases", []) for f in ph.get("fields", [])
                               if f.get("field_type") == "person"), "Responsável")
        d["holder_flow"] = st.get("asset_source") == "holder"
        pairs = st.get("item_chip_device", {})
        for la in linked_assets:
            la["device_number"] = str(json.loads(la["custom_data"] or "{}").get("numero_aparelho") or "")
            la["from_kit"] = bool(d["kit_person"] and not la["recipient"])
            if la["from_kit"]:
                la["recipient"], la["recipient_registration"] = d["kit_person"], kit
            la["is_chip"] = la["can_set_iccid"]
            la["device_id"] = pairs.get(str(la["asset_id"]))
            la["chips"] = [c for c in linked_assets if pairs.get(str(c["asset_id"])) == la["asset_id"]]
        d["linked_assets"] = linked_assets

        # Anexos do chamado
        att_rows = conn.execute(
            "SELECT * FROM attachments WHERE owner_type = 'ticket' AND owner_id = ? ORDER BY created_at DESC, id DESC",
            (ticket_id,),
        ).fetchall()
        d["attachments"] = [dict(a) for a in att_rows]

        return d


# =====================================================================
# 2. ABERTURA DE NOVO CHAMADO + VÍNCULO INICIAL DE MÚLTIPLOS ATIVOS
# =====================================================================
def list_phone_lines() -> List[str]:
    with db_session() as conn:
        return [row["number"] for row in conn.execute("""
            SELECT json_extract(value_json, '$.number') AS number
            FROM app_settings WHERE key GLOB 'phone_line:*' ORDER BY number
        """)]


def register_phone_line(number: str) -> str:
    if not re.fullmatch(r"\+?[0-9().\s-]+", number.strip()):
        raise ValueError("Informe um número de telefone válido.")
    digits = re.sub(r"[^0-9]", "", number)
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if not 8 <= len(digits) <= 15:
        raise ValueError("Informe o número da linha, com DDD quando aplicável.")
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (f"phone_line:{digits}", json.dumps({"number": digits}), now_iso()),
        )
    return digits


def _apply_registered_line(conn, state, number: str) -> None:
    if number and not conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (f"phone_line:{number}",)).fetchone():
        raise ValueError("Selecione uma linha cadastrada.")
    state["line_number"] = number


def update_ticket_contacts(ticket_id: int, requester_name: str, hierarchy_id: Optional[int],
                           line_number: str, technician: str, *, requester_only: bool = False) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket or ticket["status"] not in ("em_andamento", "pausado"):
            raise ValueError("Escolha um atendimento aberto.")
        state = json.loads(ticket["state_json"])
        _apply_registered_line(conn, state, line_number)
        if requester_only:
            state["requester_only"] = True
        recipient = requester_name if requester_only else requester_name or ticket["requester_name"]
        location = hierarchy_id if hierarchy_id is not None else ticket["hierarchy_id"]
        now = now_iso()
        conn.execute("""
            UPDATE tickets SET requester_name = ?, hierarchy_id = ?, state_json = ?, updated_at = ? WHERE id = ?
        """, (recipient, location, json.dumps(state, ensure_ascii=False), now, ticket_id))
        _append_timeline_in_conn(conn, ticket_id, technician, "Usuário ou linha do atendimento atualizados.")


def create_ticket(
    template_id: int,
    external_ref: str,
    title: str,
    requester_name: str,
    hierarchy_id: Optional[int],
    notes: str,
    technician: str,
    initial_assets: Optional[List[Dict[str, Any]]] = None,
    line_number: str = "",
    requester_only: bool = False,
) -> int:
    tpl = modelos_service.get_ticket_template(template_id)
    if not tpl or not tpl["is_active"]:
        raise ValueError("Selecione um modelo de chamado ativo.")

    ts = now_iso()
    initial_state = _build_initial_state_from_template(tpl)
    initial_state["requester_only"] = requester_only

    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if line_number:
            _apply_registered_line(conn, initial_state, line_number)
        cur = conn.execute(
            """
            INSERT INTO tickets
            (external_ref, template_id, template_name_snapshot, title, requester_name,
             hierarchy_id, technician, status, current_phase_index, state_json, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'em_andamento', 0, ?, ?, ?, ?)
            """,
            (
                external_ref.strip(),
                template_id,
                tpl["name"],
                title.strip() or f"{tpl['name']} ({external_ref.strip()})",
                requester_name.strip(),
                hierarchy_id,
                technician,
                json.dumps(initial_state, ensure_ascii=False),
                notes.strip(),
                ts,
                ts,
            ),
        )
        ticket_id = int(cur.lastrowid)

        seen = set()
        for item in initial_assets or []:
            aid = int(item["asset_id"])
            if aid in seen:
                continue
            seen.add(aid)
            if not _linkable_asset(conn, initial_state, aid):
                raise ValueError("Um dos itens escolhidos não está disponível (estoque ou outro chamado aberto).")
            conn.execute(
                """INSERT INTO ticket_assets (ticket_id, asset_id, asset_role, notes, created_at)
                   VALUES (?, ?, ?, '', ?)""",
                (ticket_id, aid, item.get("asset_role", "").strip() or "Principal", ts),
            )
            if item.get("recipient_registration"):
                _set_item_recipient(conn, initial_state, aid, item["recipient_registration"])
        if initial_state["item_recipients"]:
            conn.execute("UPDATE tickets SET state_json = ? WHERE id = ?",
                         (json.dumps(initial_state, ensure_ascii=False), ticket_id))

        return ticket_id


# =====================================================================
# 3. VÍNCULO E DESVÍNCULO DE MÚLTIPLOS ATIVOS NO CHAMADO
# =====================================================================
def link_asset_to_ticket(
    ticket_id: int,
    asset_id: int,
    asset_role: str,
    technician: str,
    recipient_registration: str = "",
) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT status, state_json FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket or ticket["status"] not in ("em_andamento", "pausado"):
            raise ValueError("Só é possível vincular ativos a chamados abertos.")
        state = json.loads(ticket["state_json"])
        asset = _linkable_asset(conn, state, asset_id)
        if not asset:
            raise ValueError("Esse item já está em outro chamado aberto." if state.get("asset_source") == "holder"
                             else "Esse ativo não está disponível em estoque para vínculo.")

        conn.execute(
            """
            INSERT INTO ticket_assets (ticket_id, asset_id, asset_role, notes, created_at)
            VALUES (?, ?, ?, '', ?)
            """,
            (ticket_id, asset_id, asset_role.strip() or "Principal", ts),
        )

        recipient = _set_item_recipient(conn, state, asset_id, recipient_registration)
        if recipient:
            conn.execute("UPDATE tickets SET state_json = ? WHERE id = ?",
                         (json.dumps(state, ensure_ascii=False), ticket_id))

        _append_timeline_in_conn(
            conn,
            ticket_id,
            technician,
            f"Item adicionado: {asset['display_name']} ({asset['tag_code']})."
            + (f" Destinatário: {recipient['holder']}." if recipient else ""),
        )


def unlink_asset_from_ticket(ticket_id: int, asset_id: int, technician: str) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT status, state_json FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket or ticket["status"] not in ("em_andamento", "pausado"):
            raise ValueError("Só é possível desvincular ativos de chamados abertos.")
        if conn.execute("""
            SELECT 1 FROM asset_movements WHERE ticket_id = ? AND asset_id = ? AND movement_type = 'Entrega'
        """, (ticket_id, asset_id)).fetchone():
            raise ValueError("Este item já foi entregue e faz parte do histórico do chamado.")
        asset = conn.execute("SELECT tag_code, display_name FROM assets WHERE id = ?", (asset_id,)).fetchone()
        removed = conn.execute("DELETE FROM ticket_assets WHERE ticket_id = ? AND asset_id = ?", (ticket_id, asset_id))
        if asset and removed.rowcount:
            state = json.loads(ticket["state_json"])
            recipient = state.get("item_recipients", {}).pop(str(asset_id), None)
            line = state.get("item_lines", {}).pop(str(asset_id), None)
            iccid = state.get("item_iccids", {}).pop(str(asset_id), None)
            pairs = state.get("item_chip_device", {})
            paired = [chip for chip, device in pairs.items() if chip == str(asset_id) or int(device) == asset_id]
            for chip in paired:
                pairs.pop(chip, None)
            if recipient or line or iccid or paired:
                conn.execute("UPDATE tickets SET state_json = ? WHERE id = ?",
                             (json.dumps(state, ensure_ascii=False), ticket_id))
            _append_timeline_in_conn(
                conn,
                ticket_id,
                technician,
                f"Ativo [{asset['tag_code']} - {asset['display_name']}] desvinculado do chamado.",
            )


# =====================================================================
# 4. EXECUÇÃO DO CHECKLIST, CAMPOS DA FASE E MOTOR DE REGRAS (A, B e C)
# =====================================================================
def _editable_phase(conn, ticket_id: int, phase_index: int):
    row = conn.execute(
        "SELECT state_json, status, current_phase_index FROM tickets WHERE id = ?", (ticket_id,),
    ).fetchone()
    if not row or row["status"] not in ("em_andamento", "pausado"):
        raise ValueError("O chamado não está aberto.")
    if row["status"] == "pausado":
        raise ValueError("Retome o atendimento para continuar.")
    state = json.loads(row["state_json"])
    phases = state.get("phases", [])
    if not 0 <= phase_index < len(phases) or row["current_phase_index"] != phase_index:
        raise ValueError("Edite apenas a fase atual do chamado.")
    phase = phases[phase_index]
    if phase["status"] == "concluida":
        raise ValueError("Esta fase já foi concluída.")
    return state, phase


def toggle_task_in_ticket(
    ticket_id: int,
    phase_index: int,
    task_id: str,
    done: bool,
    technician: str,
) -> Dict[str, Any]:
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        state, phase = _editable_phase(conn, ticket_id, phase_index)
        task = next((item for item in phase["tasks"] if item["id"] == task_id), None)
        if task is None:
            raise ValueError("Tarefa não encontrada.")
        if bool(task["done"]) != done:
            task.update(done=done, done_at=ts if done else "", done_by=technician if done else "")

        conn.execute(
            "UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(state, ensure_ascii=False), ts, ticket_id),
        )
        return _compute_progress(state)


def save_phase_progress(
    ticket_id: int,
    phase_index: int,
    checked_task_ids: List[str],
    field_values: Dict[str, Any],
    phase_notes: str,
    technician: str,
    pause: bool = False,
) -> None:
    """Salva o estado das tarefas, campos preenchidos e observações da fase sem avançar ainda."""
    ts = now_iso()
    checked_set = set(checked_task_ids)
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        state, ph = _editable_phase(conn, ticket_id, phase_index)
        for t in ph.get("tasks", []):
            was_done = bool(t.get("done"))
            is_now_done = t["id"] in checked_set
            t["done"] = is_now_done
            if is_now_done and not was_done:
                t["done_at"] = ts
                t["done_by"] = technician
            elif not is_now_done:
                t["done_at"] = ""
                t["done_by"] = ""

        ph["field_values"] = field_values
        ph["phase_notes"] = phase_notes.strip()

        if pause:
            state.setdefault("timeline", []).insert(0, {
                "timestamp": ts, "actor": technician, "message": "Atendimento pausado.",
            })
        conn.execute(
            "UPDATE tickets SET state_json = ?, updated_at = ?, status = ? WHERE id = ?",
            (json.dumps(state, ensure_ascii=False), ts, "pausado" if pause else "em_andamento", ticket_id),
        )


def save_phase_details(ticket_id: int, phase_index: int, values, notes: str) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        state, phase = _editable_phase(conn, ticket_id, phase_index)
        phase["field_values"] = {field["key"]: values[field["key"]] for field in phase["fields"]
                                 if field["key"] in values}
        phase["phase_notes"] = notes.strip()
        conn.execute("UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(state, ensure_ascii=False), now_iso(), ticket_id))


def complete_phase_and_advance(
    ticket_id: int,
    phase_index: int,
    checked_task_ids: List[str],
    field_values: Dict[str, Any],
    phase_notes: str,
    technician: str,
) -> Dict[str, Any]:
    """
    1. Salva os checkboxes e campos enviados da fase atual;
    2. Valida a Regra C (Trava de Fase);
    3. Se aprovada, dispara as Regras A e B nos ativos vinculados e avança para a próxima fase (ou conclui o chamado).
    """
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            return {"ok": False, "errors": ["Chamado não encontrado."], "rule_logs": []}

        state = json.loads(row["state_json"] or "{}")
        phases = state.get("phases", [])
        if not (0 <= phase_index < len(phases)):
            return {"ok": False, "errors": ["Fase inválida."], "rule_logs": []}

        if int(row["current_phase_index"] or 0) != phase_index:
            return {"ok": False, "errors": ["Esta fase não é a fase atual do chamado."], "rule_logs": []}
        if str(row["status"]) in ("concluido", "cancelado"):
            return {"ok": False, "errors": ["O chamado já está encerrado."], "rule_logs": []}
        if row["status"] == "pausado":
            return {"ok": False, "errors": ["Retome o atendimento para continuar."], "rule_logs": []}
        for prior in phases[:phase_index]:
            if prior.get("status") != "concluida":
                return {"ok": False, "errors": ["Conclua as fases anteriores antes desta fase."], "rule_logs": []}

        ph = phases[phase_index]
        if ph.get("status") == "concluida":
            return {"ok": False, "errors": ["Esta fase já foi concluída."], "rule_logs": []}

        checked_set = set(checked_task_ids)
        for task in ph.get("tasks", []):
            was_done = bool(task.get("done"))
            is_done = task["id"] in checked_set
            task["done"] = is_done
            if is_done and not was_done:
                task["done_at"] = ts
                task["done_by"] = technician
            elif not is_done:
                task["done_at"] = ""
                task["done_by"] = ""
        ph["field_values"] = field_values
        ph["phase_notes"] = phase_notes.strip()

        conn.execute(
            "UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(state, ensure_ascii=False), ts, ticket_id),
        )

        # 1. Validação da Regra C (Trava de avanço de fase)
        validation_errors = validate_phase_completion(ph)
        if validation_errors:
            return {"ok": False, "errors": validation_errors, "rule_logs": []}

        # Coletando informações: só sai daqui com o cadastro de quem recebe completo
        for field in ph.get("fields", []):
            value = str(ph.get("field_values", {}).get(field["key"]) or "").strip()
            if field.get("field_type") != "person" or not value:
                continue
            person = get_registered_user(conn, value)
            if not person:
                return {"ok": False, "errors": ["Escolha uma pessoa cadastrada."], "rule_logs": []}
            needed = {"cargo": person.get("role"), "e-mail": person.get("email"),
                      "endereço de entrega": person.get("address"), "CR": person.get("hierarchy_id")}
            gaps = [label for label, item in needed.items() if not item]
            if gaps:
                return {"ok": False, "rule_logs": [], "errors": [
                    f"Falta no cadastro de {person['name']}: {', '.join(gaps)}. Edite o cadastro da pessoa e tente de novo."]}

        required_types = set(state.get("required_asset_types", []))
        is_delivery = any((rule.get("movement_type") or "").strip().casefold() == "entrega" for rule in ph.get("rules", []))
        if is_delivery or ph.get("requires_items") or (required_types and phase_index == len(phases) - 1):
            linked_types = {item["slug"] for item in conn.execute("""
                SELECT et.slug FROM ticket_assets ta JOIN assets a ON a.id = ta.asset_id
                JOIN entity_types et ON et.id = a.type_id WHERE ta.ticket_id = ?
            """, (ticket_id,))}
            if not linked_types or not required_types.issubset(linked_types):
                names = {item["slug"]: item["name"] for item in conn.execute("SELECT slug, name FROM entity_types")}
                missing = ", ".join(names.get(slug, slug) for slug in sorted(required_types - linked_types))
                message = f"Vincule os itens que faltam: {missing}." if missing else "Vincule pelo menos um item antes de concluir."
                return {"ok": False, "errors": [message], "rule_logs": []}

        kit = kit_recipient(state)
        if kit:
            try:
                for item in conn.execute("SELECT asset_id FROM ticket_assets WHERE ticket_id = ?", (ticket_id,)).fetchall():
                    if not state.get("item_recipients", {}).get(str(item["asset_id"])):
                        _set_item_recipient(conn, state, item["asset_id"], kit)
            except ValueError as exc:
                return {"ok": False, "errors": [str(exc)], "rule_logs": []}

        if is_delivery and state.get("require_item_recipients"):
            recipients = state.get("item_recipients", {})
            missing = [item["tag_code"] for item in conn.execute("""
                SELECT a.id, a.tag_code FROM ticket_assets ta JOIN assets a ON a.id = ta.asset_id
                WHERE ta.ticket_id = ?
            """, (ticket_id,)) if not recipients.get(str(item["id"]))]
            if missing:
                return {"ok": False, "errors": [
                    "Informe quem recebe cada item. Falta: " + ", ".join(missing) + "."
                ], "rule_logs": []}

        # 2. Marca a fase como concluída
        ph["status"] = "concluida"
        ph["completed_at"] = ts
        ph["completed_by"] = technician

        # 3. Executa Regras Automáticas A e B nos ativos vinculados
        conn.execute("SAVEPOINT apply_phase_rules")
        try:
            rule_logs = execute_phase_rules(
                conn=conn,
                ticket_id=ticket_id,
                external_ref=row["external_ref"],
                phase_state=ph,
                technician=technician,
                item_recipients=state.get("item_recipients", {}),
            )
        except ValueError as exc:
            conn.execute("ROLLBACK TO SAVEPOINT apply_phase_rules")
            conn.execute("RELEASE SAVEPOINT apply_phase_rules")
            return {"ok": False, "errors": [str(exc)], "rule_logs": []}
        conn.execute("RELEASE SAVEPOINT apply_phase_rules")
        rule_logs += _bind_delivered_chips(conn, ticket_id, state)
        ph["rules_execution_log"] = rule_logs

        timeline = state.setdefault("timeline", [])
        timeline.insert(
            0,
            {
                "timestamp": ts,
                "actor": technician,
                "message": f"Fase '{ph['title']}' concluída.",
            },
        )
        for rlog in rule_logs:
            timeline.insert(
                0,
                {
                    "timestamp": ts,
                    "actor": "Regra Automática",
                    "message": rlog,
                },
            )

        # 4. Avança para a próxima fase ou conclui o chamado se era a última
        next_index = phase_index + 1
        new_ticket_status = str(row["status"])
        completed_at = row["completed_at"]

        if next_index < len(phases):
            if phases[next_index].get("status") == "pendente":
                phases[next_index]["status"] = "em_andamento"
            current_idx_to_save = next_index
        else:
            current_idx_to_save = phase_index
            new_ticket_status = "concluido"
            completed_at = ts
            timeline.insert(
                0,
                {
                    "timestamp": ts,
                    "actor": technician,
                    "message": "Todas as fases foram concluídas! Atendimento encerrado com sucesso.",
                },
            )

        conn.execute(
            """
            UPDATE tickets
            SET status = ?, current_phase_index = ?, state_json = ?, updated_at = ?, completed_at = ?
            WHERE id = ?
            """,
            (
                new_ticket_status,
                current_idx_to_save,
                json.dumps(state, ensure_ascii=False),
                ts,
                completed_at,
                ticket_id,
            ),
        )

        return {
            "ok": True,
            "errors": [],
            "rule_logs": rule_logs,
            "ticket_completed": new_ticket_status == "concluido",
            "next_phase_index": current_idx_to_save,
        }


def update_ticket_status_and_notes(
    ticket_id: int,
    status: str,
    notes: str,
    technician: str,
) -> None:
    if status not in ("em_andamento", "pausado", "concluido", "cancelado"):
        raise ValueError("Selecione um status válido.")
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, state_json, completed_at FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise ValueError("Chamado não encontrado.")
        state = json.loads(row["state_json"] or "{}")
        if row["status"] == "concluido" and status != "concluido":
            raise ValueError("Um chamado concluído fica no histórico. Abra um novo atendimento.")
        if row["status"] == "cancelado" and status in ("em_andamento", "pausado"):
            linked = conn.execute("SELECT asset_id FROM ticket_assets WHERE ticket_id = ?", (ticket_id,)).fetchall()
            if any(not get_available_asset(conn, item["asset_id"], type_slugs=accepted_asset_types(state))
                   for item in linked):
                raise ValueError("Um ativo deste chamado não pode ser reservado novamente. Abra um novo atendimento.")
        if status == "concluido":
            phases = state.get("phases", [])
            unfinished = [phase.get("title", "Fase") for phase in phases if phase.get("status") != "concluida"]
            if unfinished:
                raise ValueError("Não é possível concluir: há fases pendentes: " + ", ".join(unfinished))
        if status != row["status"]:
            state.setdefault("timeline", []).insert(
                0,
                {
                    "timestamp": ts,
                    "actor": technician,
                    "message": f"Status do chamado alterado de '{row['status']}' para '{status}'.",
                },
            )
        comp_at = (row["completed_at"] or ts) if status == "concluido" else None
        conn.execute(
            "UPDATE tickets SET status = ?, notes = ?, state_json = ?, updated_at = ?, completed_at = ? WHERE id = ?",
            (status, notes.strip(), json.dumps(state, ensure_ascii=False), ts, comp_at, ticket_id),
        )


def delete_ticket(ticket_id: int) -> List[str]:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            raise ValueError("Chamado não encontrado.")
        if ticket["status"] in ("concluido", "cancelado") or conn.execute("""
            SELECT 1 FROM ticket_assets WHERE ticket_id = ?
            UNION ALL SELECT 1 FROM asset_movements WHERE ticket_id = ? LIMIT 1
        """, (ticket_id, ticket_id)).fetchone():
            raise ValueError("Este chamado fica no histórico. Cancele-o se ainda estiver aberto.")
        att_rows = conn.execute(
            "SELECT stored_filename FROM attachments WHERE owner_type = 'ticket' AND owner_id = ?",
            (ticket_id,),
        ).fetchall()
        stored_files = [str(r["stored_filename"]) for r in att_rows]
        conn.execute("DELETE FROM attachments WHERE owner_type = 'ticket' AND owner_id = ?", (ticket_id,))
        conn.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
        return stored_files


def _append_timeline_in_conn(conn, ticket_id: int, actor: str, message: str) -> None:
    ts = now_iso()
    row = conn.execute("SELECT state_json FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not row:
        return
    state = json.loads(row["state_json"] or "{}")
    state.setdefault("timeline", []).insert(
        0,
        {"timestamp": ts, "actor": actor, "message": message},
    )
    conn.execute(
        "UPDATE tickets SET state_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(state, ensure_ascii=False), ts, ticket_id),
    )


# =====================================================================
# 5. ANEXOS E FOTOS DO CHAMADO
# =====================================================================
def add_ticket_attachment(
    ticket_id: int,
    original_filename: str,
    stored_filename: str,
    mime_type: str,
    file_size: int,
    description: str,
    uploaded_by: str,
) -> int:
    ts = now_iso()
    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO attachments
            (owner_type, owner_id, original_filename, stored_filename, mime_type,
             file_size, description, uploaded_by, created_at)
            VALUES ('ticket', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ticket_id, original_filename, stored_filename, mime_type, file_size, description.strip(), uploaded_by, ts),
        )
        _append_timeline_in_conn(conn, ticket_id, uploaded_by, f"Anexo adicionado ao chamado: '{original_filename}'.")
        return int(cur.lastrowid)


def get_ticket_attachment(attachment_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM attachments WHERE id = ? AND owner_type = 'ticket'",
            (attachment_id,),
        ).fetchone()
        return dict(row) if row else None


def delete_ticket_attachment(ticket_id: int, attachment_id: int) -> Optional[Dict[str, Any]]:
    att = get_ticket_attachment(attachment_id)
    if not att or int(att["owner_id"]) != ticket_id:
        return None
    with db_session() as conn:
        conn.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
    return att



# Pessoa já conhecida pelo roteiro: quem está com o item (não vale para "Novo responsável")
_HOLDER_FIELDS = ("quem_devolve", "quem_estava", "quem_entrega", "desligado")


def start_management_ticket(slug: str, external_ref: str, asset_ids: List[int], registration: str,
                            technician: str) -> int:
    """Abre um roteiro de gestão (transferência, devolução, perda...) já com os itens e a pessoa preenchidos."""
    if not external_ref.strip():
        raise ValueError("Informe o nº do chamado no Qualitor.")
    template = next((t for t in modelos_service.list_ticket_templates() if t["slug"] == slug and t["is_active"]), None)
    if not template:
        raise ValueError("Roteiro não encontrado ou desativado.")
    if not asset_ids:
        raise ValueError("Nenhum item para este atendimento.")
    ticket_id = create_ticket(template["id"], external_ref, "", "", None, "", technician,
                              [{"asset_id": asset_id, "asset_role": "Principal"} for asset_id in asset_ids])
    first = template["structure"]["phases"][0] if template["structure"].get("phases") else {}
    field = next((f for f in first.get("fields", []) if f.get("key") in _HOLDER_FIELDS), None)
    if field and registration:
        save_phase_details(ticket_id, 0, {field["key"]: registration}, "")
    return ticket_id


SEARCH_SCOPES = [
    ("tudo", "Tudo"), ("pessoas", "Pessoas"), ("itens", "Itens"), ("linha", "Linhas"), ("iccid", "ICCID"),
    ("imei", "IMEI"), ("numero", "Nº do aparelho"), ("cr", "CR"), ("chamados", "Chamados"),
]
_FIELD_SCOPES = {
    "linha": ("numero_linha", "linha_vinculada"),
    "iccid": ("iccid",),
    "imei": ("imei_1", "imei_2", "imei_serial"),
    "numero": ("numero_aparelho",),
}


def split_terms(text: str) -> List[str]:
    """Vários termos de uma vez: um por linha, ou separados por vírgula / ponto e vírgula / tab."""
    parts = [part.strip() for part in re.split(r"[\n;,\t]+", text or "")]
    return list(dict.fromkeys(part for part in parts if part))


def _assets_by_fields(conn, keys, term: str, exact: bool) -> List[int]:
    digits = "".join(ch for ch in term if ch.isdigit())
    value = digits if keys[0] in ("numero_linha", "imei_1", "iccid") and digits else term
    clauses, params = [], []
    for key in keys:
        if exact:
            clauses.append(f"CAST(json_extract(custom_data, '$.{key}') AS TEXT) = ?")
            params.append(value)
        else:
            clauses.append(f"REPLACE(REPLACE(REPLACE(REPLACE(CAST(json_extract(custom_data, '$.{key}') AS TEXT), '(', ''), ')', ''), '-', ''), ' ', '') LIKE ?")
            params.append(f"%{value}%")
    return [row["id"] for row in conn.execute(
        f"SELECT id FROM assets WHERE json_valid(custom_data) AND ({' OR '.join(clauses)}) LIMIT 50", params)]


def _asset_cards(conn, ids: List[int]) -> List[Dict[str, Any]]:
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    rows = conn.execute(f"""
        SELECT a.id, a.tag_code, a.display_name, a.status_key, a.current_holder, a.custom_data,
               et.name AS type_name, et.statuses_schema,
               CASE WHEN h.code <> '' THEN h.code || ' - ' || h.name ELSE h.name END AS hierarchy_name,
               (SELECT t.id FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
                WHERE ta.asset_id = a.id AND t.status IN ('em_andamento', 'pausado') LIMIT 1) AS reserved_ticket_id
        FROM assets a JOIN entity_types et ON et.id = a.type_id LEFT JOIN hierarchy_nodes h ON h.id = a.hierarchy_id
        WHERE a.id IN ({marks})
    """, ids).fetchall()
    cards = []
    for row in rows:
        item = dict(row)
        status = next((st for st in json.loads(item.pop("statuses_schema") or "[]") if st["key"] == item["status_key"]), {})
        item["status_label"] = status.get("label", item["status_key"])
        item["status_color"] = status.get("color", "slate")
        try:
            item["custom_data"] = json.loads(item["custom_data"] or "{}")
        except ValueError:
            item["custom_data"] = {}
        cards.append(item)
    order = {asset_id: n for n, asset_id in enumerate(ids)}
    return sorted(cards, key=lambda card: order.get(card["id"], 0))


def _search_one(term: str, scope: str) -> Dict[str, Any]:
    from app.modules.ativos import service as ativos

    folded = term.casefold()
    digits = "".join(ch for ch in term if ch.isdigit())
    out = {"people": [], "items": [], "tickets": [], "crs": [], "lines": []}

    if scope in ("tudo", "pessoas"):
        for user in ativos.list_users():
            haystack = " ".join(str(user.get(k) or "") for k in
                                ("name", "registration", "cr_code", "cr_name", "role", "email", "address")).casefold()
            if folded in haystack:
                user["items"] = ativos.list_user_links(user["holder"], user["previous_holders"])["assets"]
                out["people"].append(user)
        out["people"] = out["people"][:15]

    with db_session() as conn:
        if scope in _FIELD_SCOPES:
            ids = _assets_by_fields(conn, _FIELD_SCOPES[scope], term, exact=scope == "numero")
            out["items"] = _asset_cards(conn, ids)
            if scope == "linha" and len(digits) >= 4:
                used = {str(i["custom_data"].get("numero_linha") or i["custom_data"].get("linha_vinculada") or "") for i in out["items"]}
                out["lines"] = [row["n"] for row in conn.execute(
                    "SELECT json_extract(value_json, '$.number') AS n FROM app_settings WHERE key GLOB 'phone_line:*' "
                    "AND key LIKE ? LIMIT 20", (f"%{digits}%",)) if row["n"] not in used]
        elif scope in ("tudo", "itens"):
            found = {}
            for query in dict.fromkeys([term] + ([digits] if len(digits) >= 6 and digits != term else [])):
                for item in ativos.list_assets(per_page=30, search=query, include_reservation=True)["items"]:
                    found.setdefault(item["id"], item)
            out["items"] = list(found.values())[:30]

        if scope in ("tudo", "cr"):
            for node in conn.execute("""
                SELECT id, code, name, tree_name FROM hierarchy_nodes
                WHERE code LIKE ? OR name LIKE ? ORDER BY code LIMIT 10
            """, (f"%{term}%", f"%{term}%")):
                people = [u for u in ativos.list_users() if u["hierarchy_id"] == node["id"]]
                item_ids = [r["id"] for r in conn.execute("SELECT id FROM assets WHERE hierarchy_id = ? LIMIT 50", (node["id"],))]
                out["crs"].append({"id": node["id"], "label": " - ".join(x for x in (node["code"], node["name"]) if x),
                                   "tree": node["tree_name"], "people": people, "items": _asset_cards(conn, item_ids)})

        if scope in ("tudo", "chamados"):
            tickets = {t["id"]: t for t in list_tickets(search=term, per_page=20)["items"]}
            extra = set()
            if scope == "tudo":
                if out["items"]:
                    marks = ", ".join("?" for _ in out["items"])
                    extra |= {r["ticket_id"] for r in conn.execute(
                        f"SELECT DISTINCT ticket_id FROM ticket_assets WHERE asset_id IN ({marks})", [i["id"] for i in out["items"]])}
                for person in out["people"]:
                    extra |= {r["id"] for r in conn.execute(
                        "SELECT id FROM tickets WHERE state_json LIKE ? LIMIT 20", (f'%"{person["registration"]}"%',))}
            out["_extra_tickets"] = extra - set(tickets)
            out["tickets"] = list(tickets.values())
    for ticket_id in out.pop("_extra_tickets", set()):
        ticket = get_ticket(ticket_id)
        if ticket:
            phases = ticket["state"].get("phases", [])
            idx = int(ticket.get("current_phase_index") or 0)
            ticket["current_phase_title"] = phases[idx]["title"] if 0 <= idx < len(phases) else ""
            out["tickets"].append(ticket)
    out["tickets"] = sorted(out["tickets"], key=lambda t: (t["status"] not in ("em_andamento", "pausado"), -t["id"]))[:20]
    return out


def search_everything(text: str, scope: str = "tudo") -> Dict[str, Any]:
    """Busca geral com filtro e vários termos de uma vez. Para vários termos, diz o que achou de cada um."""
    scope = scope if scope in dict(SEARCH_SCOPES) else "tudo"
    terms = split_terms(text)
    empty = {"people": [], "items": [], "tickets": [], "crs": [], "lines": [], "terms": [], "multi": False}
    if not terms:
        return empty
    merged = dict(empty, multi=len(terms) > 1)
    seen = {key: set() for key in ("people", "items", "tickets", "crs")}
    for term in terms:
        found = _search_one(term, scope)
        hits = []
        for key, ident in (("people", "registration"), ("items", "id"), ("tickets", "id"), ("crs", "id")):
            for entry in found[key]:
                hits.append((key, entry))
                if entry[ident] not in seen[key]:
                    seen[key].add(entry[ident])
                    merged[key].append(entry)
        merged["lines"] += [line for line in found["lines"] if line not in merged["lines"]]
        merged["terms"].append({"term": term, "count": len(hits) + len(found["lines"]), "first": hits[0] if hits else None})
    return merged
