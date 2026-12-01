import uuid
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config_loader import ensure_data_directories
from app.modules.ativos import service
from app.modules.configuracao import service as config_service

# Ações de gestão (Manual Sapore 4.2, 5.1, 5.2, 5.3): cada uma abre um roteiro já preenchido
FLOWS = [
    {"slug": "transferencia-ativo", "label": "Transferir para outra pessoa", "icon": "⇄", "tone": "blue"},
    {"slug": "devolucao-ativo", "label": "Devolver para a sede", "icon": "↩", "tone": "slate"},
    {"slug": "perda-roubo-ativo", "label": "Perda, roubo ou furto", "icon": "⚠", "tone": "rose"},
    {"slug": "danificado-ativo", "label": "Quebrado / danificado", "icon": "🔧", "tone": "amber"},
    {"slug": "desligamento-colaborador", "label": "Desligamento", "icon": "⏏", "tone": "slate", "person_only": True},
]

router = APIRouter(prefix="/ativos", tags=["Ativos"])
TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)


def _base_context(request: Request, **extra):
    settings = config_service.get_all_settings()
    current_tech = request.cookies.get("current_technician")
    if not current_tech or current_tech not in settings["team_members"]:
        current_tech = settings["team_members"][0] if settings["team_members"] else "Paulo"
    context = {
        "request": request,
        "settings": settings,
        "current_technician": current_tech,
        "active_nav": "ativos",
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
    }
    context.update(extra)
    return context


def _redirect(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    if msg:
        separator = "&" if "?" in url else "?"
        url += f"{separator}msg={quote(msg)}"
    elif err:
        separator = "&" if "?" in url else "?"
        url += f"{separator}err={quote(err)}"
    return RedirectResponse(url=url, status_code=303)


@router.get("", response_class=HTMLResponse)
def ativos_index(
    request: Request,
    page: int = 1,
    q: str = "",
    type_id: int | Literal[""] | None = None,
    status: str = "",
    hierarchy_id: int | Literal[""] | None = None,
):
    type_id = None if type_id == '' else type_id
    hierarchy_id = None if hierarchy_id == '' else hierarchy_id
    settings = config_service.get_all_settings()
    result = service.list_assets(
        page=page,
        per_page=int(settings.get("items_per_page", 25)),
        search=q,
        type_id=type_id,
        status_key=status,
        hierarchy_id=hierarchy_id,
    )
    entity_types = config_service.list_entity_types()
    hierarchy_trees = config_service.list_hierarchy_trees()
    hierarchy_nodes = [node for nodes in hierarchy_trees.values() for node in nodes]

    return templates.TemplateResponse(
        request,
        "ativos/index.html",
        _base_context(
            request,
            result=result,
            summary=service.stock_summary(),
            entity_types=entity_types,
            hierarchy_nodes=hierarchy_nodes,
            q=q,
            selected_type=type_id,
            selected_status=status,
            selected_hierarchy=hierarchy_id,
        ),
    )


def _grid_rows(form, keys):
    """Lê as linhas da planilha (row__<campo>) e ignora linhas totalmente vazias."""
    columns = {key: [str(v) for v in form.getlist(f"row__{key}")] for key in keys}
    total = max((len(v) for v in columns.values()), default=0)
    rows = []
    for index in range(total):
        row = {key: (columns[key][index] if index < len(columns[key]) else "").strip() for key in keys}
        if any(row.values()):
            rows.append(row)
    return rows


def _render_intake(request: Request, type_id: Optional[int], batch: bool = False, form=None, error: str = "",
                   *, compact=False, rows=None):
    entity_types = config_service.list_entity_types()
    selected = next((item for item in entity_types if item["id"] == type_id), None)
    if selected is None and entity_types:
        selected = entity_types[0]
    intake = service.intake_fields(selected["fields"] if selected else [])
    hierarchy_nodes = [node for nodes in config_service.list_hierarchy_trees().values() for node in nodes]
    columns = intake["columns"] or [{"key": "tag_code", "label": "Código / Patrimônio", "required": True}]
    shared = [field for field in (selected["fields"] if selected else [])
              if field not in columns and field != intake["model"] and field["key"] not in intake["deferred_keys"]]
    return templates.TemplateResponse(
        request,
        "ativos/intake.html",
        _base_context(
            request,
            entity_types=entity_types,
            selected_type=selected,
            hierarchy_nodes=hierarchy_nodes,
            intake=intake,
            columns=columns,
            shared_fields=shared,
            models=service.list_models(selected["id"]) if selected else [],
            rows=rows or [],
            compact=compact,
            form_values=form or {},
            err=error or request.query_params.get("err", ""),
        ),
        status_code=422 if error else 200,
    )


@router.get("/novo", response_class=HTMLResponse)
def novo_asset(request: Request, type_id: Optional[int] = None, lote: bool = False, rapido: bool = False):
    return _render_intake(request, type_id, compact=rapido)


@router.post("/novo")
async def criar_asset(request: Request, rapido: bool = False):
    form = await request.form()
    type_id = None
    rows = []
    try:
        type_id = int(form.get("type_id", ""))
        entity = next((t for t in config_service.list_entity_types() if t["id"] == type_id), None)
        if not entity:
            raise ValueError("Tipo de item inválido.")
        intake = service.intake_fields(entity["fields"])
        barcode_key = intake["barcode"]["key"] if intake["barcode"] else "tag_code"
        keys = [field["key"] for field in intake["columns"]] or ["tag_code"]
        if form.getlist(f"row__{barcode_key}"):
            rows = _grid_rows(form, keys)
        elif form.get("fixed_batch") == "1":  # formato antigo: um código por linha
            rows = [{barcode_key: line.strip()} for line in str(form.get("fixed_codes", "")).splitlines() if line.strip()]
        else:
            rows = [{barcode_key: str(form.get("fixed_tag_code", "")).strip()}]
        if not rows:
            raise ValueError("Informe pelo menos um item.")
        missing = [str(n) for n, row in enumerate(rows, 1) if not row.get(barcode_key)]
        if missing:
            raise ValueError(f"Falta o código ({intake['barcode']['label'] if intake['barcode'] else 'código'}) "
                             f"na linha {', '.join(missing)}.")
        codes = [row[barcode_key] for row in rows]
        repeated = sorted({code for code in codes if codes.count(code) > 1})
        if repeated:
            raise ValueError(f"Código repetido na lista: {', '.join(repeated)}.")
        custom_values = {key: value for key, value in form.items() if not key.startswith(("fixed_", "row__"))}
        hierarchy_raw = str(form.get("fixed_hierarchy_id", "")).strip()
        asset_ids = service.create_assets(
            type_id=type_id,
            codes=codes,
            display_name=str(form.get("fixed_display_name", "")),
            hierarchy_id=int(hierarchy_raw) if hierarchy_raw else None,
            notes=str(form.get("fixed_notes", "")),
            custom_values=custom_values,
            technician=_base_context(request)["current_technician"],
            batch=len(codes) > 1,
            per_item=[{k: v for k, v in row.items() if k != barcode_key} for row in rows],
        )
        if rapido:
            asset = service.get_asset(asset_ids[0])
            return templates.TemplateResponse(
                request, "chamados/quick_done.html", {"result": {
                    "kind": "asset", "id": asset["id"], "type": asset["type_slug"],
                    "label": f"{asset['type_name']} · {asset['tag_code']} · {asset['display_name']}",
                }},
            )
        if len(asset_ids) > 1:
            return _redirect(f"/ativos?type_id={type_id}", msg=f"{len(asset_ids)} itens cadastrados no estoque.")
        return _redirect(f"/ativos/{asset_ids[0]}", msg="Item cadastrado no estoque.")
    except ValueError as exc:
        return _render_intake(request, type_id, form=form, error=str(exc), compact=rapido, rows=rows)


def _render_users(request: Request, matricula: str = "", *, compact=False, error="", submitted=None,
                  q: str = "", batch_rows=None, show_batch=False):
    users = [] if compact else service.list_users()
    term = q.strip().casefold()
    shown = [u for u in users if not term or term in " ".join(
        str(u.get(k) or "") for k in ("name", "registration", "cr_code", "cr_name", "role", "email")).casefold()]
    user = next((item for item in users if item["registration"] == matricula), None)
    hierarchy_nodes = [node for nodes in config_service.list_hierarchy_trees().values() for node in nodes]
    return templates.TemplateResponse(
        request,
        "ativos/users.html",
        _base_context(
            request, users=users, user=user, hierarchy_nodes=hierarchy_nodes,
            compact=compact, submitted=submitted or {}, err=error or request.query_params.get("err", ""),
            shown_users=shown, q=q, flows=FLOWS, batch_rows=batch_rows or [], show_batch=show_batch or bool(batch_rows),
            links=service.list_user_links(user["holder"], user["previous_holders"]) if user else None,
        ),
        status_code=422 if error else 200,
    )


@router.get("/usuarios", response_class=HTMLResponse)
def usuarios_ativos(request: Request, matricula: str = "", rapido: bool = False, q: str = "", lote: bool = False):
    return _render_users(request, matricula, compact=rapido, q=q, show_batch=lote)


@router.post("/usuarios/lote")
async def cadastrar_pessoas_em_lote(request: Request):
    """Várias pessoas de uma vez (colar do Excel). CR pelo código; se não existir, cria com o nome do CR."""
    form = await request.form()
    keys = ["name", "registration", "cr_code", "cr_name", "role", "email", "address"]
    rows = _grid_rows(form, keys)
    nodes = [n for nodes in config_service.list_hierarchy_trees().values() for n in nodes]
    by_code = {}
    for node in nodes:
        if node.get("code"):
            by_code.setdefault(str(node["code"]).strip().upper(), node["id"])
    created, failed = 0, []
    for number, row in enumerate(rows, 1):
        code = row["cr_code"].upper()
        hierarchy_id = by_code.get(code)
        try:
            service.create_user(row["name"], row["registration"], hierarchy_id,
                                cr_code="" if hierarchy_id else code, cr_name="" if hierarchy_id else row["cr_name"],
                                email=row["email"], address=row["address"], role=row["role"])
            created += 1
            if not hierarchy_id and code:
                nodes = [n for ns in config_service.list_hierarchy_trees().values() for n in ns]
                by_code = {str(n["code"]).strip().upper(): n["id"] for n in nodes if n.get("code")}
        except ValueError as exc:
            failed.append({**row, "error": f"Linha {number}: {exc}"})
    if failed:
        return _render_users(request, error=f"{created} cadastrada(s). Corrija as linhas abaixo e envie de novo.",
                             batch_rows=failed)
    return _redirect("/ativos/usuarios", msg=f"{created} pessoa(s) cadastrada(s).")


@router.post("/usuarios")
def cadastrar_usuario_ativo(
    request: Request,
    rapido: bool = False,
    name: str = Form(...),
    registration: str = Form(...),
    hierarchy_id: Optional[int] = Form(None),
    cr_code: str = Form(""),
    cr_name: str = Form(""),
    email: str = Form(""),
    address: str = Form(""),
    role: str = Form(""),
):
    try:
        service.create_user(name, registration, hierarchy_id, cr_code=cr_code, cr_name=cr_name,
                            email=email, address=address, role=role)
    except ValueError as exc:
        if rapido:
            return _render_users(request, compact=True, error=str(exc), submitted={
                "name": name, "registration": registration, "hierarchy_id": hierarchy_id,
                "cr_code": cr_code, "cr_name": cr_name, "email": email, "address": address, "role": role,
            })
        return _redirect("/ativos/usuarios", err=str(exc))
    if rapido:
        user = next(item for item in service.list_users() if item["registration"] == registration.strip().upper())
        return templates.TemplateResponse(
            request, "chamados/quick_done.html", {"result": {"kind": "user", **user}},
        )
    return _redirect(
        f"/ativos/usuarios?matricula={quote(registration.strip().upper(), safe='')}",
        msg="Usuário cadastrado.",
    )


@router.post("/usuarios/acao")
def acao_da_pessoa(request: Request, registration: str = Form(...), slug: str = Form(...), external_ref: str = Form("")):
    from app.modules.chamados import service as chamados_service
    user = next((u for u in service.list_users() if u["registration"] == registration.strip().upper()), None)
    profile = f"/ativos/usuarios?matricula={quote(registration.strip().upper(), safe='')}"
    if not user:
        return _redirect("/ativos/usuarios", err="Pessoa não encontrada.")
    items = service.list_user_links(user["holder"], user["previous_holders"])["assets"]
    try:
        ticket_id = chamados_service.start_management_ticket(
            slug, external_ref, [item["id"] for item in items], user["registration"],
            _base_context(request)["current_technician"])
    except ValueError as exc:
        return _redirect(profile, err=str(exc))
    return _redirect(f"/chamados/{ticket_id}", msg="Atendimento aberto com os itens da pessoa.")


@router.post("/usuarios/editar")
def editar_usuario_ativo(
    name: str = Form(...),
    registration: str = Form(...),
    hierarchy_id: Optional[int] = Form(None),
    cr_code: str = Form(""),
    cr_name: str = Form(""),
    email: str = Form(""),
    address: str = Form(""),
    role: str = Form(""),
):
    profile = f"/ativos/usuarios?matricula={quote(registration.strip().upper(), safe='')}"
    try:
        service.update_user(name, registration, hierarchy_id, cr_code=cr_code, cr_name=cr_name,
                            email=email, address=address, role=role)
    except ValueError as exc:
        return _redirect(profile, err=str(exc))
    return _redirect(profile, msg="Usuário atualizado.")


@router.get("/{asset_id}", response_class=HTMLResponse)
def detalhe_asset(request: Request, asset_id: int):
    asset = service.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Ativo não encontrado")
    hierarchy_trees = config_service.list_hierarchy_trees()
    hierarchy_nodes = [node for nodes in hierarchy_trees.values() for node in nodes]

    return templates.TemplateResponse(
        request,
        "ativos/detail.html",
        _base_context(
            request,
            asset=asset,
            links=service.asset_links(asset),
            flows=[f for f in FLOWS if not f.get("person_only")],
            hierarchy_nodes=hierarchy_nodes,
            users=service.list_users(),
        ),
    )


@router.post("/{asset_id}/acao")
def acao_do_item(request: Request, asset_id: int, slug: str = Form(...), external_ref: str = Form("")):
    from app.modules.chamados import service as chamados_service
    asset = service.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Ativo não encontrado")
    try:
        ticket_id = chamados_service.start_management_ticket(
            slug, external_ref, [asset_id], service.holder_registration(asset["current_holder"]),
            _base_context(request)["current_technician"])
    except ValueError as exc:
        return _redirect(f"/ativos/{asset_id}", err=str(exc))
    return _redirect(f"/chamados/{ticket_id}", msg="Atendimento aberto.")


@router.get("/{asset_id}/editar", response_class=HTMLResponse)
def editar_asset(request: Request, asset_id: int):
    asset = service.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Ativo não encontrado")
    entity_types = config_service.list_entity_types()
    selected = config_service.get_entity_type(asset["type_id"])
    hierarchy_trees = config_service.list_hierarchy_trees()
    hierarchy_nodes = [node for nodes in hierarchy_trees.values() for node in nodes]

    return templates.TemplateResponse(
        request,
        "ativos/form.html",
        _base_context(
            request,
            asset=asset,
            entity_types=entity_types,
            selected_type=selected,
            hierarchy_nodes=hierarchy_nodes,
            is_edit=True,
            intake=service.intake_fields(asset["fields"]),
        ),
    )


@router.post("/{asset_id}/editar")
async def atualizar_asset(request: Request, asset_id: int):
    form = await request.form()
    try:
        custom_values = {key: value for key, value in form.multi_items() if not key.startswith("fixed_")}
        hierarchy_raw = str(form.get("fixed_hierarchy_id", "")).strip()
        technician = request.cookies.get("current_technician") or "Paulo"
        service.update_asset(
            asset_id=asset_id,
            tag_code=str(form.get("fixed_tag_code", "")),
            display_name=str(form.get("fixed_display_name", "")),
            hierarchy_id=int(hierarchy_raw) if hierarchy_raw else None,
            notes=str(form.get("fixed_notes", "")),
            custom_values=custom_values,
            technician=technician,
        )
        return _redirect(f"/ativos/{asset_id}", msg="Ativo atualizado com sucesso.")
    except (KeyError, ValueError) as exc:
        return _redirect(f"/ativos/{asset_id}/editar", err=str(exc))


@router.post("/{asset_id}/excluir")
def baixar_asset(request: Request, asset_id: int):
    asset = service.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Ativo não encontrado.")
    try:
        if asset["status_key"] != "baixado":
            service.register_movement(
                asset_id, "Baixa", "", "", asset["hierarchy_id"],
                _base_context(request)["current_technician"], "Baixa feita pela ficha do ativo.",
            )
    except ValueError as exc:
        return _redirect(f"/ativos/{asset_id}", err=str(exc))
    return _redirect(f"/ativos/{asset_id}", msg="Baixa registrada. O histórico foi mantido.")


@router.post("/{asset_id}/movimentar")
def movimentar_asset(
    asset_id: int,
    movement_type: str = Form(...),
    to_status: str = Form(...),
    to_holder: str = Form(""),
    to_hierarchy_id: str = Form(""),
    notes: str = Form(""),
    request: Request = None,
):
    settings = config_service.get_all_settings()
    technician = request.cookies.get("current_technician") if request else None
    if not technician or technician not in settings["team_members"]:
        technician = settings["team_members"][0] if settings["team_members"] else "Paulo"

    try:
        service.register_movement(
            asset_id=asset_id,
            movement_type=movement_type,
            to_status=to_status,
            to_holder=to_holder,
            to_hierarchy_id=int(to_hierarchy_id) if to_hierarchy_id else None,
            technician=technician,
            notes=notes,
        )
        return _redirect(f"/ativos/{asset_id}", msg=f"Movimentação '{movement_type}' registrada.")
    except ValueError as exc:
        return _redirect(f"/ativos/{asset_id}", err=str(exc))


@router.post("/{asset_id}/anexos")
async def enviar_anexo(
    asset_id: int,
    request: Request,
    file: UploadFile = File(...),
    description: str = Form(""),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Nenhum arquivo enviado")

    allowed_types = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
    if file.content_type not in allowed_types:
        return _redirect(f"/ativos/{asset_id}", err="Envie apenas JPG, PNG, WEBP ou PDF.")

    content = await file.read()
    if len(content) > 15 * 1024 * 1024:
        return _redirect(f"/ativos/{asset_id}", err="O arquivo excede 15 MB.")

    anexos_dir = ensure_data_directories()["anexos_dir"]
    safe_name = Path(file.filename).name
    stored_name = f"asset_{asset_id}_{uuid.uuid4().hex}_{safe_name}"
    stored_path = anexos_dir / stored_name
    stored_path.write_bytes(content)

    settings = config_service.get_all_settings()
    technician = request.cookies.get("current_technician")
    if not technician or technician not in settings["team_members"]:
        technician = settings["team_members"][0] if settings["team_members"] else "Paulo"

    service.add_attachment(
        asset_id=asset_id,
        original_filename=safe_name,
        stored_filename=stored_name,
        mime_type=file.content_type or "application/octet-stream",
        file_size=len(content),
        description=description,
        uploaded_by=technician,
    )
    return _redirect(f"/ativos/{asset_id}", msg="Anexo enviado com sucesso.")


@router.get("/{asset_id}/anexos/{attachment_id}/ver")
def ver_anexo(asset_id: int, attachment_id: int):
    attachment = service.get_attachment(attachment_id)
    if not attachment or int(attachment["owner_id"]) != asset_id:
        raise HTTPException(status_code=404, detail="Anexo não encontrado")
    path = ensure_data_directories()["anexos_dir"] / str(attachment["stored_filename"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Arquivo físico não encontrado")
    return FileResponse(path, filename=attachment["original_filename"], media_type=attachment["mime_type"])


@router.post("/{asset_id}/anexos/{attachment_id}/excluir")
def excluir_anexo(asset_id: int, attachment_id: int):
    attachment = service.delete_attachment(asset_id, attachment_id)
    if not attachment:
        return _redirect(f"/ativos/{asset_id}", err="Anexo não encontrado.")
    path = ensure_data_directories()["anexos_dir"] / str(attachment["stored_filename"])
    if path.exists():
        path.unlink()
    return _redirect(f"/ativos/{asset_id}", msg="Anexo excluído com sucesso.")
