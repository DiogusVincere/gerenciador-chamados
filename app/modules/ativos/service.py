import json
import re
from typing import Any, Dict, List, Optional

from app.database import db_session, now_iso
from app.modules.configuracao.service import create_hierarchy_node


def _get_default_status(statuses: List[Dict[str, Any]]) -> str:
    for status in statuses:
        if status.get("is_default"):
            return str(status["key"])
    return str(statuses[0]["key"] if statuses else "disponivel")


def _parse_custom_data(raw: str) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


_AVAILABLE_ASSET = """
    TRIM(COALESCE(a.current_holder, '')) = ''
    AND a.status_key = COALESCE((
        SELECT json_extract(value, '$.key')
        FROM json_each(et.statuses_schema)
        ORDER BY COALESCE(json_extract(value, '$.is_default'), 0) DESC, CAST(key AS INTEGER)
        LIMIT 1
    ), 'disponivel')
    AND NOT EXISTS (
        SELECT 1 FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
        WHERE ta.asset_id = a.id AND t.status IN ('em_andamento', 'pausado')
    )
"""


def stock_for_ticket(search: str, type_slugs):
    available = list_assets(per_page=100, search=search, stock_only=True, type_slugs=type_slugs)["items"]
    if not search.strip() and available:
        return available, []
    matches = list_assets(per_page=25, search=search, include_reservation=True)["items"]
    unavailable = []
    for item in matches:
        if item["current_holder"]:
            reason = "Em uso" if item["status_key"] == "em_uso" else "Com responsável"
        elif item["status_key"] != _get_default_status(json.loads(item["statuses_schema"])):
            reason = item["status_label"]
        elif type_slugs and item["type_slug"] not in type_slugs:
            reason = "Tipo incompatível com este atendimento"
        elif item["reserved_ticket_id"]:
            reason = "Reservado em outro chamado"
        else:
            continue
        unavailable.append({**item, "unavailable_reason": reason})
    return available, unavailable[:10]


def _asset_types_condition(type_slugs):
    if not type_slugs:
        return "1 = 1"
    placeholders = ", ".join("?" for _ in type_slugs)
    return f"et.slug IN ({placeholders})"


def get_available_asset(conn, asset_id: int, *, type_slugs=()):
    return conn.execute(
        f"""SELECT a.tag_code, a.display_name FROM assets a
            JOIN entity_types et ON et.id = a.type_id
            WHERE a.id = ? AND ({_AVAILABLE_ASSET}) AND {_asset_types_condition(type_slugs)}""",
        (asset_id, *type_slugs),
    ).fetchone()


_PHONE_TYPE = """
    (et.slug = 'celular-corporativo' OR EXISTS (
        SELECT 1 FROM json_each(et.fields_schema) WHERE json_extract(value, '$.key') = 'imei_1'
    ))
"""


def is_phone_asset(conn, asset_id: int) -> bool:
    return conn.execute(
        f"""SELECT 1 FROM assets a JOIN entity_types et ON et.id = a.type_id
            WHERE a.id = ? AND {_PHONE_TYPE}""", (asset_id,),
    ).fetchone() is not None


def get_registered_user(conn, registration: str):
    row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?",
                       (f"asset_user:{registration}",)).fetchone()
    if not row:
        return None
    user = json.loads(row["value_json"])
    user["holder"] = f"{user['name']} ({user['registration']})"
    return user


def validate_single_phone_holder(conn, asset_id: int, holder: str) -> None:
    if not holder or not is_phone_asset(conn, asset_id):
        return
    labels = {holder}
    user = None
    if holder.endswith(")") and " (" in holder:
        registration = holder.rsplit(" (", 1)[1][:-1]
        user = get_registered_user(conn, registration)
        if user and holder not in (user["holder"], *user.get("previous_holders", [])):
            raise ValueError("Selecione o nome correspondente à matrícula cadastrada.")
    else:
        matches = conn.execute("""
            SELECT json_extract(value_json, '$.registration') AS registration
            FROM app_settings
            WHERE key GLOB 'asset_user:*' AND json_extract(value_json, '$.name') = ? COLLATE NOCASE
            LIMIT 2
        """, (holder,)).fetchall()
        if len(matches) > 1:
            raise ValueError("Há usuários com o mesmo nome. Escolha pela matrícula.")
        if matches:
            user = get_registered_user(conn, matches[0]["registration"])
    if user:
        labels.update([user["holder"], *user.get("previous_holders", [])])
        homonyms = conn.execute("""
            SELECT COUNT(*) FROM app_settings
            WHERE key GLOB 'asset_user:*' AND json_extract(value_json, '$.name') = ? COLLATE NOCASE
        """, (user["name"],)).fetchone()[0]
        if homonyms == 1:
            labels.add(user["name"])
    placeholders = ", ".join("?" for _ in labels)
    existing = conn.execute(
        f"""SELECT a.tag_code FROM assets a JOIN entity_types et ON et.id = a.type_id
            WHERE a.id <> ? AND {_PHONE_TYPE}
            AND TRIM(a.current_holder) COLLATE NOCASE IN ({placeholders}) LIMIT 1""",
        (asset_id, *labels),
    ).fetchone()
    if existing:
        raise ValueError(
            f"{holder} já está com o aparelho {existing['tag_code']}. "
            "Registre a devolução do aparelho atual antes de entregar outro."
        )


def list_users() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute("""
            SELECT json_extract(s.value_json, '$.name') AS name,
                   json_extract(s.value_json, '$.registration') AS registration,
                   json_extract(s.value_json, '$.previous_holders') AS previous_holders,
                   COALESCE(json_extract(s.value_json, '$.email'), '') AS email,
                   COALESCE(json_extract(s.value_json, '$.address'), '') AS address,
                   COALESCE(json_extract(s.value_json, '$.role'), '') AS role,
                   h.id AS hierarchy_id, h.code AS cr_code, h.name AS cr_name
            FROM app_settings s
            LEFT JOIN hierarchy_nodes h ON h.id = json_extract(s.value_json, '$.hierarchy_id')
            WHERE s.key GLOB 'asset_user:*'
            ORDER BY name COLLATE NOCASE, registration
        """).fetchall()
    users = [dict(row) for row in rows]
    for user in users:
        user["holder"] = f"{user['name']} ({user['registration']})"
        user["previous_holders"] = json.loads(user["previous_holders"] or "[]")
    return users


def _resolve_user_cr(conn, hierarchy_id: Optional[int], cr_code: str, cr_name: str) -> int:
    cr_code, cr_name = cr_code.strip().upper(), " ".join(cr_name.split())
    if hierarchy_id is not None:
        if cr_code or cr_name:
            raise ValueError("Escolha um CR existente ou informe um novo.")
        if not conn.execute("SELECT 1 FROM hierarchy_nodes WHERE id = ?", (hierarchy_id,)).fetchone():
            raise ValueError("Selecione um CR cadastrado.")
    else:
        if not cr_code or not cr_name:
            raise ValueError("Selecione um CR ou informe o código e o nome do novo CR.")

        tree_name = "Centros de Custo (CR)"
        candidates = conn.execute(
            "SELECT id, name, tree_name FROM hierarchy_nodes WHERE code = ? COLLATE NOCASE "
            "ORDER BY (tree_name = ?) DESC, id",
            (cr_code, tree_name),
        ).fetchall()
        existing = next((item for item in candidates if item["name"].casefold() == cr_name.casefold()), None)
        if existing:
            hierarchy_id = existing["id"]
        elif any(item["tree_name"] == tree_name for item in candidates):
            raise ValueError(f"O CR {cr_code} já tem outro nome cadastrado. Selecione-o na lista.")
        else:
            hierarchy_id = create_hierarchy_node(tree_name, cr_name, cr_code, connection=conn)

    return hierarchy_id


def create_user(
    name: str,
    registration: str,
    hierarchy_id: Optional[int],
    *,
    cr_code: str = "",
    cr_name: str = "",
    email: str = "",
    address: str = "",
    role: str = "",
) -> None:
    name, registration = " ".join(name.split()), registration.strip().upper()
    email, address = _clean_contact(email, address)
    if not name or not registration:
        raise ValueError("Informe o nome completo e a matrícula.")
    if any(char in registration for char in "()"):
        raise ValueError("Informe a matrícula sem parênteses.")
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        hierarchy_id = _resolve_user_cr(conn, hierarchy_id, cr_code, cr_name)
        data = {"name": name, "registration": registration, "hierarchy_id": hierarchy_id,
                "email": email, "address": address, "role": " ".join((role or "").split())}
        result = conn.execute(
            "INSERT OR IGNORE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (f"asset_user:{registration}", json.dumps(data, ensure_ascii=False), now_iso()),
        )
        if not result.rowcount:
            raise ValueError("Já existe um usuário com essa matrícula.")


def _clean_contact(email: str, address: str):
    email, address = (email or "").strip().lower(), " ".join((address or "").split())
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Informe um e-mail válido.")
    return email, address


def update_user(name: str, registration: str, hierarchy_id: Optional[int], *,
                cr_code: str = "", cr_name: str = "", email: Optional[str] = None,
                address: Optional[str] = None, role: Optional[str] = None) -> None:
    name, registration = " ".join(name.split()), registration.strip().upper()
    if not name:
        raise ValueError("Informe o nome completo.")
    key = f"asset_user:{registration}"
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
        if not row:
            raise ValueError("Usuário não encontrado.")
        user = json.loads(row["value_json"])
        old_holder = f"{user['name']} ({registration})"
        new_holder = f"{name} ({registration})"
        aliases = set(user.get("previous_holders", []))
        if old_holder != new_holder:
            aliases.add(old_holder)
            aliases.discard(new_holder)
            conn.execute("UPDATE assets SET current_holder = ?, updated_at = ? WHERE current_holder = ?",
                         (new_holder, now_iso(), old_holder))
        user.update(name=name, hierarchy_id=_resolve_user_cr(conn, hierarchy_id, cr_code, cr_name),
                    previous_holders=sorted(aliases))
        if email is not None or address is not None:
            clean_email, clean_address = _clean_contact(email if email is not None else user.get("email", ""),
                                                        address if address is not None else user.get("address", ""))
            user.update(email=clean_email, address=clean_address)
        if role is not None:
            user["role"] = " ".join(role.split())
        conn.execute("UPDATE app_settings SET value_json = ?, updated_at = ? WHERE key = ?",
                     (json.dumps(user, ensure_ascii=False), now_iso(), key))


def list_user_links(holder: str, previous_holders=()) -> Dict[str, Any]:
    holders = (holder, *previous_holders)
    placeholders = ", ".join("?" for _ in holders)
    with db_session() as conn:
        assets = conn.execute("""
            SELECT a.id, a.tag_code, a.display_name, et.name AS type_name
            FROM assets a JOIN entity_types et ON et.id = a.type_id
            WHERE a.current_holder = ?
            ORDER BY et.name, a.display_name, a.tag_code
        """, (holder,)).fetchall()
        movements = conn.execute(f"""
            SELECT m.created_at, m.movement_type, m.technician, m.from_holder, m.to_holder,
                   a.id, a.tag_code, a.display_name, t.id AS ticket_id, t.external_ref
            FROM asset_movements m JOIN assets a ON a.id = m.asset_id
            LEFT JOIN tickets t ON t.id = m.ticket_id
            WHERE m.from_holder IN ({placeholders}) OR m.to_holder IN ({placeholders})
            ORDER BY m.created_at DESC, m.id DESC
        """, holders * 2).fetchall()
    return {"assets": assets, "movements": movements}


def list_assets(
    page: int = 1,
    per_page: int = 25,
    search: str = "",
    type_id: Optional[int] = None,
    status_key: str = "",
    hierarchy_id: Optional[int] = None,
    stock_only: bool = False,
    type_slugs=(),
    include_reservation: bool = False,
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    per_page = max(10, min(200, int(per_page or 25)))
    where = ["1=1"]
    params: List[Any] = []

    if search:
        term = f"%{search.strip()}%"
        where.append("(a.tag_code LIKE ? OR a.display_name LIKE ? OR a.notes LIKE ? OR a.current_holder LIKE ? OR a.custom_data LIKE ? OR h.code LIKE ? OR h.name LIKE ?)")
        params.extend([term] * 7)
    if type_id:
        where.append("a.type_id = ?")
        params.append(type_id)
    if status_key:
        where.append("a.status_key = ?")
        params.append(status_key)
    if hierarchy_id:
        where.append("a.hierarchy_id = ?")
        params.append(hierarchy_id)

    if stock_only:
        where.append(f"({_AVAILABLE_ASSET})")
    if type_slugs:
        where.append(_asset_types_condition(type_slugs))
        params.extend(type_slugs)

    reservation_fields = ", reserved.id AS reserved_ticket_id, reserved.external_ref AS reserved_ref" if include_reservation else ""
    reservation_join = """
        LEFT JOIN tickets reserved ON reserved.id = (
            SELECT t.id FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
            WHERE ta.asset_id = a.id AND t.status IN ('em_andamento', 'pausado')
            ORDER BY t.id DESC LIMIT 1
        )
    """ if include_reservation else ""

    sql_where = " AND ".join(where)
    with db_session() as conn:
        total = conn.execute(
            f"""SELECT COUNT(*) AS c FROM assets a
                JOIN entity_types et ON et.id = a.type_id
                LEFT JOIN hierarchy_nodes h ON h.id = a.hierarchy_id
                WHERE {sql_where}""",
            params,
        ).fetchone()["c"]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = conn.execute(
            f"""
            SELECT a.*, et.name AS type_name, et.slug AS type_slug, et.fields_schema, et.statuses_schema,
                   CASE WHEN h.code <> '' THEN h.code || ' - ' || h.name ELSE h.name END AS hierarchy_name{reservation_fields}
            FROM assets a
            JOIN entity_types et ON et.id = a.type_id
            LEFT JOIN hierarchy_nodes h ON h.id = a.hierarchy_id
            {reservation_join}
            WHERE {sql_where}
            ORDER BY a.updated_at DESC, a.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [per_page, (page - 1) * per_page],
        ).fetchall()

    items = []
    for row in rows:
        item = dict(row)
        custom_map = _parse_custom_data(item["custom_data"])
        item["custom_data"] = custom_map
        fields_list = json.loads(item["fields_schema"] or "[]")
        item["table_fields"] = [
            {
                "label": f.get("label", f.get("key", "")),
                "value": ("Sim" if custom_map.get(f["key"]) in (True, "true", "True", 1) else "Não")
                if f.get("field_type") == "boolean"
                else custom_map.get(f["key"], ""),
            }
            for f in fields_list
            if f.get("show_in_table") and custom_map.get(f.get("key"), "") not in ("", None)
        ]
        statuses_list = json.loads(item["statuses_schema"] or "[]")
        status_obj = next((s for s in statuses_list if s["key"] == item["status_key"]), None)
        item["status_label"] = status_obj["label"] if status_obj else item["status_key"]
        item["status_color"] = status_obj.get("color", "slate") if status_obj else "slate"
        items.append(item)

    return {"items": items, "total": total, "page": page, "pages": pages, "per_page": per_page}


def get_asset(asset_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT a.*, et.name AS type_name, et.slug AS type_slug,
                   et.fields_schema, et.statuses_schema,
                   CASE WHEN h.code <> '' THEN h.code || ' - ' || h.name ELSE h.name END AS hierarchy_name, h.tree_name AS hierarchy_tree
            FROM assets a
            JOIN entity_types et ON et.id = a.type_id
            LEFT JOIN hierarchy_nodes h ON h.id = a.hierarchy_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
        if not row:
            return None

        item = dict(row)
        item["custom_data"] = _parse_custom_data(item["custom_data"])
        item["fields"] = json.loads(item["fields_schema"] or "[]")
        item["statuses"] = json.loads(item["statuses_schema"] or "[]")
        item["movements"] = [dict(r) for r in conn.execute(
            "SELECT m.*, t.external_ref FROM asset_movements m LEFT JOIN tickets t ON t.id = m.ticket_id "
            "WHERE m.asset_id = ? ORDER BY m.created_at DESC, m.id DESC",
            (asset_id,),
        ).fetchall()]
        item["attachments"] = [dict(r) for r in conn.execute(
            "SELECT * FROM attachments WHERE owner_type = 'asset' AND owner_id = ? ORDER BY created_at DESC, id DESC",
            (asset_id,),
        ).fetchall()]
        return item


def _normalize_field_value(field: Dict[str, Any], form_value: Any) -> Any:
    if form_value is None:
        form_value = ""
    field_type = field.get("field_type", "text")
    if field_type == "boolean":
        return str(form_value).lower() in ("1", "true", "on", "yes", "sim")
    if field_type == "number":
        text = str(form_value).strip()
        if text == "":
            return ""
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return text
    return str(form_value)


def intake_fields(fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    text_fields = {field["key"]: field for field in fields if field.get("field_type") == "text"}
    barcode = next((text_fields[key] for key in ("imei_1", "iccid", "imei_serial") if key in text_fields), None)
    individual_keys = {"numero_aparelho", "imei_2", "numero_serie", "puk"}
    deferred_keys = {"linha_vinculada", "numero_linha"}
    return {
        "barcode": barcode,
        "model": text_fields.get("marca_modelo"),
        "individual_keys": individual_keys,
        "deferred_keys": deferred_keys,
        "batch_allowed": True,
        # Colunas da planilha de entrada: um valor por item
        "columns": [field for key in ("numero_aparelho", "imei_1", "iccid", "imei_serial", "imei_2", "numero_serie", "puk")
                    for field in fields if field["key"] == key],
    }


def list_models(type_id: int) -> List[str]:
    """Modelos já cadastrados para sugerir no campo (evita digitar diferente)."""
    with db_session() as conn:
        return [row["display_name"] for row in conn.execute(
            "SELECT DISTINCT display_name FROM assets WHERE type_id = ? ORDER BY display_name COLLATE NOCASE", (type_id,))]


def stock_summary() -> List[Dict[str, Any]]:
    """Quantos itens de cada tipo estão disponíveis, em uso e no total."""
    with db_session() as conn:
        types = conn.execute("SELECT id, name, statuses_schema FROM entity_types ORDER BY sort_order, id").fetchall()
        counts = {}
        for row in conn.execute("SELECT type_id, status_key, COUNT(*) AS c FROM assets GROUP BY type_id, status_key"):
            counts.setdefault(row["type_id"], {})[row["status_key"]] = row["c"]
    summary = []
    for item in types:
        default = _get_default_status(json.loads(item["statuses_schema"] or "[]"))
        by_status = counts.get(item["id"], {})
        summary.append({"id": item["id"], "name": item["name"], "available": by_status.get(default, 0),
                        "in_use": by_status.get("em_uso", 0), "total": sum(by_status.values()),
                        "default_status": default})
    return summary


def _validate_asset_code(conn, type_id: int, code: str, barcode_key: Optional[str],
                         barcode: str, *, asset_id: int = 0) -> None:
    if not code:
        raise ValueError("Informe o código do ativo.")
    if barcode_key == "imei_1" and (len(barcode) != 15 or not barcode.isascii() or not barcode.isdecimal()):
        raise ValueError("O IMEI 1 deve ter 15 dígitos.")
    barcode_path = f"$.{barcode_key}" if barcode_key and barcode else None
    if conn.execute(
        """SELECT 1 FROM assets WHERE id <> ? AND (
             tag_code = ? OR
             (? IS NOT NULL AND (tag_code = ? OR
              (type_id = ? AND CAST(json_extract(CASE WHEN json_valid(custom_data)
                THEN custom_data ELSE '{}' END, ?) AS TEXT) IN (?, ?))))
           ) LIMIT 1""",
        (asset_id, code, barcode_path, barcode, type_id, barcode_path, code, barcode),
    ).fetchone():
        raise ValueError(f"O código {code} ou o identificador informado já está cadastrado.")


def create_assets(
    type_id: int,
    codes: List[str],
    display_name: str,
    hierarchy_id: Optional[int],
    notes: str,
    custom_values: Dict[str, Any],
    technician: str,
    *,
    batch: bool = False,
    per_item: Optional[List[Dict[str, Any]]] = None,
) -> List[int]:
    display_name = display_name.strip()
    per_item = per_item or [{} for _ in codes]
    if not display_name or not codes or any(not code for code in codes):
        raise ValueError("Informe o nome ou modelo e pelo menos um código.")
    if len(codes) > 500:
        raise ValueError("Cadastre at? 500 itens por lote.")

    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        type_row = conn.execute(
            "SELECT fields_schema, statuses_schema FROM entity_types WHERE id = ?", (type_id,)
        ).fetchone()
        if not type_row:
            raise ValueError("Tipo de ativo inválido.")
        if hierarchy_id is not None and not conn.execute(
            "SELECT 1 FROM hierarchy_nodes WHERE id = ?", (hierarchy_id,)
        ).fetchone():
            raise ValueError("Localização inválida.")

        fields = json.loads(type_row["fields_schema"] or "[]")
        intake = intake_fields(fields)
        barcode_key = intake["barcode"]["key"] if intake["barcode"] else None
        model_key = intake["model"]["key"] if intake["model"] else None
        status_key = _get_default_status(json.loads(type_row["statuses_schema"] or "[]"))
        common_data = {}
        for field in fields:
            key = field["key"]
            if key == barcode_key or key == model_key:
                continue
            if key in intake["deferred_keys"]:
                common_data[key] = ""
                continue
            if key in intake["individual_keys"] and per_item and any(key in item for item in per_item):
                common_data[key] = ""
                continue
            raw = "" if batch and key in intake["individual_keys"] else custom_values.get(key, "")
            if field.get("required") and field.get("field_type") != "boolean" and not str(raw).strip():
                raise ValueError(f'Preencha o campo “{field["label"]}”.')
            common_data[key] = _normalize_field_value(field, raw)
        if model_key:
            common_data[model_key] = display_name

        asset_ids = []
        for line, code in enumerate(codes, start=1):
            try:
                _validate_asset_code(conn, type_id, code, barcode_key, code)
            except ValueError as exc:
                raise ValueError(f"Item {line}: {exc}") from exc
            custom_data = dict(common_data)
            if barcode_key:
                custom_data[barcode_key] = code
            fields_by_key = {field["key"]: field for field in fields}
            for key, raw in (per_item[line - 1] if line - 1 < len(per_item) else {}).items():
                field = fields_by_key.get(key)
                if not field or key == barcode_key:
                    continue
                if field.get("required") and not str(raw).strip():
                    raise ValueError(f'Item {line}: preencha “{field["label"]}”.')
                custom_data[key] = _normalize_field_value(field, raw)
            number = str(custom_data.get("numero_aparelho") or "").strip()
            if number and conn.execute(
                "SELECT 1 FROM assets WHERE type_id = ? AND json_extract(custom_data, '$.numero_aparelho') = ? LIMIT 1",
                (type_id, number),
            ).fetchone():
                raise ValueError(f"Item {line}: o Nº do aparelho {number} já existe.")

            cur = conn.execute(
                """
                INSERT INTO assets
                (type_id, tag_code, display_name, status_key, current_holder, hierarchy_id,
                 custom_data, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?)
                """,
                (type_id, code, display_name, status_key, hierarchy_id,
                 json.dumps(custom_data, ensure_ascii=False), notes.strip(), ts, ts),
            )
            asset_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO asset_movements
                (asset_id, movement_type, from_status, to_status, from_holder, to_holder,
                 from_hierarchy_id, to_hierarchy_id, technician, notes, details_json, created_at)
                VALUES (?, 'Criacao', '', ?, '', '', NULL, ?, ?, 'Ativo cadastrado', '{}', ?)
                """,
                (asset_id, status_key, hierarchy_id, technician, ts),
            )
            asset_ids.append(asset_id)
        return asset_ids


def update_asset(
    asset_id: int,
    tag_code: str,
    display_name: str,
    hierarchy_id: Optional[int],
    notes: str,
    custom_values: Dict[str, Any],
    technician: str = "Paulo",
) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT a.*, et.fields_schema
            FROM assets a JOIN entity_types et ON et.id = a.type_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
        if not row:
            raise ValueError("Ativo não encontrado.")

        fields = json.loads(row["fields_schema"] or "[]")
        if not display_name.strip():
            raise ValueError("Informe o nome ou modelo.")
        if hierarchy_id is not None and not conn.execute(
            "SELECT 1 FROM hierarchy_nodes WHERE id = ?", (hierarchy_id,)
        ).fetchone():
            raise ValueError("Localização inválida.")
        intake = intake_fields(fields)
        custom_data = {}
        for field in fields:
            key = field["key"]
            raw = custom_values.get(key, "")
            if field.get("required") and key not in intake["deferred_keys"] and field.get("field_type") != "boolean" and not str(raw).strip():
                raise ValueError(f'Preencha o campo "{field["label"]}".')
            custom_data[key] = _normalize_field_value(field, raw)
        barcode_key = intake["barcode"]["key"] if intake["barcode"] else None
        barcode = str(custom_data.get(barcode_key, "")).strip()
        _validate_asset_code(conn, row["type_id"], tag_code.strip(), barcode_key, barcode, asset_id=asset_id)
        if barcode_key:
            custom_data[barcode_key] = barcode
        old_hierarchy = row["hierarchy_id"]

        conn.execute(
            """
            UPDATE assets SET tag_code = ?, display_name = ?,
                             hierarchy_id = ?, custom_data = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                tag_code.strip(), display_name.strip(),
                hierarchy_id, json.dumps(custom_data, ensure_ascii=False), notes.strip(), ts, asset_id,
            ),
        )

        if old_hierarchy != hierarchy_id:
            conn.execute(
                """
                INSERT INTO asset_movements
                (asset_id, movement_type, from_status, to_status, from_holder, to_holder,
                 from_hierarchy_id, to_hierarchy_id, technician, notes, details_json, created_at)
                VALUES (?, 'Edicao', ?, ?, ?, ?, ?, ?, ?, 'Alteração feita pelo cadastro do ativo', '{}', ?)
                """,
                (
                    asset_id, row["status_key"], row["status_key"], row["current_holder"], row["current_holder"],
                    old_hierarchy, hierarchy_id, technician, ts,
                ),
            )


def register_movement(
    asset_id: int,
    movement_type: str,
    to_status: str,
    to_holder: str,
    to_hierarchy_id: Optional[int],
    technician: str,
    notes: str,
) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        asset = conn.execute(
            """SELECT a.*, et.statuses_schema FROM assets a
               JOIN entity_types et ON et.id = a.type_id WHERE a.id = ?""", (asset_id,)
        ).fetchone()
        if not asset:
            raise ValueError("Ativo não encontrado.")

        if conn.execute("""
            SELECT 1 FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
            WHERE ta.asset_id = ? AND t.status IN ('em_andamento', 'pausado')
        """, (asset_id,)).fetchone():
            raise ValueError("Desvincule o ativo do chamado aberto antes de registrar uma movimentação manual.")

        from_status = str(asset["status_key"] or "")
        from_holder = str(asset["current_holder"] or "")
        from_hierarchy_id = asset["hierarchy_id"]
        statuses = json.loads(asset["statuses_schema"] or "[]")
        to_holder = to_holder.strip()
        if movement_type == "Devolucao":
            to_status = _get_default_status(statuses)
            to_holder = ""
        elif movement_type == "Baixa":
            to_status = to_status or "baixado"
            if to_status not in {status["key"] for status in statuses} or to_status == _get_default_status(statuses):
                raise ValueError("Escolha um status de baixa diferente do status de estoque.")
            to_holder = ""
        elif statuses and to_status not in {status["key"] for status in statuses}:
            raise ValueError("Selecione um status válido para este ativo.")
        if movement_type == "Entrega" and not to_holder:
            raise ValueError("Selecione o usuário que vai receber o ativo.")
        if from_holder and to_holder and from_holder != to_holder:
            raise ValueError("Registre a devolução antes de entregar o ativo a outro usuário.")

        validate_single_phone_holder(conn, asset_id, to_holder)

        conn.execute(
            """
            UPDATE assets SET status_key = ?, current_holder = ?, hierarchy_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (to_status, to_holder.strip(), to_hierarchy_id, ts, asset_id),
        )
        conn.execute(
            """
            INSERT INTO asset_movements
            (asset_id, movement_type, from_status, to_status, from_holder, to_holder,
             from_hierarchy_id, to_hierarchy_id, technician, notes, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)
            """,
            (
                asset_id, movement_type, from_status, to_status, from_holder, to_holder.strip(),
                from_hierarchy_id, to_hierarchy_id, technician, notes.strip(), ts,
            ),
        )


def add_attachment(
    asset_id: int,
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
            VALUES ('asset', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (asset_id, original_filename, stored_filename, mime_type, file_size, description.strip(), uploaded_by, ts),
        )
        return int(cur.lastrowid)


def get_attachment(attachment_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM attachments WHERE id = ? AND owner_type = 'asset'",
            (attachment_id,),
        ).fetchone()
        return dict(row) if row else None


def delete_attachment(asset_id: int, attachment_id: int) -> Optional[Dict[str, Any]]:
    attachment = get_attachment(attachment_id)
    if not attachment or int(attachment["owner_id"]) != asset_id:
        return None
    with db_session() as conn:
        conn.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
    return attachment



def holder_registration(holder: str) -> str:
    """'Maria Souza (9001)' -> '9001'."""
    holder = (holder or "").strip()
    return holder.rsplit(" (", 1)[1][:-1] if holder.endswith(")") and " (" in holder else ""


def _cr_label(conn, hierarchy_id) -> str:
    if not hierarchy_id:
        return ""
    node = conn.execute("SELECT code, name FROM hierarchy_nodes WHERE id = ?", (hierarchy_id,)).fetchone()
    return " - ".join(x for x in (node["code"], node["name"]) if x) if node else ""


def asset_links(asset: Dict[str, Any]) -> Dict[str, Any]:
    """Tudo que está ligado a um item: pessoa, CR, aparelho/chip/linha e chamados."""
    data = asset.get("custom_data") or {}
    with db_session() as conn:
        person = None
        registration = holder_registration(asset.get("current_holder", ""))
        if registration:
            person = get_registered_user(conn, registration)
            if person:
                person["cr"] = _cr_label(conn, person.get("hierarchy_id"))
        tickets = []
        for row in conn.execute("""
            SELECT t.id, t.external_ref, t.template_name_snapshot, t.status, t.current_phase_index, t.state_json, t.updated_at
            FROM ticket_assets ta JOIN tickets t ON t.id = ta.ticket_id
            WHERE ta.asset_id = ? ORDER BY t.id DESC
        """, (asset["id"],)):
            phases = json.loads(row["state_json"] or "{}").get("phases", [])
            idx = int(row["current_phase_index"] or 0)
            tickets.append({"id": row["id"], "external_ref": row["external_ref"], "name": row["template_name_snapshot"],
                            "status": row["status"], "updated_at": row["updated_at"],
                            "step": phases[idx]["title"] if 0 <= idx < len(phases) else ""})
        device, chips = None, []
        if "iccid" in data:
            if data.get("aparelho_vinculado"):
                device = conn.execute("SELECT id, tag_code, display_name, custom_data FROM assets WHERE tag_code = ?",
                                      (data["aparelho_vinculado"],)).fetchone()
                device = dict(device) if device else None
        else:
            chips = [dict(r) for r in conn.execute("""
                SELECT id, tag_code, display_name, json_extract(custom_data, '$.numero_linha') AS line
                FROM assets WHERE json_valid(custom_data) AND json_extract(custom_data, '$.aparelho_vinculado') = ?
            """, (asset["tag_code"],))]
    line = data.get("numero_linha") or data.get("linha_vinculada") or next((c["line"] for c in chips if c["line"]), "")
    return {"person": person, "tickets": tickets,
            "open_ticket": next((t for t in tickets if t["status"] in ("em_andamento", "pausado")), None),
            "device": device, "chips": chips, "line": line}
