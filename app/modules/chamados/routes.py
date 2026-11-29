import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config_loader import ensure_data_directories
from app.modules.ativos import service as ativos_service
from app.modules.chamados import service
from app.modules.configuracao import service as config_service
from app.modules.modelos_chamado import service as modelos_service

router = APIRouter(prefix="/chamados", tags=["Chamados"])

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _base_context(request: Request, **extra):
    settings = config_service.get_all_settings()
    current_tech = request.cookies.get("current_technician")
    if not current_tech or current_tech not in settings["team_members"]:
        current_tech = settings["team_members"][0] if settings["team_members"] else "Paulo"

    ctx = {
        "request": request,
        "settings": settings,
        "current_technician": current_tech,
        "active_nav": "chamados",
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


def _get_tech(request: Request) -> str:
    settings = config_service.get_all_settings()
    tech = request.cookies.get("current_technician")
    if not tech or tech not in settings["team_members"]:
        tech = settings["team_members"][0] if settings["team_members"] else "Paulo"
    return tech


# =====================================================================
# 1. LISTAGEM DE CHAMADOS (Em andamento, Pausados, Concluídos)
# =====================================================================
@router.get("", response_class=HTMLResponse)
def chamados_index(
    request: Request,
    status: str = "",
    q: str = "",
    template_id: int | Literal[""] | None = None,
    page: int = 1,
):
    template_id = None if template_id == '' else template_id
    settings = config_service.get_all_settings()
    result = service.list_tickets(
        status_filter=status,
        search=q,
        template_id=template_id,
        page=page,
        per_page=int(settings.get("items_per_page", 25)),
    )
    templates_list = modelos_service.list_ticket_templates()

    return templates.TemplateResponse(
        request,
        "chamados/index.html",
        _base_context(
            request,
            result=result,
            templates_list=templates_list,
            selected_status=status,
            selected_template=template_id,
            q=q,
        ),
    )


# =====================================================================
# 2. INICIAR NOVO ATENDIMENTO (Escolher Layout + Vincular Ativos)
# =====================================================================
@router.get("/novo", response_class=HTMLResponse)
def novo_chamado_form(
    request: Request,
    template_id: Optional[int] = None,
    asset_q: str = "",
):
    templates_list = [t for t in modelos_service.list_ticket_templates() if t.get("is_active")]
    selected_template = None
    if template_id:
        selected_template = next((tpl for tpl in templates_list if tpl["id"] == template_id), None)
    if not selected_template and templates_list:
        selected_template = templates_list[0]

    hierarchy_trees = config_service.list_hierarchy_trees()
    hierarchy_nodes = [node for nodes in hierarchy_trees.values() for node in nodes]

    # Lista os ativos recentes/disponíveis para seleção rápida ao abrir o chamado
    type_slugs = selected_template["structure"]["required_asset_types"] if selected_template else []
    assets_page = ativos_service.list_assets(
        per_page=200, search=asset_q, stock_only=True, type_slugs=type_slugs,
    )

    return templates.TemplateResponse(
        request,
        "chamados/new.html",
        _base_context(
            request,
            templates_list=templates_list,
            selected_template=selected_template,
            hierarchy_nodes=hierarchy_nodes,
            available_assets=assets_page["items"],
            asset_q=asset_q,
            users=ativos_service.list_users(),
        ),
    )


@router.post("/novo")
async def criar_novo_chamado(request: Request):
    form = await request.form()
    tech = _get_tech(request)

    try:
        template_id = int(str(form.get("template_id") or "0"))
        external_ref = str(form.get("external_ref") or "").strip()
        if not external_ref:
            return _redirect("/chamados/novo", err="Informe o número/referência do chamado do outro sistema.")

        title = str(form.get("title") or "").strip()
        requester_name = str(form.get("requester_name") or "").strip()
        hierarchy_raw = str(form.get("hierarchy_id") or "").strip()
        hierarchy_id = int(hierarchy_raw) if hierarchy_raw.isdigit() else None
        registration = str(form.get("recipient_registration") or "").strip()
        if registration:
            recipient = next((user for user in ativos_service.list_users()
                              if user["registration"] == registration), None)
            if recipient is None:
                raise ValueError("Selecione um usuário cadastrado.")
            requester_name = recipient["holder"]
            if hierarchy_id is None:
                hierarchy_id = recipient["hierarchy_id"]
        notes = str(form.get("notes") or "").strip()

        # Coleta múltiplos ativos vinculados na abertura (asset_ids[] e asset_roles[])
        asset_ids = form.getlist("initial_asset_id")
        asset_roles = form.getlist("initial_asset_role")
        initial_assets: List[Dict[str, Any]] = []
        for idx, raw_aid in enumerate(asset_ids):
            aid_str = str(raw_aid).strip()
            if aid_str.isdigit():
                role_str = str(asset_roles[idx]).strip() if idx < len(asset_roles) else "Principal"
                initial_assets.append({"asset_id": int(aid_str), "asset_role": role_str or "Principal"})

        ticket_id = service.create_ticket(
            template_id=template_id,
            external_ref=external_ref,
            title=title,
            requester_name=requester_name,
            hierarchy_id=hierarchy_id,
            notes=notes,
            technician=tech,
            initial_assets=initial_assets,
        )
        return _redirect(
            f"/chamados/{ticket_id}",
            msg=f"Atendimento #{external_ref} iniciado! Siga o passo a passo da Fase 1 abaixo.",
        )
    except Exception as exc:
        return _redirect("/chamados/novo", err=str(exc))


# =====================================================================
# 3. TELA DO GUIA PASSO A PASSO DO CHAMADO (Execução de Fases e Regras)
# =====================================================================
@router.get("/{ticket_id}", response_class=HTMLResponse)
def executar_chamado_detail(
    request: Request,
    ticket_id: int,
    phase: Optional[int] = None,
    asset_q: str = "",
):
    ticket = service.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Chamado não encontrado")

    phases = ticket["state"].get("phases", [])
    active_phase_idx = int(ticket.get("current_phase_index") or 0)
    if phase is not None and 0 <= phase < len(phases):
        view_phase_idx = phase
    else:
        view_phase_idx = min(active_phase_idx, max(0, len(phases) - 1))

    current_phase = phases[view_phase_idx] if (0 <= view_phase_idx < len(phases)) else None

    hierarchy_trees = config_service.list_hierarchy_trees()
    hierarchy_nodes = [node for nodes in hierarchy_trees.values() for node in nodes]
    hierarchy_by_id = {n["id"]: n["full_path"] for n in hierarchy_nodes}

    # Busca de ativos para o modal/seletor de vínculo múltiplo
    assets_search = ativos_service.list_assets(
        per_page=100, search=asset_q, stock_only=True, type_slugs=ticket["state"].get("required_asset_types", []),
    )
    users = ativos_service.list_users()
    holder_fields = set()
    if current_phase:
        recipient = next((user for user in users if ticket["requester_name"] in [user["holder"], *user["previous_holders"]]), None)
        for rule in current_phase.get("rules", []):
            holder_key = rule.get("set_holder_from_field")
            if holder_key and holder_key != "__CLEAR__":
                holder_fields.add(holder_key)
        if recipient and current_phase.get("status") != "concluida":
            values = current_phase.setdefault("field_values", {})
            for key in holder_fields:
                if not values.get(key) or values[key] in recipient["previous_holders"]:
                    values[key] = recipient["holder"]
            for rule in current_phase.get("rules", []):
                hierarchy_key = rule.get("set_hierarchy_from_field")
                if hierarchy_key and ticket["hierarchy_id"]:
                    values.setdefault(hierarchy_key, ticket["hierarchy_id"])

    return templates.TemplateResponse(
        request,
        "chamados/detail.html",
        _base_context(
            request,
            ticket=ticket,
            phases=phases,
            view_phase_idx=view_phase_idx,
            current_phase=current_phase,
            hierarchy_nodes=hierarchy_nodes,
            hierarchy_by_id=hierarchy_by_id,
            available_assets=assets_search["items"],
            users=users,
            holder_fields=holder_fields,
            asset_q=asset_q,
        ),
    )


# =====================================================================
# 4. VÍNCULO MÚLTIPLO DE ATIVOS DURANTE O ATENDIMENTO
# =====================================================================
@router.post("/{ticket_id}/ativos/vincular")
def vincular_ativo_chamado(
    request: Request,
    ticket_id: int,
    asset_id: int = Form(...),
    asset_role: str = Form("Principal"),
    phase_idx: int = Form(0),
):
    tech = _get_tech(request)
    try:
        service.link_asset_to_ticket(
            ticket_id=ticket_id,
            asset_id=asset_id,
            asset_role=asset_role,
            technician=tech,
        )
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg=f"Ativo vinculado como '{asset_role}'!")
    except Exception as exc:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=str(exc))


@router.post("/{ticket_id}/ativos/{asset_id}/desvincular")
def desvincular_ativo_chamado(
    request: Request,
    ticket_id: int,
    asset_id: int,
    phase_idx: int = Form(0),
):
    tech = _get_tech(request)
    try:
        service.unlink_asset_from_ticket(ticket_id=ticket_id, asset_id=asset_id, technician=tech)
    except ValueError as exc:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=str(exc))
    return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg="Ativo desvinculado do chamado.")


# =====================================================================
# 5. SALVAR PROGRESSO DA FASE OU CONCLUIR FASE (DISPARANDO REGRAS A/B/C)
# =====================================================================
@router.post("/{ticket_id}/fases/{phase_idx}/toggle-task")
def toggle_tarefa_htmx(
    request: Request,
    ticket_id: int,
    phase_idx: int,
    task_id: str = Form(...),
    done: Optional[str] = Form(None),
):
    tech = _get_tech(request)
    is_done = str(done or "").lower() in ("1", "true", "on", "yes")
    try:
        progress = service.toggle_task_in_ticket(
            ticket_id=ticket_id,
            phase_index=phase_idx,
            task_id=task_id,
            done=is_done,
            technician=tech,
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    return JSONResponse({"ok": True, "progress": progress})


@router.post("/{ticket_id}/fases/{phase_idx}/processar")
async def processar_fase_chamado(
    request: Request,
    ticket_id: int,
    phase_idx: int,
):
    form = await request.form()
    tech = _get_tech(request)

    action = str(form.get("action_mode") or "save")
    checked_tasks = [str(t) for t in form.getlist("checked_tasks")]
    phase_notes = str(form.get("phase_notes") or "")

    # Coleta valores dos campos dinâmicos da fase (prefixo field__)
    field_values: Dict[str, Any] = {}
    for k, v in form.multi_items():
        if k.startswith("field__"):
            fkey = k[len("field__") :]
            field_values[fkey] = str(v).strip()

    if action == "save_only":
        try:
            service.save_phase_progress(
                ticket_id=ticket_id,
                phase_index=phase_idx,
                checked_task_ids=checked_tasks,
                field_values=field_values,
                phase_notes=phase_notes,
                technician=tech,
            )
        except ValueError as exc:
            return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=str(exc))
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg="Progresso e anotações da fase salvos!")

    # Caso contrário: Concluir Fase e Avançar (Valida Regra C e dispara Regras A e B)
    outcome = service.complete_phase_and_advance(
        ticket_id=ticket_id,
        phase_index=phase_idx,
        checked_task_ids=checked_tasks,
        field_values=field_values,
        phase_notes=phase_notes,
        technician=tech,
    )

    if not outcome["ok"]:
        err_msg = "Trava de Fase (Regra C): " + " | ".join(outcome["errors"])
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=err_msg)

    next_idx = outcome["next_phase_index"]
    rules_summary = f" ({len(outcome['rule_logs'])} atualização(ões) automática(s) nos ativos!)" if outcome["rule_logs"] else ""
    if outcome["ticket_completed"]:
        return _redirect(
            f"/chamados/{ticket_id}?phase={next_idx}",
            msg=f"Parabéns! Todas as fases foram concluídas e o chamado foi encerrado.{rules_summary}",
        )
    return _redirect(
        f"/chamados/{ticket_id}?phase={next_idx}",
        msg=f"Fase concluída com sucesso! Avançando para a próxima fase.{rules_summary}",
    )


# =====================================================================
# 6. ALTERAR STATUS / ANOTAÇÕES GERAIS E ANEXOS DO CHAMADO
# =====================================================================
@router.post("/{ticket_id}/status")
def atualizar_status_geral_chamado(
    request: Request,
    ticket_id: int,
    status: str = Form(...),
    notes: str = Form(""),
    phase_idx: int = Form(0),
):
    tech = _get_tech(request)
    try:
        service.update_ticket_status_and_notes(ticket_id=ticket_id, status=status, notes=notes, technician=tech)
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg="Status e observações gerais do chamado atualizados.")
    except ValueError as exc:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=str(exc))


@router.post("/{ticket_id}/excluir")
def excluir_chamado(ticket_id: int):
    try:
        stored_files = service.delete_ticket(ticket_id)
    except ValueError as exc:
        return _redirect("/chamados", err=str(exc))
    anexos_dir = ensure_data_directories()["anexos_dir"]
    for fname in stored_files:
        fpath = anexos_dir / fname
        if fpath.exists():
            fpath.unlink()
    return _redirect("/chamados", msg="Chamado excluído com sucesso.")


@router.post("/{ticket_id}/anexos")
async def enviar_anexo_chamado(
    request: Request,
    ticket_id: int,
    file: UploadFile = File(...),
    description: str = Form(""),
    phase_idx: int = Form(0),
):
    if not file.filename:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err="Selecione um arquivo para anexar.")

    allowed_types = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
    if file.content_type not in allowed_types:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err="Envie apenas fotos (JPG, PNG, WEBP) ou PDF.")

    content = await file.read(15 * 1024 * 1024 + 1)
    if len(content) > 15 * 1024 * 1024:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err="O arquivo excede o limite de 15 MB.")

    anexos_dir = ensure_data_directories()["anexos_dir"]
    safe_name = Path(file.filename).name
    stored_name = f"ticket_{ticket_id}_{uuid.uuid4().hex}_{safe_name}"
    stored_path = anexos_dir / stored_name
    stored_path.write_bytes(content)

    tech = _get_tech(request)
    try:
        service.add_ticket_attachment(
            ticket_id=ticket_id,
            original_filename=safe_name,
            stored_filename=stored_name,
            mime_type=file.content_type or "application/octet-stream",
            file_size=len(content),
            description=description,
            uploaded_by=tech,
        )
    except Exception:
        stored_path.unlink(missing_ok=True)
        raise
    return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg="Arquivo/foto anexado ao chamado!")


@router.get("/{ticket_id}/anexos/{attachment_id}/ver")
def ver_anexo_chamado(ticket_id: int, attachment_id: int):
    att = service.get_ticket_attachment(attachment_id)
    if not att or int(att["owner_id"]) != ticket_id:
        raise HTTPException(status_code=404, detail="Anexo não encontrado")
    path = ensure_data_directories()["anexos_dir"] / str(att["stored_filename"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Arquivo físico não encontrado")
    return FileResponse(path, filename=att["original_filename"], media_type=att["mime_type"])


@router.post("/{ticket_id}/anexos/{attachment_id}/excluir")
def excluir_anexo_chamado(ticket_id: int, attachment_id: int, phase_idx: int = Form(0)):
    att = service.delete_ticket_attachment(ticket_id, attachment_id)
    if att:
        path = ensure_data_directories()["anexos_dir"] / str(att["stored_filename"])
        if path.exists():
            path.unlink()
    return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg="Anexo removido do chamado.")
