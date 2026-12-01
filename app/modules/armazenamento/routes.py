from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from app.modules.armazenamento import service
from app.modules.ativos import service as ativos_service
from app.modules.configuracao import service as config_service
from app.modules.modelos_chamado import service as modelos_service

router = APIRouter(prefix="/armazenamento", tags=["Armazenamento & Rede"])
TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
from fastapi.templating import Jinja2Templates
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)


def _context(request: Request, **extra):
    settings = config_service.get_all_settings()
    technician = request.cookies.get("current_technician")
    if not technician or technician not in settings["team_members"]:
        technician = settings["team_members"][0] if settings["team_members"] else "Paulo"
    context = {
        "request": request,
        "settings": settings,
        "current_technician": technician,
        "active_nav": "armazenamento",
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
    }
    context.update(extra)
    return context


def _redirect(msg: str = "", err: str = "") -> RedirectResponse:
    url = "/armazenamento"
    if msg:
        url += "?msg=" + quote(msg)
    elif err:
        url += "?err=" + quote(err)
    return RedirectResponse(url=url, status_code=303)


@router.get("", response_class=HTMLResponse)
def armazenamento_index(request: Request, q_asset: str = "", page_asset: int = 1):
    network = service.get_local_network_info()
    assets_data = ativos_service.list_assets(page=page_asset, per_page=50, search=q_asset)
    return templates.TemplateResponse(
        request,
        "armazenamento/index.html",
        _context(
            request,
            network=network,
            backups=service.list_backups(),
            layouts=modelos_service.list_ticket_templates(),
            entity_types=config_service.list_entity_types(),
            assets_list=assets_data["items"],
            assets_result=assets_data,
            q_asset=q_asset,
        ),
    )


@router.get("/layouts/exportar")
def exportar_layouts(template_id: Optional[int] = None):
    result = service.export_layouts(template_id)
    return Response(
        content=result["content"],
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={result['filename']}"},
    )


@router.post("/layouts/importar")
async def importar_layouts(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".json"):
        return _redirect(err="Envie um arquivo JSON.")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        return _redirect(err="Arquivo JSON maior que 20 MB.")
    try:
        result = service.import_layouts(content)
        return _redirect(msg=f"Importados {result['template_count']} layout(s) e {result['type_count']} tipo(s).")
    except ValueError as exc:
        return _redirect(err=str(exc))
    except Exception:
        return _redirect(err="Não foi possível importar o JSON.")


@router.get("/exportar/ativos.xlsx")
def exportar_ativos_xlsx():
    content = service.export_assets_xlsx()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=ativos.xlsx"},
    )


@router.get("/exportar/movimentacoes.xlsx")
def exportar_movimentacoes_xlsx():
    content = service.export_movements_xlsx()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=movimentacoes.xlsx"},
    )


@router.get("/exportar/chamados.xlsx")
def exportar_chamados_xlsx():
    content = service.export_tickets_xlsx()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=chamados.xlsx"},
    )


@router.get("/exportar/{table}.csv")
def exportar_csv(table: str):
    try:
        content = service.export_table_csv(table)
        names = {"assets": "ativos", "asset_movements": "movimentacoes", "tickets": "chamados"}
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={names[table]}.csv"},
        )
    except ValueError as exc:
        return _redirect(err=str(exc))


@router.post("/backup/criar")
def criar_backup():
    try:
        result = service.create_backup()
        return _redirect(msg=f"Backup criado: {result['filename']}")
    except ValueError as exc:
        return _redirect(err=str(exc))
    except Exception:
        return _redirect(err="Não foi possível criar o backup.")


@router.get("/backup/{filename}/download")
def baixar_backup(filename: str):
    path = service.get_backup_path(filename)
    if not path:
        return _redirect(err="Backup não encontrado.")
    mime = "application/zip" if path.suffix == ".zip" else "application/vnd.sqlite3"
    return FileResponse(path, filename=filename, media_type=mime)


@router.post("/qr/gerar")
async def gerar_qr(request: Request):
    form = await request.form()
    raw_ids = []
    for value in form.getlist("asset_ids"):
        raw_ids.extend(str(value).split(","))
    ids = [int(value.strip()) for value in raw_ids if value.strip().isdigit()]
    try:
        result = service.generate_assets_qr(ids)
        return templates.TemplateResponse(
            request,
            "armazenamento/qr.html",
            _context(request, assets=result["assets"]),
        )
    except ValueError as exc:
        return _redirect(err=str(exc))


@router.get("/rede/qr")
def qr_rede():
    network = service.get_local_network_info()
    if not network["enabled"]:
        raise HTTPException(status_code=404, detail="Acesso pela rede desativado.")
    return Response(service.network_qr_png(network["url"]), media_type="image/png")
