"""
Ponto de entrada da API Core & Gateway REST (FastAPI) — JuriVision.
Rastreabilidade:
- ARCHITECTURE.md: Seções 3, 6 e 8; ADR-001, ADR-002 e ADR-003
- MODELING.md: RF-01 a RF-09, RNF-01 a RNF-08
"""
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text

from app.core.config import settings
from app.core.database import Base, SessionLocal, check_db_connection, engine
from app.core.saneamento_acervo import sanear_acervo
from app.core.seed import seed_initial_data
from app.routers import auth, dashboard, processos, relatorios

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("jurivision.main")


def _ensure_usuario_freemium_columns() -> None:
    """Garante colunas do modelo Freemium em bancos SQLite/PostgreSQL já inicializados."""
    inspector = inspect(engine)
    if "usuarios" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("usuarios")}
    statements: list[str] = []
    if "plano" not in cols:
        statements.append("ALTER TABLE usuarios ADD COLUMN plano VARCHAR(20) NOT NULL DEFAULT 'FREE'")
    if "analises_realizadas" not in cols:
        statements.append("ALTER TABLE usuarios ADD COLUMN analises_realizadas INTEGER NOT NULL DEFAULT 0")
    if statements:
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))


def init_db_and_seed(seed_demo: bool = False) -> None:
    """Garante criação de tabelas relacionais, migração incremental e, só se pedido, a carga fictícia de demonstração."""
    Base.metadata.create_all(bind=engine)
    _ensure_usuario_freemium_columns()
    with SessionLocal() as db:
        sanear_acervo(db)
    if seed_demo:
        with SessionLocal() as db:
            seed_initial_data(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Inicializando JuriVision API Core (%s, env=%s)...", settings.APP_VERSION, settings.APP_ENV)
    settings.validate_runtime_security()
    init_db_and_seed(seed_demo=settings.SEED_DEMO_DATA)
    yield
    logger.info("Encerrando JuriVision API Core.")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "API Gateway e serviços de negócio da Plataforma Analítica e Preditiva JuriVision "
        "(Equipe Epsilon - UFAL). Implementa isolamento de IA via Port & Adapter (ADR-002) "
        "e barreira determinística local LGPD (RN-01)."
    ),
    docs_url="/docs" if settings.ENABLE_SWAGGER_DOCS else None,
    redoc_url="/redoc" if settings.ENABLE_SWAGGER_DOCS else None,
    openapi_url="/openapi.json" if settings.ENABLE_SWAGGER_DOCS else None,
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


# Interoperabilidade restrita por variável de ambiente (CORS_ALLOWED_ORIGINS / CORS_ALLOW_ORIGIN_REGEX)
_cors_kwargs = {
    "allow_origins": settings.cors_origins_list,
    "allow_credentials": True,
    "allow_methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    "allow_headers": ["Authorization", "Content-Type"],
}
if settings.CORS_ALLOW_ORIGIN_REGEX:
    _cors_kwargs["allow_origin_regex"] = settings.CORS_ALLOW_ORIGIN_REGEX
app.add_middleware(CORSMiddleware, **_cors_kwargs)

# Registro dos Routers Oficiais (Seção 8 de ARCHITECTURE.md)
app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(processos.router)
app.include_router(relatorios.router)


@app.exception_handler(RequestValidationError)
async def handle_request_validation(request: Request, exc: RequestValidationError):
    if request.scope.get("endpoint") in (auth.register_advogado, auth.login_advogado, auth.acesso_rapido_demonstracao):
        # Os erros do Pydantic podem incluir a senha, código de convite ou corpo original.
        errors = [
            {key: error[key] for key in ("loc", "msg", "type")}
            for error in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": errors})
    return await request_validation_exception_handler(request, exc)


@app.get("/health", tags=["Healthcheck"])
def health_check(db: bool = False):
    """Endpoint de verificação de integridade operacional, aquecimento de banco (?db=1) e provedor de IA."""
    payload = {
        "status": "ok",
        "service": "backend",
        "system": "JuriVision",
        "ai_provider_configured": settings.AI_PROVIDER,
    }
    if db:
        db_ok, dialect = check_db_connection()
        payload["database"] = {"ok": db_ok, "dialect": dialect}
        if not db_ok:
            payload["status"] = "degraded"
            return JSONResponse(status_code=503, content=payload)
    return payload


_DIST_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if settings.SERVE_FRONTEND_STATIC and _DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(_DIST_DIR), html=True), name="frontend_static")
