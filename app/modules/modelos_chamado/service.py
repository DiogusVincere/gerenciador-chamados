import json
import re
import unicodedata
import uuid
from typing import Any, Dict, List, Optional

from app.database import db_session, now_iso


FIELD_TYPES = {
    "text": "Texto curto",
    "textarea": "Texto longo",
    "number": "Número",
    "date": "Data",
    "select": "Lista de opções",
    "boolean": "Sim ou não",
    "hierarchy_select": "CR ou localização",
    "person": "Pessoa do cadastro (quem recebe o kit)",
}

MOVEMENT_TYPES = {
    "RegraAutomatica": "Atualização automática",
    "Entrega": "Entrega",
    "Devolucao": "Devolução",
    "Manutencao": "Manutenção",
    "Troca": "Troca",
    "Baixa": "Baixa",
}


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

    allowed_types = data.get("allowed_asset_types")
    if not isinstance(allowed_types, list):
        allowed_types = []

    return {
        "expected_asset_roles": roles,
        "required_asset_types": [item for item in required_types if isinstance(item, str) and item],
        "allowed_asset_types": [item for item in allowed_types if isinstance(item, str) and item],
        "require_item_recipients": data.get("require_item_recipients") is True,
        "asset_source": "holder" if data.get("asset_source") == "holder" else "stock",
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
    *,
    draft: bool = False,
) -> int:
    if not name.strip():
        raise ValueError("Informe um nome para o modelo.")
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

    if draft:
        initial_structure["phases"] = []

    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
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
                name.strip(),
                category.strip() or "Telefonia & Internet",
                description.strip(),
                icon.strip() or "clipboard-list",
                json.dumps(initial_structure, ensure_ascii=False),
                0 if draft else 1,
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
    if not name.strip():
        raise ValueError("Informe um nome para o modelo.")
    if is_active and not tpl["structure"]["phases"]:
        raise ValueError("Adicione uma etapa antes de disponibilizar o modelo.")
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
        result = conn.execute(
            """
            UPDATE ticket_templates
            SET name = ?, category = ?, description = ?, icon = ?, structure_json = ?, is_active = ?, updated_at = ?
            WHERE id = ? AND structure_json = ?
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
                tpl["structure_json"],
            ),
        )
        if not result.rowcount:
            raise ValueError("O modelo mudou em outra tela. Confira a versão atual e tente novamente.")


def duplicate_ticket_template(template_id: int, *, draft: bool = False) -> Optional[int]:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return None
    ts = now_iso()
    new_name = f"{tpl['name']} (Cópia)"
    base_slug = slugify(new_name).replace("_", "-")

    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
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
                0 if draft else tpl["is_active"],
                max_order + 1,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)


def set_template_active(template_id: int, active: bool) -> None:
    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT structure_json FROM ticket_templates WHERE id = ?", (template_id,)).fetchone()
        if not row:
            raise ValueError("Modelo não encontrado.")
        if active and not _normalize_structure(row["structure_json"])["phases"]:
            raise ValueError("Adicione uma etapa antes de disponibilizar o modelo.")
        conn.execute("UPDATE ticket_templates SET is_active = ?, updated_at = ? WHERE id = ?",
                     (int(active), now_iso(), template_id))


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


def _persist_structure(template_id: int, structure: Dict[str, Any], previous: str) -> None:
    with db_session() as conn:
        result = conn.execute("""
            UPDATE ticket_templates SET structure_json = ?, updated_at = ?
            WHERE id = ? AND structure_json = ? AND (is_active = 0 OR ?)
        """, (json.dumps(structure, ensure_ascii=False), now_iso(), template_id,
              previous, bool(structure["phases"])))
        if not result.rowcount:
            raise ValueError("O modelo mudou em outra tela. Confira a versão atual e tente novamente.")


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
    if not title.strip():
        raise ValueError("Informe o nome da etapa.")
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

    _persist_structure(template_id, structure, tpl["structure_json"])
    return target_id


def delete_phase(template_id: int, phase_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    structure["phases"] = [p for p in structure["phases"] if p.get("id") != phase_id]
    if tpl["is_active"] and not structure["phases"]:
        raise ValueError("Adicione outra etapa ou retire o modelo de Chamados antes de remover a última.")
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    if not label.strip():
        raise ValueError("Escreva o que a pessoa deve fazer.")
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
    _persist_structure(template_id, structure, tpl["structure_json"])


def delete_task_from_phase(template_id: int, phase_id: str, task_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            ph["tasks"] = [t for t in ph.get("tasks", []) if t.get("id") != task_id]
            break
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    if not label.strip() or field_type not in FIELD_TYPES:
        raise ValueError("Informe a pergunta e escolha um tipo de resposta.")
    structure = tpl["structure"]
    options = [o.strip() for o in re.split(r"[,;\n]+", options_raw or "") if o.strip()]

    if field_type == "select" and not options:
        raise ValueError("Informe pelo menos uma opção de resposta.")

    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            fields: List[Dict[str, Any]] = ph.setdefault("fields", [])
            if existing_key:
                if field_type != "hierarchy_select" and any(
                    rule.get("set_hierarchy_from_field") == existing_key for rule in ph["rules"]
                ):
                    raise ValueError("Essa pergunta define um CR. Ajuste a ação da etapa antes de mudar o tipo.")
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
    _persist_structure(template_id, structure, tpl["structure_json"])


def delete_field_from_phase(template_id: int, phase_id: str, field_key: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            if any(
                field_key == rule.get(reference)
                for rule in ph["rules"]
                for reference in ("set_holder_from_field", "set_hierarchy_from_field", "copy_from_phase_field")
            ):
                raise ValueError("Essa pergunta é usada ao concluir a etapa. Edite ou remova a ação primeiro.")
            ph["fields"] = [f for f in ph.get("fields", []) if f.get("key") != field_key]
            break
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    _persist_structure(template_id, structure, tpl["structure_json"])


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
    preset: str = "custom",
) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]

    phase = next((item for item in structure["phases"] if item["id"] == phase_id), None)
    if phase is None:
        raise ValueError("Etapa não encontrada.")

    existing = next((rule for rule in phase["rules"] if rule["id"] == rule_id), None)
    if rule_id and existing is None:
        raise ValueError("A ação foi removida. Atualize a tela.")

    def ensure_question(label: str, field_type: str) -> str:
        found = next((field for field in phase["fields"]
                      if field["label"] == label and field["field_type"] == field_type), None)
        if found:
            found["required"] = True
            return found["key"]
        key = _new_uid(slugify(label))
        phase["fields"].append({"key": key, "label": label, "field_type": field_type, "required": True})
        return key

    status = set_status.strip()
    holder = "__CLEAR__" if clear_holder else set_holder_from_field.strip()
    location = set_hierarchy_from_field.strip()
    source, destination = copy_from_phase_field.strip(), copy_field_to_custom_key.strip()
    movement = movement_type.strip() or "RegraAutomatica"
    if preset not in ("custom", "status", "delivery", "return", "copy"):
        raise ValueError("Escolha o que deve acontecer ao concluir.")
    if preset in ("status", "delivery", "return") and not status:
        raise ValueError("Escolha a nova situação do item.")
    if preset == "delivery":
        movement = "Entrega"
        holder = holder if holder and holder != "__CLEAR__" else ensure_question("Quem recebe?", "text")
        location = location or ensure_question("CR de destino", "hierarchy_select")
    elif preset == "return":
        movement = "Devolucao"
        holder = "__CLEAR__"
    elif preset in ("status", "copy"):
        movement = "RegraAutomatica"

    questions = {field["key"]: field for field in phase["fields"]}
    if holder and holder != "__CLEAR__" and holder not in questions:
        raise ValueError("Escolha uma pergunta da etapa para definir o responsável.")
    if location and (location not in questions or questions[location]["field_type"] != "hierarchy_select"):
        raise ValueError("Escolha uma pergunta de CR ou localização desta etapa.")
    if preset == "copy" or source or destination:
        if source not in questions or not destination:
            raise ValueError("Escolha a resposta a copiar e onde ela deve ser salva.")

    rule = {
        **(existing or {}),
        "id": rule_id or _new_uid("rule"),
        "trigger": "on_phase_complete",
        "target_asset_role": target_asset_role.strip() or "ALL",
        "action_type": "update_asset",
        "set_status": status,
        "set_holder_from_field": holder,
        "set_hierarchy_from_field": location,
        "copy_field_to_custom_key": destination,
        "copy_from_phase_field": source,
        "movement_type": movement,
        "movement_note": movement_note.strip() or "Atualizado automaticamente ao concluir a etapa.",
    }
    if existing is None:
        phase["rules"].append(rule)
    else:
        existing.update(rule)
    _persist_structure(template_id, structure, tpl["structure_json"])


def delete_rule_from_phase(template_id: int, phase_id: str, rule_id: str) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        return
    structure = tpl["structure"]
    for ph in structure["phases"]:
        if ph["id"] == phase_id:
            ph["rules"] = [r for r in ph.get("rules", []) if r.get("id") != rule_id]
            break
    _persist_structure(template_id, structure, tpl["structure_json"])


def reorder_rules_in_phase(template_id: int, phase_id: str, ordered_rule_ids: List[str]) -> None:
    tpl = get_ticket_template(template_id)
    if not tpl:
        raise ValueError("Modelo não encontrado.")
    phase = next((item for item in tpl["structure"]["phases"] if item["id"] == phase_id), None)
    if not phase:
        raise ValueError("Etapa não encontrada.")
    by_id = {rule["id"]: rule for rule in phase["rules"]}
    ordered = [by_id.pop(rule_id) for rule_id in ordered_rule_ids if rule_id in by_id]
    phase["rules"] = [*ordered, *by_id.values()]
    _persist_structure(template_id, tpl["structure"], tpl["structure_json"])
