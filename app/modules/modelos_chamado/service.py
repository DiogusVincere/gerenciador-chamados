import json
import re
import unicodedata
import uuid
from typing import Any, Dict, List, Optional

from app.database import db_session, now_iso


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")
    return text or "item"


def _new_uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _normalize_structure(raw_json: str) -> Dict[str, Any]:
    """Garante que structure_json sempre siga o contrato oficial do AGENTS.md."""
    try:
        data = json.loads(raw_json or "{}")
    except Exception:
        data = {}

    if not isinstance(data, dict):
        data = {}

    roles = data.get("expected_asset_roles")
    if not isinstance(roles, list):
        roles = ["Aparelho Celular", "Chip SIM"]

    phases = data.get("phases")
    if not isinstance(phases, list):
        phases = []

    for idx, ph in enumerate(phases, start=1):
        if not ph.get("id"):
            ph["id"] = f"phase_{idx}"
        ph.setdefault("title", f"Fase {idx}")
        ph.setdefault("description", "")
        ph.setdefault("help_text", "")
        if not isinstance(ph.get("tasks"), list):
            ph["tasks"] = []
        if not isinstance(ph.get("fields"), list):
            ph["fields"] = []
        if not isinstance(ph.get("rules"), list):
            ph["rules"] = []

    required_types = data.get("required_asset_types")
    if not isinstance(required_types, list):
        required_types = []

    return {
        "expected_asset_roles": roles,
        "required_asset_types": [item for item in required_types if isinstance(item, str) and item],
        "phases": phases,
    }


# =====================================================================
# 1. LISTAGEM E CRUD DE MODELOS / LAYOUTS DE CHAMADO (ticket_templates)
# =====================================================================
def list_ticket_templates() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT tt.*,
                   (SELECT COUNT(*) FROM tickets t WHERE t.template_id = tt.id) AS tickets_count
            FROM ticket_templates tt
            ORDER BY tt.sort_order ASC, tt.id ASC
            """
        ).fetchall()

    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        structure = _normalize_structure(d.get("structure_json", "{}"))
        d["structure"] = structure
        d["phases_count"] = len(structure["phases"])
        d["tasks_count"] = sum(len(p.get("tasks", [])) for p in structure["phases"])
        d["rules_count"] = sum(len(p.get("rules", [])) for p in structure["phases"])
        items.append(d)
    return items


def get_ticket_template(template_id: int) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        r = conn.execute(
            """
            SELECT tt.*,
                   (SELECT COUNT(*) FROM tickets t WHERE t.template_id = tt.id) AS tickets_count
            FROM ticket_templates tt
            WHERE tt.id = ?
            """,
            (template_id,),
        ).fetchone()
        if not r:
            return None
        d = dict(r)
        structure = _normalize_structure(d.get("structure_json", "{}"))
        d["structure"] = structure
        return d


def create_ticket_template(
    name: str,
    category: str,
    description: str,
    icon: str,
    expected_roles_raw: str,
) -> int:
    ts = now_iso()
    base_slug = slugify(name).replace("_", "-")
    roles = [r.strip() for r in re.split(r"[,;\n]+", expected_roles_raw or "") if r.strip()]
    if not roles:
        roles = ["Ativo Principal"]

    initial_structure = {
        "expected_asset_roles": roles,
        "phases": [
            {
                "id": _new_uid("phase"),
                "title": "1. Triagem e Preparação",
                "description": "Conferência inicial do chamado e separação dos ativos/recursos.",
                "help_text": "Adicione aqui dicas passo a passo para você ou sua equipe não esquecerem nenhum detalhe.",
                "tasks": [
                    {
                        "id": _new_uid("task"),
                        "label": "Conferir dados do chamado e vincular ativos envolvidos",
                        "required": True,
                        "tip": "Vincule o aparelho, chip ou modem no topo do atendimento.",
                    }
                ],
                "fields": [],
                "rules": [],
            }
        ],
    }

    with db_session() as conn:
        slug = base_slug
        counter = 1
        while conn.execute("SELECT 1 FROM ticket_templates WHERE slug = ?", (slug,)).fetchone():
            counter += 1
            slug = f"{base_slug}-{counter}"

        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM ticket_templates").fetchone()["m"]
        cur = conn.execute(
            """
            INSERT INTO ticket_templates
            (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                slug,
                name.strip(),
                category.strip() or "Telefonia & Internet",
                description.strip(),
                icon.strip() or "clipboard-list",
                json.dumps(initial_structure, ensure_ascii=False),
                max_order + 1,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)


def update_ticket_template_meta(
    template_id: int,
    name: str,
    category: str,
    description: str,
    icon: str,
    expected_roles_raw: str,
    is_active: bool = True,
    required_asset_types: Optional[List[str]] = None,
) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    roles = [r.strip() for r in re.split(r"[,;\n]+", expected_roles_raw or "") if r.strip()]
    if not roles:
        roles = ["Ativo Principal"]

    structure = tpl["structure"]
    structure["expected_asset_roles"] = roles

    ts = now_iso()
    with db_session() as conn:
        if required_asset_types is not None:
            slugs = {row["slug"] for row in conn.execute("SELECT slug FROM entity_types")}
            if any(item not in slugs for item in required_asset_types):
                raise ValueError("Selecione apenas tipos de ativo cadastrados.")
            structure["required_asset_types"] = list(dict.fromkeys(required_asset_types))
        conn.execute(
            """
            UPDATE ticket_templates
            SET name = ?, category = ?, description = ?, icon = ?, structure_json = ?, is_active = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                name.strip(),
                category.strip() or "Telefonia & Internet",
                description.strip(),
                icon.strip() or "clipboard-list",
                json.dumps(structure, ensure_ascii=False),
                1 if is_active else 0,
                ts,
                template_id,
            ),
        )


def duplicate_ticket_template(template_id: int) -> Optional[int]:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return None
    ts = now_iso()
    new_name = f"{tpl['name']} (Cópia)"
    base_slug = slugify(new_name).replace("_", "-")

    with db_session() as conn:
        slug = base_slug
        counter = 1
        while conn.execute("SELECT 1 FROM ticket_templates WHERE slug = ?", (slug,)).fetchone():
            counter += 1
            slug = f"{base_slug}-{counter}"

        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM ticket_templates").fetchone()["m"]
        cur = conn.execute(
            """
            INSERT INTO ticket_templates
            (slug, name, category, description, icon, structure_json, is_active, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slug,
                new_name,
                tpl["category"],
                tpl["description"],
                tpl["icon"],
                json.dumps(tpl["structure"], ensure_ascii=False),
                tpl["is_active"],
                max_order + 1,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)


def delete_ticket_template(template_id: int) -> None:
    with db_session() as conn:
        conn.execute("DELETE FROM ticket_templates WHERE id = ?", (template_id,))


def reorder_ticket_templates(ordered_ids: List[int]) -> None:
    ts = now_iso()
    with db_session() as conn:
        for idx, tid in enumerate(ordered_ids, start=1):
            conn.execute(
                "UPDATE ticket_templates SET sort_order = ?, updated_at = ? WHERE id = ?",
                (idx, ts, int(tid)),
            )


def _persist_structure(template_id: int, structure: Dict[str, Any]) -> None:
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            "UPDATE ticket_templates SET structure_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(structure, ensure_ascii=False), ts, template_id),
        )


# =====================================================================
# 2. GESTÃO DE FASES DO LAYOUT (Criar, Editar, Excluir, Reordenar)
# =====================================================================
def save_phase(
    template_id: int,
    title: str,
    description: str,
    help_text: str,
    phase_id: Optional[str] = None,
) -> str:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return ""
    structure = tpl["structure"]
    phases: List[Dict[str, Any]] = structure["phases"]

    if phase_id:
        for ph in phases:
            if ph["id"] == phase_id:
                ph["title"] = title.strip()
                ph["description"] = description.strip()
                ph["help_text"] = help_text.strip()
                break
        target_id = phase_id
    else:
        target_id = _new_uid("phase")
        phases.append(
            {
                "id": target_id,
                "title": title.strip(),
                "description": description.strip(),
                "help_text": help_text.strip(),
                "tasks": [],
                "fields": [],
                "rules": [],
            }
        )

    _persist_structure(template_id, structure)
    return target_id


def delete_phase(template_id: int, phase_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    structure["phases"] = [p for p in structure["phases"] if p.get("id") != phase_id]
    _persist_structure(template_id, structure)


def reorder_phases(template_id: int, ordered_phase_ids: List[str]) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    by_id = {p["id"]: p for p in structure["phases"]}
    new_phases: List[Dict[str, Any]] = []
    for pid in ordered_phase_ids:
        if pid in by_id:
            new_phases.append(by_id.pop(pid))
    for remaining in by_id.values():
        new_phases.append(remaining)
    structure["phases"] = new_phases
    _persist_structure(template_id, structure)


# =====================================================================
# 3. GESTÃO DE TAREFAS DO CHECKLIST DENTRO DE UMA FASE
# =====================================================================
def save_task_in_phase(
    template_id: int,
    phase_id: str,
    label: str,
    required: bool,
    tip: str,
    task_id: Optional[str] = None,
) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            tasks: List[Dict[str, Any]] = ph.setdefault("tasks", [])
            if task_id:
                for t in tasks:
                    if t["id"] == task_id:
                        t["label"] = label.strip()
                        t["required"] = bool(required)
                        t["tip"] = tip.strip()
                        break
            else:
                tasks.append(
                    {
                        "id": _new_uid("task"),
                        "label": label.strip(),
                        "required": bool(required),
                        "tip": tip.strip(),
                    }
                )
            break
    _persist_structure(template_id, structure)


def delete_task_from_phase(template_id: int, phase_id: str, task_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            ph["tasks"] = [t for t in ph.get("tasks", []) if t.get("id") != task_id]
            break
    _persist_structure(template_id, structure)


def reorder_tasks_in_phase(template_id: int, phase_id: str, ordered_task_ids: List[str]) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            by_id = {t["id"]: t for t in ph.get("tasks", [])}
            new_tasks: List[Dict[str, Any]] = []
            for tid in ordered_task_ids:
                if tid in by_id:
                    new_tasks.append(by_id.pop(tid))
            for rem in by_id.values():
                new_tasks.append(rem)
            ph["tasks"] = new_tasks
            break
    _persist_structure(template_id, structure)


# =====================================================================
# 4. GESTÃO DE CAMPOS DA FASE (Campos Obrigatórios / Regra C)
# =====================================================================
def save_field_in_phase(
    template_id: int,
    phase_id: str,
    label: str,
    field_type: str,
    required: bool,
    options_raw: str = "",
    placeholder: str = "",
    existing_key: Optional[str] = None,
) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    options = [o.strip() for o in re.split(r"[,;\n]+", options_raw or "") if o.strip()]

    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            fields: List[Dict[str, Any]] = ph.setdefault("fields", [])
            if existing_key:
                for f in fields:
                    if f["key"] == existing_key:
                        f["label"] = label.strip()
                        f["field_type"] = field_type
                        f["required"] = bool(required)
                        f["options"] = options
                        f["placeholder"] = placeholder.strip()
                        break
            else:
                base_key = slugify(label)
                key = base_key
                used = {f["key"] for f in fields}
                counter = 1
                while key in used:
                    counter += 1
                    key = f"{base_key}_{counter}"

                fields.append(
                    {
                        "key": key,
                        "label": label.strip(),
                        "field_type": field_type,
                        "required": bool(required),
                        "options": options,
                        "placeholder": placeholder.strip(),
                    }
                )
            break
    _persist_structure(template_id, structure)


def delete_field_from_phase(template_id: int, phase_id: str, field_key: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            ph["fields"] = [f for f in ph.get("fields", []) if f.get("key") != field_key]
            break
    _persist_structure(template_id, structure)


def reorder_fields_in_phase(template_id: int, phase_id: str, ordered_keys: List[str]) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            by_key = {f["key"]: f for f in ph.get("fields", [])}
            new_fields: List[Dict[str, Any]] = []
            for k in ordered_keys:
                if k in by_key:
                    new_fields.append(by_key.pop(k))
            for rem in by_key.values():
                new_fields.append(rem)
            ph["fields"] = new_fields
            break
    _persist_structure(template_id, structure)


# =====================================================================
# 5. CONFIGURADOR VISUAL DE REGRAS AUTOMÁTICAS DA FASE (Regras A e B)
# =====================================================================
def save_rule_in_phase(
    template_id: int,
    phase_id: str,
    target_asset_role: str,
    set_status: str,
    set_holder_from_field: str,
    clear_holder: bool,
    set_hierarchy_from_field: str,
    movement_type: str,
    movement_note: str,
    copy_field_to_custom_key: str = "",
    copy_from_phase_field: str = "",
    rule_id: Optional[str] = None,
) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]

    rule_obj = {
        "id": rule_id if rule_id else _new_uid("rule"),
        "trigger": "on_phase_complete",
        "target_asset_role": target_asset_role.strip() or "ALL",
        "action_type": "update_asset",
        "set_status": set_status.strip(),
        "set_holder_from_field": "__CLEAR__" if clear_holder else set_holder_from_field.strip(),
        "set_hierarchy_from_field": set_hierarchy_from_field.strip(),
        "copy_field_to_custom_key": copy_field_to_custom_key.strip(),
        "copy_from_phase_field": copy_from_phase_field.strip(),
        "movement_type": movement_type.strip() or "RegraAutomatica",
        "movement_note": movement_note.strip() or "Atualizado automaticamente ao concluir fase do chamado",
    }

    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            rules: List[Dict[str, Any]] = ph.setdefault("rules", [])
            if rule_id:
                replaced = False
                for idx, r in enumerate(rules):
                    if r.get("id") == rule_id:
                        rules[idx] = rule_obj
                        replaced = True
                        break
                if not replaced:
                    rules.append(rule_obj)
            else:
                rules.append(rule_obj)
            break

    _persist_structure(template_id, structure)


def delete_rule_from_phase(template_id: int, phase_id: str, rule_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            ph["rules"] = [r for r in ph.get("rules", []) if r.get("id") != rule_id]
            break
    _persist_structure(template_id, structure)
