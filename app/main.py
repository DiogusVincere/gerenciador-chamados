import base64
import binascii
import hmac
import os
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config_loader import ensure_data_directories
from app.database import init_db
from app.modules.configuracao import service as config_service
from app.modules.configuracao.routes import router as configuracao_router
from app.modules.ativos.routes import router as ativos_router
from app.modules.modelos_chamado.routes import router as modelos_router
from app.modules.chamados.routes import router as chamados_router
from app.modules.armazenamento.routes import router as armazenamento_router

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES_DIR = APP_DIR / "templates"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_data_directories()
    init_db()
    yield


app = FastAPI(
    title="Suporte TI — Telefonia & Internet",
    description="Guia de Chamados Modular e Controle de Ativos Local",
    version="1.0.0",
    lifespan=lifespan,
)

@app.middleware("http")
async def protect_access(request: Request, call_next):
    password = os.environ.get("SUPORTE_TI_PASSWORD")
    if password:
        scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
        try:
            credentials = base64.b64decode(encoded, validate=True) if scheme.lower() == "basic" else b""
        except (ValueError, binascii.Error):
            credentials = b""
        if not hmac.compare_digest(credentials, f"equipe:{password}".encode("utf-8")):
            return PlainTextResponse(
                "Informe as credenciais de acesso da equipe.",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Suporte TI", charset="UTF-8"'},
            )
    else:
        try:
            is_local = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            is_local = False
        if not is_local:
            return PlainTextResponse(
                "Acesso pela rede desativado. Configure a senha no servidor.", status_code=403,
            )

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site" or (
            origin and origin != f"{request.url.scheme}://{request.url.netloc}"
        ):
            return PlainTextResponse("Requisição de outra origem bloqueada.", status_code=403)
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
from app.filters import registrar as _registrar_filtros  # noqa: E402

_registrar_filtros(templates)

# Registro dos módulos
app.include_router(configuracao_router)
app.include_router(ativos_router)
app.include_router(modelos_router)
app.include_router(chamados_router)
app.include_router(armazenamento_router)


@app.get("/buscar", response_class=HTMLResponse)
def busca_geral(request: Request, q: str = "", em: str = "tudo"):
    """Uma caixa só: acha pessoa, item, linha ou chamado e mostra o que está ligado a cada um."""
    from app.modules.chamados import routes as chamados_routes
    from app.modules.chamados import service as chamados_service

    return chamados_routes.templates.TemplateResponse(
        request, "busca.html",
        chamados_routes._base_context(request, q=q, em=em, scopes=chamados_service.SEARCH_SCOPES,
                                      results=chamados_service.search_everything(q, em), active_nav=""),
    )


@app.get("/")
def pagina_inicial(request: Request):
    """A tela inicial é a lista de chamados: é onde o técnico trabalha no dia a dia."""
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/chamados{query}", status_code=303)
