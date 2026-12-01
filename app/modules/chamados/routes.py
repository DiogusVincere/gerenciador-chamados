import json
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


from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)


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
    meus: bool = False,
):
    template_id = None if template_id == '' else template_id
    tech = _base_context(request)["current_technician"]
    settings = config_service.get_all_settings()
    result = service.list_tickets(
        status_filter=status,
        search=q,
        template_id=template_id,
        page=page,
        per_page=int(settings.get("items_per_page", 25)),
        technician=tech if meus else "",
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
            meus=meus,
        ),
    )


# =====================================================================
# 2. INICIAR NOVO ATENDIMENTO (Escolher Layout + Vincular Ativos)
# =====================================================================
@router.get("/cadastro-linha", response_class=HTMLResponse)
def cadastro_linha(request: Request):
    return templates.TemplateResponse(request, "chamados/quick_line.html", _base_context(request, compact=True))


@router.post("/cadastro-linha", response_class=HTMLResponse)
def cadastrar_linha(request: Request, number: str = Form(...)):
    try:
        registered = service.register_phone_line(number)
    except ValueError as exc:
        return templates.TemplateResponse(
            request, "chamados/quick_line.html",
            _base_context(request, compact=True, number=number, err=str(exc)), status_code=422,
        )
    return templates.TemplateResponse(
        request, "chamados/quick_done.html",
        {"result": {"kind": "line", "number": registered}},
    )


def _targeted_roles(structure):
    targets = [
        rule.get("target_asset_role") for phase in structure.get("phases", []) for rule in phase.get("rules", [])
        if rule.get("target_asset_role") not in (None, "", "ALL")
    ]
    return list(dict.fromkeys([*structure.get("expected_asset_roles", []), *targets])) if targets else []


def _render_new_ticket(request, template_id, asset_q="", *, submitted=None, draft_assets=None, error=""):
    templates_list = [t for t in modelos_service.list_ticket_templates() if t["is_active"]]
    selected = next((item for item in templates_list if item["id"] == template_id), None)
    selected = selected or (templates_list[0] if templates_list else None)
    structure = selected["structure"] if selected else {}
    hierarchy_nodes = [node for nodes in config_service.list_hierarchy_trees().values() for node in nodes]
    available, unavailable = ativos_service.stock_for_ticket(asset_q, service.accepted_asset_types(structure))
    return templates.TemplateResponse(
        request, "chamados/new.html",
        _base_context(
            request, templates_list=templates_list, selected_template=selected, hierarchy_nodes=hierarchy_nodes,
            available_assets=available, unavailable_assets=unavailable, asset_q=asset_q, users=ativos_service.list_users(),
            phone_lines=service.list_phone_lines(), asset_roles=_targeted_roles(structure),
            submitted=submitted or {}, draft_assets=draft_assets or [], err=error or request.query_params.get("err", ""),
        ),
        status_code=422 if error else 200,
    )


@router.get("/novo", response_class=HTMLResponse)
def novo_chamado_form(request: Request, template_id: Optional[int] = None, asset_q: str = ""):
    return _render_new_ticket(request, template_id, asset_q)


@router.post("/novo")
async def criar_novo_chamado(request: Request):
    form = await request.form()
    ids, roles = form.getlist("initial_asset_id"), form.getlist("initial_asset_role")
    recipients = form.getlist("initial_asset_recipient")
    initial_assets = []
    for index, value in enumerate(ids):
        if str(value).isdigit():
            role = str(roles[index]).strip() if index < len(roles) else ""
            recipient = str(recipients[index]).strip() if index < len(recipients) else ""
            initial_assets.append({"asset_id": int(value), "asset_role": role or "Principal",
                                   "recipient_registration": recipient})

    template_id = None
    try:
        template_id = int(str(form.get("template_id") or "0"))
        external_ref = str(form.get("external_ref") or "").strip()
        if not external_ref:
            raise ValueError("Informe o número do chamado.")

        hierarchy_raw = str(form.get("hierarchy_id") or "").strip()
        hierarchy_id = int(hierarchy_raw) if hierarchy_raw.isdigit() else None
        if hierarchy_id is not None and not any(
            node["id"] == hierarchy_id for nodes in config_service.list_hierarchy_trees().values() for node in nodes
        ):
            raise ValueError("Escolha um CR cadastrado.")

        registration = str(form.get("recipient_registration") or "").strip()
        requester_name = str(form.get("requester_name") or "").strip()
        requester_only = "requester_name" in form
        if registration and not requester_only:
            recipient = next((user for user in ativos_service.list_users() if user["registration"] == registration), None)
            if recipient is None:
                raise ValueError("Selecione um usuário cadastrado.")
            requester_name = recipient["holder"]
            hierarchy_id = hierarchy_id if hierarchy_id is not None else recipient["hierarchy_id"]

        ticket_id = service.create_ticket(
            template_id=template_id, external_ref=external_ref, title=str(form.get("title") or "").strip(),
            requester_name=requester_name, hierarchy_id=hierarchy_id, notes=str(form.get("notes") or "").strip(),
            technician=_get_tech(request), initial_assets=initial_assets,
            line_number=str(form.get("line_number") or "").strip(),
            requester_only=requester_only,
        )
    except ValueError as exc:
        draft = []
        for item in initial_assets:
            asset = ativos_service.get_asset(item["asset_id"])
            if asset:
                draft.append({"id": str(asset["id"]), "role": item["asset_role"], "type": asset["type_slug"], "recipient": item["recipient_registration"],
                              "label": f"{asset['type_name']} · {asset['tag_code']} · {asset['display_name']}"})
        return _render_new_ticket(request, template_id, submitted=form, draft_assets=draft, error=str(exc))
    return _redirect(f"/chamados/{ticket_id}")


# =====================================================================
# 3. TELA DO GUIA PASSO A PASSO DO CHAMADO (Execução de Fases e Regras)
# =====================================================================
@router.get("/{ticket_id}", response_class=HTMLResponse)
def executar_chamado_detail(
    request: Request,
    ticket_id: int,
    phase: Optional[int] = None,
    asset_q: str = "",
    itens: bool = False,
    item: Optional[int] = None,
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
    available, unavailable = ativos_service.stock_for_ticket(asset_q, service.accepted_asset_types(ticket["state"]))
    if ticket.get("holder_flow"):
        # Roteiros de gestão: mostra os itens que estão com a pessoa (ou o que for buscado)
        person = ticket.get("kit_person")
        term = asset_q or (person["name"] if person else "")
        found = ativos_service.list_assets(per_page=50, search=term, include_reservation=True)["items"] if term else []
        if person and not asset_q:
            names = {person["holder"], *person.get("previous_holders", [])}
            found = [item for item in found if item["current_holder"] in names]
        linked_ids = {item["asset_id"] for item in ticket["linked_assets"]}
        available = [item for item in found if not item.get("reserved_ticket_id") and item["id"] not in linked_ids]
        unavailable = []
    chip_types = {t["slug"] for t in config_service.list_entity_types() if any(f["key"] == "iccid" for f in t["fields"])}
    available_chips = [item for item in ativos_service.stock_for_ticket(asset_q, [])[0] if item["type_slug"] in chip_types]
    users = ativos_service.list_users()
    holder_fields = set()
    location_fields = set()
    if current_phase:
        line_number = ticket["state"].get("line_number")
        if (line_number and current_phase.get("status") != "concluida"
                and any(field["key"] == "numero_linha_ativada" for field in current_phase["fields"])):
            values = current_phase.setdefault("field_values", {})
            if not values.get("numero_linha_ativada"):
                values["numero_linha_ativada"] = line_number
        recipient = next((user for user in users if ticket["requester_name"] in [user["holder"], *user["previous_holders"]]), None)
        for rule in current_phase.get("rules", []):
            holder_key = rule.get("set_holder_from_field")
            if holder_key and holder_key != "__CLEAR__":
                holder_fields.add(holder_key)
            location_key = rule.get("set_hierarchy_from_field")
            if location_key:
                location_fields.add(location_key)
        if recipient and not ticket["state"].get("requester_only") and current_phase.get("status") != "concluida":
            values = current_phase.setdefault("field_values", {})
            for key in holder_fields:
                if not values.get(key) or values[key] in recipient["previous_holders"]:
                    values[key] = recipient["holder"]
            for key in location_fields:
                if not values.get(key) and ticket["hierarchy_id"]:
                    values[key] = ticket["hierarchy_id"]

    can_edit = ticket["status"] in ("em_andamento", "pausado")
    editable_phase = bool(ticket["status"] == "em_andamento" and current_phase and active_phase_idx == view_phase_idx
                          and current_phase["status"] != "concluida")
    required_types = set(ticket["state"].get("required_asset_types", []))
    linked_types = {item["type_slug"] for item in ticket["linked_assets"]}
    is_delivery = bool(current_phase and any(
        (rule.get("movement_type") or "").casefold() == "entrega" for rule in current_phase["rules"]
    ))
    missing = []
    staged = any(phase.get("requires_items") for phase in phases)
    needs_items = is_delivery or (current_phase or {}).get("requires_items") or (required_types and not staged)
    items_here = bool(editable_phase and needs_items)
    if editable_phase and needs_items:
        if required_types:
            types = config_service.list_entity_types()
            names = {item["slug"]: item["name"] for item in types}
            missing = [names.get(slug, "Tipo exigido pelo atendimento") for slug in sorted(required_types - linked_types)]
        elif is_delivery and not linked_types:
            missing = ["Pelo menos um item"]

    missing_recipients = (editable_phase and is_delivery and ticket["state"].get("require_item_recipients")
                          and any(not asset["recipient"] for asset in ticket["linked_assets"]))

    return templates.TemplateResponse(
        request,
        "chamados/detail.html",
        _base_context(
            request,
            ticket=ticket,
            phases=phases,
            view_phase_idx=view_phase_idx,
            current_phase=current_phase,
            active_phase_idx=active_phase_idx,
            editable_phase=editable_phase,
            can_edit=can_edit,
            missing_assets=missing,
            missing_recipients=missing_recipients,
            asset_roles=_targeted_roles(ticket["state"]),
            items_open=itens or bool(asset_q),
            edited_item=item,
            hierarchy_nodes=hierarchy_nodes,
            hierarchy_by_id=hierarchy_by_id,
            available_assets=available,
            available_chips=available_chips,
            items_here=items_here,
            unavailable_assets=unavailable,
            users=users,
            phone_lines=service.list_phone_lines(),
            holder_fields=holder_fields,
            location_fields=location_fields,
            asset_q=asset_q,
        ),
    )


# =====================================================================
# 4. VÍNCULO MÚLTIPLO DE ATIVOS DURANTE O ATENDIMENTO
# =====================================================================
@router.post("/{ticket_id}/contatos")
def atualizar_contatos(request: Request, ticket_id: int, recipient_registration: str = Form(""),
                       line_number: str = Form(""), requester_name: str = Form(""),
                       requester_only: bool = Form(False)):
    recipient = next((user for user in ativos_service.list_users()
                      if user["registration"] == recipient_registration), None)
    if recipient_registration and not recipient:
        return JSONResponse({"error": "Selecione um usuário cadastrado."}, status_code=422)
    name = requester_name.strip() if requester_only else recipient["holder"] if recipient else ""
    try:
        service.update_ticket_contacts(
            ticket_id, name,
            recipient["hierarchy_id"] if recipient else None, line_number, _get_tech(request), requester_only=requester_only,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    cr_label = " - ".join(str(value) for value in (recipient["cr_code"], recipient["cr_name"]) if value) if recipient else ""
    return {"message": "Dados do atendimento salvos.", "line": line_number,
            "user": name if requester_only or recipient else None, "cr": cr_label,
            "cr_id": recipient["hierarchy_id"] if recipient else None,
            "followup": _render_followup(request, ticket_id).body.decode("utf-8")}


def _render_followup(request: Request, ticket_id: int):
    ticket = service.get_ticket(ticket_id)
    hierarchy = config_service.list_hierarchy_trees()
    paths = {node["id"]: node["full_path"] for nodes in hierarchy.values() for node in nodes}
    return templates.TemplateResponse(request, "chamados/followup.html",
                                      {"ticket": ticket, "hierarchy_by_id": paths})


@router.post("/{ticket_id}/ativos/{asset_id}/destinatario")
def vincular_destinatario(request: Request, ticket_id: int, asset_id: int,
                         recipient_registration: str = Form(""), phase_idx: int = Form(0),
                         item_notes: Optional[str] = Form(None), item_line: Optional[str] = Form(None),
                         item_iccid: str = Form(""), item_iccid_edit: bool = Form(False)):
    url = f"/chamados/{ticket_id}?phase={phase_idx}&item={asset_id}"
    try:
        # Linha digitada que ainda não existe: cadastra na hora (sem janela extra)
        if item_line and item_line.strip() and item_line.strip() not in service.list_phone_lines():
            item_line = service.register_phone_line(item_line)
        service.set_item_recipient(
            ticket_id, asset_id, recipient_registration.strip(), _get_tech(request),
            item_notes=item_notes, item_line=item_line.strip() if item_line is not None else None,
            item_iccid=item_iccid if item_iccid_edit or item_iccid else None,
        )
    except ValueError as exc:
        return _redirect(url, err=str(exc))
    return _redirect(url, msg="Dados do item salvos.")


@router.post("/{ticket_id}/pessoa")
def atualizar_pessoa_do_chamado(request: Request, ticket_id: int, registration: str = Form(...),
                                role: Optional[str] = Form(None), email: Optional[str] = Form(None),
                                address: Optional[str] = Form(None)):
    """Completa cargo, e-mail e endereço da pessoa sem sair do chamado."""
    person = next((u for u in ativos_service.list_users() if u["registration"] == registration.strip().upper()), None)
    if not person:
        return JSONResponse({"error": "Pessoa não encontrada."}, status_code=404)
    try:
        ativos_service.update_user(person["name"], person["registration"], person["hierarchy_id"],
                                   email=email, address=address, role=role)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return {"ok": True, "followup": _render_followup(request, ticket_id).body.decode("utf-8")}


@router.get("/{ticket_id}/etiquetas", response_class=HTMLResponse)
def etiquetas_do_kit(request: Request, ticket_id: int):
    """Etiquetas prontas: envelope do chip (linha e CR), caixa (senha) e kit (responsável, linha, CR, chamado)."""
    ticket = service.get_ticket(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Chamado não encontrado")
    values = {}
    for phase in ticket["state"].get("phases", []):
        values.update({k: v for k, v in phase.get("field_values", {}).items() if v})
    chips = [a for a in ticket["linked_assets"] if a["is_chip"]]
    devices = [a for a in ticket["linked_assets"] if not a["is_chip"]]
    chip = next((c for c in chips if c["item_line"]), chips[0] if chips else None)
    person = ticket.get("kit_person") or next((a["recipient"] for a in ticket["linked_assets"] if a["recipient"]), None)
    paths = {n["id"]: n for nodes in config_service.list_hierarchy_trees().values() for n in nodes}
    node = paths.get(person["hierarchy_id"]) if person else None
    device_data = json.loads(devices[0]["custom_data"] or "{}") if devices else {}
    return templates.TemplateResponse(request, "chamados/etiquetas.html", {
        "ticket": ticket, "person": person,
        "cr": " - ".join(x for x in (node["code"], node["name"]) if x) if node else "",
        "line": chip["item_line"] if chip else "", "iccid": chip["tag_code"] if chip else "",
        "password": values.get("senha_aparelho", ""), "device_number": device_data.get("numero_aparelho", ""),
        "has_password": any(f["key"] == "senha_aparelho" for p in ticket["state"].get("phases", []) for f in p["fields"]),
    })


@router.post("/{ticket_id}/ativos/{device_id}/chip")
def colocar_chip_no_aparelho(request: Request, ticket_id: int, device_id: int,
                             chip_id: int = Form(0), phase_idx: int = Form(0)):
    """Aparelho -> chip (ICCID). chip_id vazio tira o chip do aparelho."""
    url = f"/chamados/{ticket_id}?phase={phase_idx}&item={device_id}"
    try:
        service.pair_chip_with_device(ticket_id, device_id, chip_id, _get_tech(request))
    except ValueError as exc:
        return _redirect(url, err=str(exc))
    return _redirect(url, msg="Chip salvo.")


@router.post("/{ticket_id}/ativos/vincular")
def vincular_ativo_chamado(
    request: Request,
    ticket_id: int,
    asset_id: int = Form(...),
    asset_role: str = Form("Principal"),
    recipient_registration: str = Form(""),
    phase_idx: int = Form(0),
):
    tech = _get_tech(request)
    try:
        service.link_asset_to_ticket(
            ticket_id=ticket_id,
            asset_id=asset_id,
            asset_role=asset_role,
            technician=tech,
            recipient_registration=recipient_registration.strip(),
        )
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}&itens=true", msg="Item adicionado ao atendimento.")
    except Exception as exc:
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}&itens=true", err=str(exc))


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
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}&itens=true", err=str(exc))
    return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}&itens=true", msg="Item retirado do atendimento.")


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

    for key in form.getlist("boolean_field"):
        field_values.setdefault(str(key), "Não")
    if action == "save_inline":
        try:
            service.save_phase_details(ticket_id, phase_idx, field_values, phase_notes)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return _render_followup(request, ticket_id)

    if action in ("save_only", "pause"):
        try:
            service.save_phase_progress(
                ticket_id=ticket_id,
                phase_index=phase_idx,
                checked_task_ids=checked_tasks,
                field_values=field_values,
                phase_notes=phase_notes,
                technician=tech,
                pause=action == "pause",
            )
        except ValueError as exc:
            return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=str(exc))
        message = "Atendimento pausado. Seu progresso foi salvo." if action == "pause" else "Progresso salvo."
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", msg=message)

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
        err_msg = " ".join(outcome["errors"])
        return _redirect(f"/chamados/{ticket_id}?phase={phase_idx}", err=err_msg)

    next_idx = outcome["next_phase_index"]
    return _redirect(
        f"/chamados/{ticket_id}?phase={next_idx}",
        msg="Atendimento concluído." if outcome["ticket_completed"] else "Etapa concluída.",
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
