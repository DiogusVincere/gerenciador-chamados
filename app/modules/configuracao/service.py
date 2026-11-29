import json
import re
import sqlite3
import unicodedata
from contextlib import nullcontext
from typing import Any, Dict, List, Optional

from app.config_loader import ensure_data_directories, load_config, save_config
from app.database import db_session, now_iso


def slugify(text: str) -> str:
    """Converte um texto livre em identificador (slug) limpo."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")
    return text or "item"


# =====================================================================
# 1. CONFIGURAÇÕES GERAIS & TÉCNICOS DA EQUIPE (app_settings)
# =====================================================================
def get_all_settings() -> Dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute("SELECT key, value_json FROM app_settings WHERE key NOT GLOB 'asset_user:*' AND key NOT GLOB 'phone_line:*'").fetchall()
        result: Dict[str, Any] = {}
        for r in rows:
            try:
                result[r["key"]] = json.loads(r["value_json"])
            except Exception:
                result[r["key"]] = r["value_json"]
        if "system_title" not in result:
            result["system_title"] = "Suporte TI — Telefonia & Internet"
        if "team_members" not in result or not isinstance(result["team_members"], list):
            result["team_members"] = ["Paulo"]
        if "items_per_page" not in result:
            result["items_per_page"] = 25
        return result


def update_setting(key: str, value: Any) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), ts),
        )


def update_general_settings(
    system_title: str,
    team_members_raw: str,
    items_per_page: int,
    data_dir: str,
) -> None:
    members = [m.strip() for m in re.split(r"[,;\n]+", team_members_raw) if m.strip()]
    if not members:
        members = ["Paulo"]
    update_setting("system_title", system_title.strip() or "Suporte TI — Telefonia & Internet")
    update_setting("team_members", members)
    update_setting("items_per_page", max(10, min(200, int(items_per_page or 25))))

    cfg = load_config()
    if data_dir and data_dir.strip():
        cfg["data_dir"] = data_dir.strip()
        save_config(cfg)


# =====================================================================
# 2. TIPOS DE ATIVO E CAMPOS/STATUS DINÂMICOS (entity_types)
# =====================================================================
def list_entity_types() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT et.*,
                   (SELECT COUNT(*) FROM assets a WHERE a.type_id = et.id) AS assets_count
            FROM entity_types et
            ORDER BY et.sort_order ASC, et.id ASC
            """
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["fields"] = json.loads(d["fields_schema"] or "[]")
            d["fields"].sort(key=lambda x: x.get("sort_order", 0))
            d["statuses"] = json.loads(d["statuses_schema"] or "[]")
            items.append(d)
        return items


def get_entity_type(type_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        r = conn.execute(
            """
            SELECT et.*,
                   (SELECT COUNT(*) FROM assets a WHERE a.type_id = et.id) AS assets_count
            FROM entity_types et
            WHERE et.id = ?
            """,
            (type_id,),
        ).fetchone()
        if not r:
            return None
        d = dict(r)
        d["fields"] = json.loads(d["fields_schema"] or "[]")
        d["fields"].sort(key=lambda x: x.get("sort_order", 0))
        d["statuses"] = json.loads(d["statuses_schema"] or "[]")
        return d


def create_entity_type(name: str, icon: str, description: str) -> int:
    ts = now_iso()
    base_slug = slugify(name).replace("_", "-")
    default_statuses = [
        {"key": "disponivel", "label": "Disponível em Estoque", "color": "emerald", "is_default": True},
        {"key": "em_uso", "label": "Em Uso", "color": "blue", "is_default": False},
        {"key": "manutencao", "label": "Em Manutenção", "color": "amber", "is_default": False},
        {"key": "baixado", "label": "Baixado / Inativo", "color": "rose", "is_default": False},
    ]
    with db_session() as conn:
        slug = base_slug
        counter = 1
        while conn.execute("SELECT 1 FROM entity_types WHERE slug = ?", (slug,)).fetchone():
            counter += 1
            slug = f"{base_slug}-{counter}"

        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM entity_types").fetchone()["m"]
        cur = conn.execute(
            """
            INSERT INTO entity_types
            (slug, name, icon, description, fields_schema, statuses_schema, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slug,
                name.strip(),
                icon.strip() or "smartphone",
                description.strip(),
                "[]",
                json.dumps(default_statuses, ensure_ascii=False),
                max_order + 1,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)


def update_entity_type_meta(type_id: int, name: str, icon: str, description: str) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            UPDATE entity_types
            SET name = ?, icon = ?, description = ?, updated_at = ?
            WHERE id = ?
            """,
            (name.strip(), icon.strip() or "smartphone", description.strip(), ts, type_id),
        )


def delete_entity_type(type_id: int) -> Dict[str, Any]:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        count = conn.execute("SELECT COUNT(*) AS c FROM assets WHERE type_id = ?", (type_id,)).fetchone()["c"]
        if count > 0:
            return {
                "ok": False,
                "message": f"Não é possível excluir: existem {count} ativo(s) cadastrados com este tipo.",
            }
        used_by_model = conn.execute("""
            SELECT 1 FROM ticket_templates tt,
                 json_each(tt.structure_json, '$.required_asset_types') required
            WHERE required.value = (SELECT slug FROM entity_types WHERE id = ?)
            LIMIT 1
        """, (type_id,)).fetchone()
        if used_by_model:
            return {"ok": False, "message": "Retire esse tipo dos modelos que o exigem antes de excluí-lo."}
        conn.execute("DELETE FROM entity_types WHERE id = ?", (type_id,))
        return {"ok": True, "message": "Tipo de ativo excluído com sucesso."}


def reorder_entity_types(ordered_ids: List[int]) -> None:
    ts = now_iso()
    with db_session() as conn:
        for idx, tid in enumerate(ordered_ids, start=1):
            conn.execute(
                "UPDATE entity_types SET sort_order = ?, updated_at = ? WHERE id = ?",
                (idx, ts, int(tid)),
            )


# --- Campos Dinâmicos dentro de um Tipo de Ativo ---
def save_field_to_entity_type(
    type_id: int,
    label: str,
    field_type: str,
    required: bool,
    show_in_table: bool,
    placeholder: str,
    options_raw: str,
    existing_key: Optional[str] = None,
) -> None:
    et = get_entity_type(type_id)
    if not et:
        return
    fields: List[Dict[str, Any]] = et["fields"]
    options = [o.strip() for o in re.split(r"[,;\n]+", options_raw or "") if o.strip()]

    if existing_key:
        for f in fields:
            if f["key"] == existing_key:
                f["label"] = label.strip()
                f["field_type"] = field_type
                f["required"] = bool(required)
                f["show_in_table"] = bool(show_in_table)
                f["placeholder"] = placeholder.strip()
                f["options"] = options
                break
    else:
        base_key = slugify(label)
        key = base_key
        existing_keys = {f["key"] for f in fields}
        counter = 1
        while key in existing_keys:
            counter += 1
            key = f"{base_key}_{counter}"

        fields.append(
            {
                "key": key,
                "label": label.strip(),
                "field_type": field_type,
                "required": bool(required),
                "show_in_table": bool(show_in_table),
                "placeholder": placeholder.strip(),
                "options": options,
                "sort_order": len(fields) + 1,
            }
        )

    _persist_entity_fields(type_id, fields)


def delete_field_from_entity_type(type_id: int, field_key: str) -> None:
    et = get_entity_type(type_id)
    if not et:
        return
    fields = [f for f in et["fields"] if f.get("key") != field_key]
    for idx, f in enumerate(fields, start=1):
        f["sort_order"] = idx
    _persist_entity_fields(type_id, fields)


def reorder_fields_of_entity_type(type_id: int, ordered_keys: List[str]) -> None:
    et = get_entity_type(type_id)
    if not et:
        return
    by_key = {f["key"]: f for f in et["fields"]}
    new_fields: List[Dict[str, Any]] = []
    for idx, k in enumerate(ordered_keys, start=1):
        if k in by_key:
            item = by_key.pop(k)
            item["sort_order"] = idx
            new_fields.append(item)
    for item in by_key.values():
        item["sort_order"] = len(new_fields) + 1
        new_fields.append(item)
    _persist_entity_fields(type_id, new_fields)


def _persist_entity_fields(type_id: int, fields: List[Dict[str, Any]]) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            "UPDATE entity_types SET fields_schema = ?, updated_at = ? WHERE id = ?",
            (json.dumps(fields, ensure_ascii=False), ts, type_id),
        )


# --- Status Dinâmicos dentro de um Tipo de Ativo ---
def save_status_to_entity_type(
    type_id: int,
    label: str,
    color: str,
    is_default: bool,
    existing_key: Optional[str] = None,
) -> None:
    et = get_entity_type(type_id)
    if not et:
        return
    statuses: List[Dict[str, Any]] = et["statuses"]

    if is_default:
        for s in statuses:
            s["is_default"] = False

    if existing_key:
        for s in statuses:
            if s["key"] == existing_key:
                s["label"] = label.strip()
                s["color"] = color
                s["is_default"] = bool(is_default)
                break
    else:
        base_key = slugify(label)
        key = base_key
        existing_keys = {s["key"] for s in statuses}
        counter = 1
        while key in existing_keys:
            counter += 1
            key = f"{base_key}_{counter}"

        statuses.append(
            {
                "key": key,
                "label": label.strip(),
                "color": color or "slate",
                "is_default": bool(is_default) or (len(statuses) == 0),
            }
        )

    if statuses and not any(s.get("is_default") for s in statuses):
        statuses[0]["is_default"] = True

    _persist_entity_statuses(type_id, statuses)


def delete_status_from_entity_type(type_id: int, status_key: str) -> Dict[str, Any]:
    et = get_entity_type(type_id)
    if not et:
        return {"ok": False, "message": "Tipo de ativo não encontrado."}
    with db_session() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM assets WHERE type_id = ? AND status_key = ?", (type_id, status_key)).fetchone()["c"]
    if count:
        return {"ok": False, "message": f"Não é possível excluir: {count} ativo(s) ainda usam este status."}
    statuses = [s for s in et["statuses"] if s.get("key") != status_key]
    if statuses and not any(s.get("is_default") for s in statuses):
        statuses[0]["is_default"] = True
    _persist_entity_statuses(type_id, statuses)
    return {"ok": True, "message": "Status removido."}


def reorder_statuses_of_entity_type(type_id: int, ordered_keys: List[str]) -> None:
    et = get_entity_type(type_id)
    if not et:
        return
    by_key = {s["key"]: s for s in et["statuses"]}
    new_statuses: List[Dict[str, Any]] = []
    for k in ordered_keys:
        if k in by_key:
            new_statuses.append(by_key.pop(k))
    for item in by_key.values():
        new_statuses.append(item)
    _persist_entity_statuses(type_id, new_statuses)


def _persist_entity_statuses(type_id: int, statuses: List[Dict[str, Any]]) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            "UPDATE entity_types SET statuses_schema = ?, updated_at = ? WHERE id = ?",
            (json.dumps(statuses, ensure_ascii=False), ts, type_id),
        )


# =====================================================================
# 3. HIERARQUIAS EM ÁRVORE (hierarchy_nodes)
# =====================================================================
def list_hierarchy_trees() -> Dict[str, List[Dict[str, Any]]]:
    """Retorna todas as árvores de hierarquia organizadas com caminho completo (breadcrumb)."""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT h.*,
                   (SELECT COUNT(*) FROM assets a WHERE a.hierarchy_id = h.id) AS assets_count
            FROM hierarchy_nodes h
            ORDER BY h.tree_name ASC, h.sort_order ASC, h.id ASC
            """
        ).fetchall()

    all_nodes = [dict(r) for r in rows]
    by_id = {n["id"]: n for n in all_nodes}

    def location_label(node: Dict[str, Any]) -> str:
        return f'{node["code"]} - {node["name"]}' if node["code"] else node["name"]

    def get_full_path(node: Dict[str, Any]) -> str:
        parts = [location_label(node)]
        curr = node
        visited = {node["id"]}
        while curr.get("parent_id") and curr["parent_id"] in by_id and curr["parent_id"] not in visited:
            visited.add(curr["parent_id"])
            curr = by_id[curr["parent_id"]]
            parts.append(location_label(curr))
        return " > ".join(reversed(parts))

    def get_depth(node: Dict[str, Any]) -> int:
        depth = 0
        curr = node
        visited = {node["id"]}
        while curr.get("parent_id") and curr["parent_id"] in by_id and curr["parent_id"] not in visited:
            visited.add(curr["parent_id"])
            curr = by_id[curr["parent_id"]]
            depth += 1
        return depth

    for n in all_nodes:
        n["full_path"] = get_full_path(n)
        n["depth"] = get_depth(n)

    trees: Dict[str, List[Dict[str, Any]]] = {}
    for n in all_nodes:
        tname = n["tree_name"]
        trees.setdefault(tname, [])

    # Ordena em formato de árvore (pai seguido imediatamente de seus filhos)
    for tname in list(trees.keys()):
        tree_nodes = [n for n in all_nodes if n["tree_name"] == tname]
        children_map: Dict[Optional[int], List[Dict[str, Any]]] = {}
        for n in tree_nodes:
            children_map.setdefault(n["parent_id"], []).append(n)
        for plist in children_map.values():
            plist.sort(key=lambda x: (x["sort_order"], x["id"]))

        ordered: List[Dict[str, Any]] = []

        def walk(parent_id: Optional[int]) -> None:
            for child in children_map.get(parent_id, []):
                ordered.append(child)
                walk(child["id"])

        walk(None)
        # Caso algum nó tenha parent_id órfão
        seen_ids = {o["id"] for o in ordered}
        for n in tree_nodes:
            if n["id"] not in seen_ids:
                ordered.append(n)
        trees[tname] = ordered

    return trees


def create_hierarchy_node(
    tree_name: str,
    name: str,
    code: str = "",
    parent_id: Optional[int] = None,
    *,
    connection: Optional[sqlite3.Connection] = None,
) -> int:
    ts = now_iso()
    clean_tree = tree_name.strip() or "Localização / Setor"
    with (db_session() if connection is None else nullcontext(connection)) as conn:
        max_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS m FROM hierarchy_nodes WHERE tree_name = ? AND COALESCE(parent_id, 0) = COALESCE(?, 0)",
            (clean_tree, parent_id),
        ).fetchone()["m"]
        cur = conn.execute(
            """
            INSERT INTO hierarchy_nodes (tree_name, parent_id, name, code, sort_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clean_tree, parent_id, name.strip(), code.strip(), max_order + 1, ts),
        )
        return int(cur.lastrowid)


def update_hierarchy_node(
    node_id: int,
    name: str,
    code: str,
    parent_id: Optional[int] = None,
) -> None:
    if parent_id == node_id:
        raise ValueError("Um item não pode ser pai de si mesmo.")
    if parent_id:
        with db_session() as conn:
            current_id = parent_id
            visited = set()
            while current_id and current_id not in visited:
                visited.add(current_id)
                if current_id == node_id:
                    raise ValueError("Não é possível colocar o item dentro de um de seus subitens.")
                parent_row = conn.execute("SELECT parent_id FROM hierarchy_nodes WHERE id = ?", (current_id,)).fetchone()
                current_id = parent_row["parent_id"] if parent_row else None
    with db_session() as conn:
        conn.execute(
            """
            UPDATE hierarchy_nodes
            SET name = ?, code = ?, parent_id = ?
            WHERE id = ?
            """,
            (name.strip(), code.strip(), parent_id, node_id),
        )


def delete_hierarchy_node(node_id: int) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        used = conn.execute("""
            WITH RECURSIVE branch(id) AS (
                SELECT id FROM hierarchy_nodes WHERE id = ?
                UNION
                SELECT h.id FROM hierarchy_nodes h JOIN branch b ON h.parent_id = b.id
            )
            SELECT 1 FROM assets WHERE hierarchy_id IN (SELECT id FROM branch)
            UNION ALL SELECT 1 FROM tickets WHERE hierarchy_id IN (SELECT id FROM branch)
            UNION ALL SELECT 1 FROM app_settings
                WHERE key GLOB 'asset_user:*'
                AND json_extract(value_json, '$.hierarchy_id') IN (SELECT id FROM branch)
            LIMIT 1
        """, (node_id,)).fetchone()
        if used:
            raise ValueError("Transfira os usuários, ativos e chamados vinculados antes de excluir este local.")
        conn.execute("DELETE FROM hierarchy_nodes WHERE id = ?", (node_id,))


def reorder_hierarchy_nodes(ordered_ids: List[int]) -> None:
    with db_session() as conn:
        for idx, nid in enumerate(ordered_ids, start=1):
            conn.execute(
                "UPDATE hierarchy_nodes SET sort_order = ? WHERE id = ?",
                (idx, int(nid)),
            )


# =====================================================================
# 4. RESUMO DO PAINEL INICIAL (Dashboard Counters)
# =====================================================================
def get_dashboard_summary() -> Dict[str, Any]:
    dirs = ensure_data_directories()
    with db_session() as conn:
        types_count = conn.execute("SELECT COUNT(*) AS c FROM entity_types").fetchone()["c"]
        assets_count = conn.execute("SELECT COUNT(*) AS c FROM assets").fetchone()["c"]
        hierarchy_count = conn.execute("SELECT COUNT(*) AS c FROM hierarchy_nodes").fetchone()["c"]
        templates_count = conn.execute("SELECT COUNT(*) AS c FROM ticket_templates").fetchone()["c"]
        open_tickets = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE status = 'em_andamento'"
        ).fetchone()["c"]

        recent_tickets = conn.execute(
            """
            SELECT id, external_ref, title, template_name_snapshot, requester_name, technician, status, current_phase_index, updated_at
            FROM tickets
            ORDER BY updated_at DESC
            LIMIT 5
            """
        ).fetchall()

    return {
        "types_count": types_count,
        "assets_count": assets_count,
        "hierarchy_count": hierarchy_count,
        "templates_count": templates_count,
        "open_tickets": open_tickets,
        "recent_tickets": [dict(r) for r in recent_tickets],
        "entity_types": list_entity_types(),
        "data_dir": str(dirs["data_dir"]),
        "db_path": str(dirs["db_path"]),
    }
