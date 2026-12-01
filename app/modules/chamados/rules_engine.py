import json
import sqlite3
from typing import Any, Dict, List, Optional

from app.database import now_iso
from app.modules.ativos.service import get_registered_user, validate_single_phone_holder


def validate_phase_completion(phase_state: Dict[str, Any]) -> List[str]:
    """
    Regra C (Trava de Fase):
    Verifica se existem tarefas obrigatórias não marcadas ou campos obrigatórios vazios na fase.
    Retorna uma lista de mensagens de pendência (lista vazia = tudo certo para concluir a fase).
    """
    errors: List[str] = []

    for task in phase_state.get("tasks", []):
        if task.get("required") and not task.get("done"):
            errors.append(f"Tarefa obrigatória pendente: '{task.get('label', 'Tarefa')}'")

    field_values = phase_state.get("field_values", {})
    for field in phase_state.get("fields", []):
        if field.get("required"):
            key = field.get("key", "")
            val = field_values.get(key)
            if field.get("field_type") == "boolean":
                continue
            if val is None or str(val).strip() == "":
                errors.append(f"Campo obrigatório não preenchido: '{field.get('label', key)}'")

    return errors


def execute_phase_rules(
    conn: sqlite3.Connection,
    ticket_id: int,
    external_ref: str,
    phase_state: Dict[str, Any],
    technician: str,
    item_recipients: Optional[Dict[str, str]] = None,
) -> List[str]:
    """
    Regras A e B (Automação entre Fase do Chamado e Ativos Vinculados):
    Executa todas as regras configuradas na fase ('on_phase_complete') sobre os ativos vinculados ao chamado.
    Atualiza status, usuário atual, hierarquia/localização e campos personalizados do ativo,
    além de gravar automaticamente no histórico de movimentações (asset_movements).
    """
    rules = phase_state.get("rules", [])
    if not rules:
        return []

    linked_rows = conn.execute(
        """
        SELECT ta.asset_id, ta.asset_role,
               a.tag_code, a.display_name, a.status_key, a.current_holder,
               a.hierarchy_id, a.custom_data, a.type_id
        FROM ticket_assets ta
        JOIN assets a ON a.id = ta.asset_id
        WHERE ta.ticket_id = ?
        ORDER BY ta.id ASC
        """,
        (ticket_id,),
    ).fetchall()

    if not linked_rows:
        return ["Nenhuma regra disparada pois não há ativos vinculados a este chamado."]

    field_values: Dict[str, Any] = phase_state.get("field_values", {})
    ts = now_iso()
    execution_logs: List[str] = []

    for rule in rules:
        if rule.get("trigger", "on_phase_complete") != "on_phase_complete":
            continue

        target_role = (rule.get("target_asset_role") or "ALL").strip()
        set_status = (rule.get("set_status") or "").strip()
        holder_field = (rule.get("set_holder_from_field") or "").strip()
        hierarchy_field = (rule.get("set_hierarchy_from_field") or "").strip()
        copy_from_field = (rule.get("copy_from_phase_field") or "").strip()
        copy_to_custom_key = (rule.get("copy_field_to_custom_key") or "").strip()
        movement_type = (rule.get("movement_type") or "RegraAutomatica").strip()
        movement_note = (rule.get("movement_note") or f"Atualizado via Chamado #{external_ref}").strip()

        is_delivery = movement_type.casefold() == "entrega"
        # Transferência: o item muda de dono (de quem está com ele para o destinatário)
        is_transfer = movement_type.casefold() in ("transferência", "transferencia")
        uses_recipient = is_delivery or is_transfer
        if is_delivery and not any(
            target_role == "ALL" or (asset["asset_role"] or "Principal").strip().casefold() == target_role.casefold()
            for asset in linked_rows
        ):
            raise ValueError(f"Vincule um ativo para a etapa de entrega: {target_role}.")

        for asset_row in linked_rows:
            asset_role = (asset_row["asset_role"] or "Principal").strip()
            if target_role != "ALL" and target_role.lower() != asset_role.lower():
                continue

            asset_id = int(asset_row["asset_id"])
            current_row = conn.execute(
                "SELECT status_key, current_holder, hierarchy_id, custom_data FROM assets WHERE id = ?",
                (asset_id,),
            ).fetchone()
            if not current_row:
                continue

            old_status = str(current_row["status_key"] or "")
            old_holder = str(current_row["current_holder"] or "")
            old_hierarchy = current_row["hierarchy_id"]

            new_status = set_status if set_status else old_status
            if set_status:
                type_row = conn.execute(
                    "SELECT statuses_schema FROM entity_types WHERE id = ?",
                    (asset_row["type_id"],),
                ).fetchone()
                statuses = json.loads(type_row["statuses_schema"] or "[]") if type_row else []
                valid_statuses = {str(status.get("key", "")) for status in statuses}
                if set_status not in valid_statuses:
                    if is_delivery:
                        raise ValueError(f"O modelo tem um status de entrega inválido para {asset_row['tag_code']}.")
                    execution_logs.append(
                        f"Status '{set_status}' ignorado para ativo {asset_row['tag_code']} ({asset_row['display_name']}) porque não pertence ao tipo dele."
                    )
                    new_status = old_status

            if holder_field == "__CLEAR__":
                new_holder = ""
            elif holder_field and holder_field in field_values:
                val = str(field_values.get(holder_field) or "").strip()
                new_holder = val if val else old_holder
            else:
                new_holder = old_holder

            registration = (item_recipients or {}).get(str(asset_id)) if uses_recipient else None
            recipient = get_registered_user(conn, registration) if registration else None
            if registration and not recipient:
                raise ValueError(f"Selecione novamente o destinatário de {asset_row['tag_code']}.")
            if recipient:
                new_holder = recipient["holder"]
            if uses_recipient and not new_holder:
                raise ValueError(f"Selecione quem recebe o item {asset_row['tag_code']}.")
            validate_single_phone_holder(conn, asset_id, new_holder)

            if old_holder and new_holder and old_holder != new_holder and not is_transfer:
                raise ValueError(
                    f"O ativo {asset_row['tag_code']} já está com {old_holder}. "
                    "Registre a devolução antes de entregá-lo a outro usuário."
                )

            if hierarchy_field and hierarchy_field in field_values:
                raw_h = str(field_values.get(hierarchy_field) or "").strip()
                new_hierarchy = int(raw_h) if raw_h.isdigit() else old_hierarchy
            else:
                new_hierarchy = old_hierarchy

            if recipient and recipient.get("hierarchy_id"):
                new_hierarchy = recipient["hierarchy_id"]

            if new_hierarchy and new_hierarchy != old_hierarchy and not conn.execute(
                "SELECT 1 FROM hierarchy_nodes WHERE id = ?", (new_hierarchy,),
            ).fetchone():
                raise ValueError("Selecione um CR ou localização existente.")

            try:
                custom_data = json.loads(current_row["custom_data"] or "{}")
                if not isinstance(custom_data, dict):
                    custom_data = {}
            except Exception:
                custom_data = {}

            custom_changed = False
            if copy_from_field and copy_to_custom_key and copy_from_field in field_values:
                copied_val = field_values.get(copy_from_field)
                if copied_val is not None and str(copied_val).strip() != "":
                    custom_data[copy_to_custom_key] = str(copied_val).strip()
                    custom_changed = True

            conn.execute(
                """
                UPDATE assets
                SET status_key = ?, current_holder = ?, hierarchy_id = ?, custom_data = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_holder,
                    new_hierarchy,
                    json.dumps(custom_data, ensure_ascii=False),
                    ts,
                    asset_id,
                ),
            )

            full_note = f"[Chamado {external_ref}] {movement_note}"
            conn.execute(
                """
                INSERT INTO asset_movements
                (asset_id, movement_type, from_status, to_status, from_holder, to_holder,
                 from_hierarchy_id, to_hierarchy_id, ticket_id, technician, notes, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_id,
                    movement_type,
                    old_status,
                    new_status,
                    old_holder,
                    new_holder,
                    old_hierarchy,
                    new_hierarchy,
                    ticket_id,
                    technician,
                    full_note,
                    json.dumps(
                        {
                            "phase_id": phase_state.get("id"),
                            "phase_title": phase_state.get("title"),
                            "rule_id": rule.get("id"),
                            "custom_field_updated": copy_to_custom_key if custom_changed else "",
                        },
                        ensure_ascii=False,
                    ),
                    ts,
                ),
            )

            changes_desc = []
            if new_status != old_status:
                changes_desc.append(f"Status: {old_status} → {new_status}")
            if new_holder != old_holder:
                changes_desc.append(f"Usuário: {old_holder or 'Estoque'} → {new_holder or 'Estoque'}")
            if new_hierarchy != old_hierarchy:
                changes_desc.append("Localização atualizada")
            if custom_changed:
                changes_desc.append(f"Campo '{copy_to_custom_key}' atualizado")

            resumo_mudanca = ", ".join(changes_desc) if changes_desc else f"Movimentação '{movement_type}' registrada"
            execution_logs.append(
                f"Ativo [{asset_row['tag_code']} - {asset_row['display_name']}] ({asset_role}): {resumo_mudanca}."
            )

    return execution_logs
