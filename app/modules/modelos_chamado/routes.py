from pathlib import Path
from typing import List, Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.modules.configuracao import service as config_service
from app.modules.modelos_chamado import service

router = APIRouter(prefix="/modelos", tags=["Modelos de Chamado"])

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)


class ReorderPayload(BaseModel):
    ordered_ids: Optional[List[int]] = None
    ordered_keys: Optional[List[str]] = None


def _base_context(request: Request, **extra):
    settings = config_service.get_all_settings()
    current_tech = request.cookies.get("current_technician")
    if not current_tech or current_tech not in settings["team_members"]:
        current_tech = settings["team_members"][0] if settings["team_members"] else "Paulo"

    ctx = {
        "request": request,
        "settings": settings,
        "current_technician": current_tech,
        "active_nav": "modelos",
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
    }
    ctx.update(extra)
    return ctx


def _redirect(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    if msg:
        url = f"{url}{sep}msg={quote(msg)}"
    elif err:
        url = f"{url}{sep}err={quote(err)}"
    return RedirectResponse(url=url, status_code=303)


# =====================================================================
# 1. LISTAGEM DE MODELOS / LAYOUTS DE CHAMADO
# =====================================================================
def _editor_url(template_id: int, phase_id: Optional[str] = None, panel: str = "") -> str:
    values = {key: value for key, value in {"phase_id": phase_id, "painel": panel}.items() if value}
    return f"/modelos/{template_id}" + (f"?{urlencode(values)}" if values else "")


def _reorder_response(perform, ordered_keys, *context):
    try:
        if ordered_keys:
            perform(*context, ordered_keys)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    return JSONResponse({"ok": True})


@router.get("", response_class=HTMLResponse)
def listar_modelos(request: Request):
    items = service.list_ticket_templates()
    return templates.TemplateResponse(
        request,
        "modelos_chamado/index.html",
        _base_context(request, templates_list=items),
    )


@router.post("/novo")
def criar_modelo(
    name: str = Form(...),
    category: str = Form("Telefonia & Internet"),
    description: str = Form(""),
    icon: str = Form("smartphone"),
    expected_roles_raw: str = Form(""),
    draft: bool = Form(False),
):
    try:
        new_id = service.create_ticket_template(
            name=name, category=category, description=description, icon=icon,
            expected_roles_raw=expected_roles_raw, draft=draft,
        )
    except ValueError as exc:
        return _redirect("/modelos", err=str(exc))
    return _redirect(_editor_url(new_id), msg="Modelo criado.")


@router.post("/{template_id}/duplicar")
def duplicar_modelo(template_id: int, draft: bool = Form(False)):
    new_id = service.duplicate_ticket_template(template_id, draft=draft)
    if not new_id:
        return _redirect("/modelos", err="Modelo não encontrado.")
    return _redirect(_editor_url(new_id), msg="Cópia criada.")


@router.post("/{template_id}/disponibilidade")
def disponibilizar_modelo(template_id: int, ativo: bool = Form(...), phase_id: Optional[str] = Form(None)):
    target = _editor_url(template_id, phase_id)
    try:
        service.set_template_active(template_id, ativo)
    except ValueError as exc:
        return _redirect(target, err=str(exc))
    return _redirect(target, msg="Modelo disponível em Chamados." if ativo else "Modelo retirado da lista de Chamados.")


@router.post("/{template_id}/excluir")
def excluir_modelo(template_id: int):
    service.delete_ticket_template(template_id)
    return _redirect("/modelos", msg="Layout de chamado excluído.")


@router.post("/reordenar")
def reordenar_modelos(payload: ReorderPayload):
    if payload.ordered_ids:
        service.reorder_ticket_templates(payload.ordered_ids)
    return JSONResponse({"ok": True})


# =====================================================================
# 2. CONSTRUTOR VISUAL DO LAYOUT (Fases, Tarefas, Campos e Regras A/B/C)
# =====================================================================
@router.get("/{template_id}", response_class=HTMLResponse)
def editar_modelo_construtor(
    request: Request,
    template_id: int,
    phase_id: Optional[str] = None,
    painel: str = "",
):
    tpl = service.get_ticket_template(template_id)
    if not tpl:
        return _redirect("/modelos", err="Layout de chamado não encontrado.")

    phases = tpl["structure"]["phases"]
    selected_phase = None
    if phase_id:
        for ph in phases:
            if ph["id"] == phase_id:
                selected_phase = ph
                break
    if not selected_phase and phases:
        selected_phase = phases[0]

    # Coleta todos os status e campos personalizados existentes nos Tipos de Ativo para o configurador de Regras A/B
    entity_types = config_service.list_entity_types()
    all_statuses_map = {}
    all_custom_fields_map = {}
    for et in entity_types:
        for st in et.get("statuses", []):
            if st["key"] not in all_statuses_map:
                all_statuses_map[st["key"]] = st["label"]
        for cf in et.get("fields", []):
            if cf["key"] not in all_custom_fields_map:
                all_custom_fields_map[cf["key"]] = f"{cf['label']} ({et['name']})"

    required_types = tpl["structure"]["required_asset_types"]
    eligible = [item for item in entity_types if not required_types or item["slug"] in required_types]
    defaults = {next((status["key"] for status in item["statuses"] if status.get("is_default")), "")
                for item in eligible}
    stock_status = next(iter(defaults)) if len(defaults) == 1 else ""

    hierarchy_nodes = [node for nodes in config_service.list_hierarchy_trees().values() for node in nodes]

    return templates.TemplateResponse(
        request,
        "modelos_chamado/editor.html",
        _base_context(
            request,
            tpl=tpl,
            phases=phases,
            selected_phase=selected_phase,
            entity_types=entity_types,
            all_statuses=all_statuses_map,
            all_custom_fields=all_custom_fields_map,
            field_types=service.FIELD_TYPES,
            movement_types=service.MOVEMENT_TYPES,
            stock_status=stock_status,
            hierarchy_nodes=hierarchy_nodes,
            open_panel=painel,
        ),
    )


@router.post("/{template_id}/meta")
def salvar_metadados_modelo(
    template_id: int,
    name: str = Form(...),
    category: str = Form("Telefonia & Internet"),
    description: str = Form(""),
    icon: str = Form("smartphone"),
    expected_roles_raw: str = Form("Aparelho Celular, Chip SIM"),
    is_active: Optional[str] = Form(None),
    phase_id: Optional[str] = Form(None),
    required_asset_types: List[str] = Form([]),
):
    try:
        service.update_ticket_template_meta(
            template_id=template_id,
            name=name,
            category=category,
            description=description,
            icon=icon,
            expected_roles_raw=expected_roles_raw,
            is_active=bool(is_active),
            required_asset_types=required_asset_types,
        )
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "opcoes"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id), msg="Configurações salvas.")


# =====================================================================
# 3. ROTAS DE FASES DO LAYOUT
# =====================================================================
@router.post("/{template_id}/fases/salvar")
def salvar_fase(
    template_id: int,
    title: str = Form(...),
    description: str = Form(""),
    help_text: str = Form(""),
    phase_id: Optional[str] = Form(None),
):
    try:
        saved_id = service.save_phase(
            template_id=template_id,
            title=title,
            description=description,
            help_text=help_text,
            phase_id=phase_id or None,
        )
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "etapa"), err=str(exc))
    return _redirect(_editor_url(template_id, saved_id, "tarefas" if not phase_id else ""), msg="Etapa salva.")


@router.post("/{template_id}/fases/{phase_id}/excluir")
def excluir_fase(template_id: int, phase_id: str):
    try:
        service.delete_phase(template_id, phase_id)
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "etapa"), err=str(exc))
    return _redirect(_editor_url(template_id), msg="Etapa removida.")


@router.post("/{template_id}/fases/reordenar")
def reordenar_fases(template_id: int, payload: ReorderPayload):
    return _reorder_response(service.reorder_phases, payload.ordered_keys, template_id)


# =====================================================================
# 4. ROTAS DE TAREFAS DO CHECKLIST DENTRO DA FASE
# =====================================================================
@router.post("/{template_id}/fases/{phase_id}/tarefas/salvar")
def salvar_tarefa_fase(
    template_id: int,
    phase_id: str,
    label: str = Form(...),
    required: Optional[str] = Form(None),
    tip: str = Form(""),
    task_id: Optional[str] = Form(None),
):
    try:
        service.save_task_in_phase(
            template_id=template_id,
            phase_id=phase_id,
            label=label,
            required=bool(required),
            tip=tip,
            task_id=task_id or None,
        )
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "tarefas"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "tarefas"), msg="Tarefa salva.")


@router.post("/{template_id}/fases/{phase_id}/tarefas/{task_id}/excluir")
def excluir_tarefa_fase(template_id: int, phase_id: str, task_id: str):
    try:
        service.delete_task_from_phase(template_id, phase_id, task_id)
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "tarefas"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "tarefas"), msg="Tarefa removida.")


@router.post("/{template_id}/fases/{phase_id}/tarefas/reordenar")
def reordenar_tarefas_fase(template_id: int, phase_id: str, payload: ReorderPayload):
    return _reorder_response(service.reorder_tasks_in_phase, payload.ordered_keys, template_id, phase_id)


# =====================================================================
# 5. ROTAS DE CAMPOS DA FASE (Campos Obrigatórios / Regra C)
# =====================================================================
@router.post("/{template_id}/fases/{phase_id}/campos/salvar")
def salvar_campo_fase(
    template_id: int,
    phase_id: str,
    label: str = Form(...),
    field_type: str = Form("text"),
    required: Optional[str] = Form(None),
    options_raw: str = Form(""),
    placeholder: str = Form(""),
    existing_key: Optional[str] = Form(None),
):
    try:
        service.save_field_in_phase(
            template_id=template_id,
            phase_id=phase_id,
            label=label,
            field_type=field_type,
            required=bool(required),
            options_raw=options_raw,
            placeholder=placeholder,
            existing_key=existing_key or None,
        )
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "campos"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "campos"), msg="Pergunta salva.")


@router.post("/{template_id}/fases/{phase_id}/campos/{field_key}/excluir")
def excluir_campo_fase(template_id: int, phase_id: str, field_key: str):
    try:
        service.delete_field_from_phase(template_id, phase_id, field_key)
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "campos"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "campos"), msg="Pergunta removida.")


@router.post("/{template_id}/fases/{phase_id}/campos/reordenar")
def reordenar_campos_fase(template_id: int, phase_id: str, payload: ReorderPayload):
    return _reorder_response(service.reorder_fields_in_phase, payload.ordered_keys, template_id, phase_id)


# =====================================================================
# 6. ROTAS DE REGRAS AUTOMÁTICAS DA FASE (Regras A e B)
# =====================================================================
@router.post("/{template_id}/fases/{phase_id}/regras/salvar")
def salvar_regra_fase(
    template_id: int,
    phase_id: str,
    target_asset_role: str = Form("ALL"),
    set_status: str = Form(""),
    set_holder_from_field: str = Form(""),
    clear_holder: Optional[str] = Form(None),
    set_hierarchy_from_field: str = Form(""),
    movement_type: str = Form("Entrega"),
    movement_note: str = Form("Atualizado automaticamente ao concluir fase do chamado"),
    copy_field_to_custom_key: str = Form(""),
    copy_from_phase_field: str = Form(""),
    rule_id: Optional[str] = Form(None),
    preset: str = Form("custom"),
):
    try:
        service.save_rule_in_phase(
            template_id=template_id,
            phase_id=phase_id,
            target_asset_role=target_asset_role,
            set_status=set_status,
            set_holder_from_field=set_holder_from_field,
            clear_holder=bool(clear_holder),
            set_hierarchy_from_field=set_hierarchy_from_field,
            movement_type=movement_type,
            movement_note=movement_note,
            copy_field_to_custom_key=copy_field_to_custom_key,
            copy_from_phase_field=copy_from_phase_field,
            rule_id=rule_id or None,
            preset=preset,
        )
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "acoes"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "acoes"), msg="Ação salva.")


@router.post("/{template_id}/fases/{phase_id}/regras/{rule_id}/excluir")
def excluir_regra_fase(template_id: int, phase_id: str, rule_id: str):
    try:
        service.delete_rule_from_phase(template_id, phase_id, rule_id)
    except ValueError as exc:
        return _redirect(_editor_url(template_id, phase_id, "acoes"), err=str(exc))
    return _redirect(_editor_url(template_id, phase_id, "acoes"), msg="Ação removida.")


@router.post("/{template_id}/fases/{phase_id}/regras/reordenar")
def reordenar_regras_fase(template_id: int, phase_id: str, payload: ReorderPayload):
    return _reorder_response(service.reorder_rules_in_phase, payload.ordered_keys, template_id, phase_id)
