from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.config_loader import ensure_data_directories, load_config
from app.modules.configuracao import service

router = APIRouter(prefix="/configuracao", tags=["Configuração"])

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)


class ReorderPayload(BaseModel):
    ordered_ids: Optional[List[int]] = None
    ordered_keys: Optional[List[str]] = None


def _base_context(request: Request, **extra):
    settings = service.get_all_settings()
    current_tech = request.cookies.get("current_technician")
    if not current_tech or current_tech not in settings["team_members"]:
        current_tech = settings["team_members"][0] if settings["team_members"] else "Paulo"

    ctx = {
        "request": request,
        "settings": settings,
        "current_technician": current_tech,
        "active_nav": "configuracao",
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
# PÁGINA PRINCIPAL DE CONFIGURAÇÃO (Abas: Tipos & Campos, Hierarquias, Geral)
# =====================================================================
@router.get("", response_class=HTMLResponse)
def configuracao_index(
    request: Request,
    tab: str = "tipos",
    type_id: Optional[int] = None,
    tree: Optional[str] = None,
):
    entity_types = service.list_entity_types()
    selected_type = None
    if type_id:
        selected_type = service.get_entity_type(type_id)
    if not selected_type and entity_types:
        selected_type = entity_types[0]

    trees = service.list_hierarchy_trees()
    tree_names = list(trees.keys()) or ["Localização / Setor"]
    selected_tree = tree if (tree and tree in trees) else tree_names[0]

    cfg = load_config()
    dirs = ensure_data_directories()

    # Quantas pessoas e itens usam cada CR / local
    from app.database import db_session
    usage = {}
    with db_session() as conn:
        for row in conn.execute("SELECT hierarchy_id AS h, COUNT(*) AS c FROM assets WHERE hierarchy_id IS NOT NULL GROUP BY hierarchy_id"):
            usage.setdefault(row["h"], {"people": 0, "items": 0})["items"] = row["c"]
        for row in conn.execute("""
            SELECT CAST(json_extract(value_json, '$.hierarchy_id') AS INTEGER) AS h, COUNT(*) AS c
            FROM app_settings WHERE key GLOB 'asset_user:*' GROUP BY h"""):
            if row["h"]:
                usage.setdefault(row["h"], {"people": 0, "items": 0})["people"] = row["c"]

    return templates.TemplateResponse(
        request,
        "configuracao/index.html",
        _base_context(
            request,
            tab=tab,
            entity_types=entity_types,
            selected_type=selected_type,
            trees=trees,
            tree_names=tree_names,
            selected_tree=selected_tree,
            usage=usage,
            config_file=cfg,
            resolved_data_dir=str(dirs["data_dir"]),
            resolved_db_path=str(dirs["db_path"]),
        ),
    )


# =====================================================================
# SELETOR RÁPIDO DE TÉCNICO NO TOPO DA TELA
# =====================================================================
@router.post("/tecnico-atual")
def set_current_technician(
    request: Request,
    technician: str = Form(...),
    redirect_to: str = Form("/"),
):
    resp = RedirectResponse(url=redirect_to or "/", status_code=303)
    resp.set_cookie(
        key="current_technician",
        value=technician.strip(),
        max_age=60 * 60 * 24 * 365,
        path="/",
    )
    return resp


# =====================================================================
# CRUD DE TIPOS DE ATIVO (entity_types)
# =====================================================================
@router.post("/tipos/novo")
def criar_tipo_ativo(
    name: str = Form(...),
    icon: str = Form("smartphone"),
    description: str = Form(""),
):
    new_id = service.create_entity_type(name=name, icon=icon, description=description)
    return _redirect(
        f"/configuracao?tab=tipos&type_id={new_id}",
        msg=f"Tipo de ativo '{name}' criado! Agora adicione ou personalize os campos dele.",
    )


@router.post("/tipos/{type_id}/editar")
def editar_tipo_ativo(
    type_id: int,
    name: str = Form(...),
    icon: str = Form("smartphone"),
    description: str = Form(""),
):
    service.update_entity_type_meta(type_id=type_id, name=name, icon=icon, description=description)
    return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", msg="Dados do tipo de ativo atualizados.")


@router.post("/tipos/{type_id}/excluir")
def excluir_tipo_ativo(type_id: int):
    res = service.delete_entity_type(type_id)
    if not res["ok"]:
        return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", err=res["message"])
    return _redirect("/configuracao?tab=tipos", msg=res["message"])


@router.post("/tipos/reordenar")
def reordenar_tipos_ativo(payload: ReorderPayload):
    if payload.ordered_ids:
        service.reorder_entity_types(payload.ordered_ids)
    return JSONResponse({"ok": True})


# =====================================================================
# CAMPOS DINÂMICOS DE UM TIPO DE ATIVO
# =====================================================================
@router.post("/tipos/{type_id}/campos/salvar")
def salvar_campo_dinamico(
    type_id: int,
    label: str = Form(...),
    field_type: str = Form("text"),
    required: Optional[str] = Form(None),
    show_in_table: Optional[str] = Form(None),
    placeholder: str = Form(""),
    options_raw: str = Form(""),
    existing_key: Optional[str] = Form(None),
):
    service.save_field_to_entity_type(
        type_id=type_id,
        label=label,
        field_type=field_type,
        required=bool(required),
        show_in_table=bool(show_in_table),
        placeholder=placeholder,
        options_raw=options_raw,
        existing_key=existing_key or None,
    )
    acao = "atualizado" if existing_key else "adicionado"
    return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", msg=f"Campo '{label}' {acao} com sucesso.")


@router.post("/tipos/{type_id}/campos/{field_key}/excluir")
def excluir_campo_dinamico(type_id: int, field_key: str):
    service.delete_field_from_entity_type(type_id, field_key)
    return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", msg="Campo removido do tipo de ativo.")


@router.post("/tipos/{type_id}/campos/reordenar")
def reordenar_campos_dinamicos(type_id: int, payload: ReorderPayload):
    if payload.ordered_keys:
        service.reorder_fields_of_entity_type(type_id, payload.ordered_keys)
    return JSONResponse({"ok": True})


# =====================================================================
# STATUS DINÂMICOS DE UM TIPO DE ATIVO
# =====================================================================
@router.post("/tipos/{type_id}/status/salvar")
def salvar_status_dinamico(
    type_id: int,
    label: str = Form(...),
    color: str = Form("blue"),
    is_default: Optional[str] = Form(None),
    existing_key: Optional[str] = Form(None),
):
    service.save_status_to_entity_type(
        type_id=type_id,
        label=label,
        color=color,
        is_default=bool(is_default),
        existing_key=existing_key or None,
    )
    return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", msg=f"Status '{label}' salvo com sucesso.")


@router.post("/tipos/{type_id}/status/{status_key}/excluir")
def excluir_status_dinamico(type_id: int, status_key: str):
    result = service.delete_status_from_entity_type(type_id, status_key)
    if not result["ok"]:
        return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", err=result["message"])
    return _redirect(f"/configuracao?tab=tipos&type_id={type_id}", msg=result["message"])


@router.post("/tipos/{type_id}/status/reordenar")
def reordenar_status_dinamicos(type_id: int, payload: ReorderPayload):
    if payload.ordered_keys:
        service.reorder_statuses_of_entity_type(type_id, payload.ordered_keys)
    return JSONResponse({"ok": True})


# =====================================================================
# HIERARQUIAS EM ÁRVORE (hierarchy_nodes)
# =====================================================================
@router.post("/hierarquias/salvar")
def salvar_no_hierarquia(
    tree_name: str = Form("Localização / Setor"),
    new_tree_name: str = Form(""),
    name: str = Form(...),
    code: str = Form(""),
    parent_id: Optional[str] = Form(None),
    node_id: Optional[str] = Form(None),
):
    target_tree = new_tree_name.strip() if new_tree_name.strip() else tree_name.strip()
    pid = int(parent_id) if (parent_id and parent_id.strip().isdigit()) else None

    if node_id and node_id.strip().isdigit():
        try:
            service.update_hierarchy_node(
                node_id=int(node_id),
                name=name,
                code=code,
                parent_id=pid,
            )
        except ValueError as exc:
            return _redirect(f"/configuracao?tab=hierarquias&tree={quote(target_tree)}", err=str(exc))
        msg = f"Item '{name}' atualizado na hierarquia."
    else:
        service.create_hierarchy_node(
            tree_name=target_tree,
            name=name,
            code=code,
            parent_id=pid,
        )
        msg = f"Item '{name}' adicionado em '{target_tree}'."

    return _redirect(f"/configuracao?tab=hierarquias&tree={quote(target_tree)}", msg=msg)


@router.post("/hierarquias/lote")
async def cadastrar_varios_crs(request: Request):
    """Vários CRs de uma vez (colar do Excel: código e nome). Os que já existem são mantidos."""
    form = await request.form()
    tree = str(form.get("tree_name") or "Centros de Custo (CR)").strip()
    codes = [str(v).strip().upper() for v in form.getlist("row__code")]
    names = [" ".join(str(v).split()) for v in form.getlist("row__name")]
    existing = {str(n.get("code") or "").strip().upper() for n in service.list_hierarchy_trees().get(tree, [])}
    created, skipped = 0, []
    for code, name in zip(codes, names):
        if not code and not name:
            continue
        if not name:
            skipped.append(f"{code} (sem nome)")
            continue
        if code and code in existing:
            skipped.append(f"{code} (já existe)")
            continue
        service.create_hierarchy_node(tree_name=tree, name=name, code=code, parent_id=None)
        existing.add(code)
        created += 1
    url = f"/configuracao?tab=hierarquias&tree={quote(tree)}"
    if skipped:
        return _redirect(url, msg=f"{created} CR(s) cadastrado(s).", err="Não cadastrados: " + ", ".join(skipped))
    return _redirect(url, msg=f"{created} CR(s) cadastrado(s).")


@router.post("/hierarquias/{node_id}/excluir")
def excluir_no_hierarquia(node_id: int, tree_name: str = Form("Localização / Setor")):
    try:
        service.delete_hierarchy_node(node_id)
    except ValueError as exc:
        return _redirect(f"/configuracao?tab=hierarquias&tree={quote(tree_name)}", err=str(exc))
    return _redirect(
        f"/configuracao?tab=hierarquias&tree={quote(tree_name)}",
        msg="Item (e seus subitens) removido da hierarquia.",
    )


@router.post("/hierarquias/reordenar")
def reordenar_nos_hierarquia(payload: ReorderPayload):
    if payload.ordered_ids:
        service.reorder_hierarchy_nodes(payload.ordered_ids)
    return JSONResponse({"ok": True})


# =====================================================================
# CONFIGURAÇÕES GERAIS (Equipe, Título e Pasta Local)
# =====================================================================
@router.post("/geral/salvar")
def salvar_configuracoes_gerais(
    system_title: str = Form(...),
    team_members_raw: str = Form(...),
    items_per_page: int = Form(25),
    data_dir: str = Form("./dados"),
):
    service.update_general_settings(
        system_title=system_title,
        team_members_raw=team_members_raw,
        items_per_page=items_per_page,
        data_dir=data_dir,
    )
    return _redirect("/configuracao?tab=geral", msg="Configurações gerais e equipe atualizadas com sucesso!")
