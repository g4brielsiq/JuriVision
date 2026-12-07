"""
Configuração centralizada da API Core (JuriVision).
Rastreabilidade:
- EAP: 1.3.1 Armazenamento / 1.3.2 API REST
- Requisitos: RNF-06 (Segurança), RNF-07 (Modularidade), RNF-08 (Portabilidade)
"""
from dataclasses import dataclass
import os
import secrets
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from dotenv import load_dotenv

load_dotenv()

_DEFAULT_INSECURE_JWT = "change_me_jwt_secret_local_jurivision_2026"
_EPHEMERAL_DEV_JWT_SECRET = secrets.token_urlsafe(48)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    """Parâmetros de configuração carregados do ambiente com valores seguros de desenvolvimento."""

    APP_NAME: str = "JuriVision - API Core"
    APP_VERSION: str = "1.0.0"
    APP_ENV: str = os.getenv("APP_ENV", "development").strip().lower()

    # Banco de Dados Relacional (ADR-003)
    POSTGRES_USER: str = os.getenv("POSTGRES_USER", "jurimetria_dev")
    POSTGRES_PASSWORD: str = os.getenv("POSTGRES_PASSWORD", "change_me_locally")
    POSTGRES_HOST: str = os.getenv("POSTGRES_HOST", "postgres")
    POSTGRES_PORT: str = os.getenv("POSTGRES_PORT", "5432")
    POSTGRES_DB: str = os.getenv("POSTGRES_DB", "jurimetria")
    DATABASE_URL_OVERRIDE: str = os.getenv("DATABASE_URL", "").strip()
    REQUIRE_PERSISTENT_DB: bool = _env_bool("REQUIRE_PERSISTENT_DB", False)

    # Segurança e Autenticação JWT (RF-01 / ISO 27001)
    JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY", "").strip() or _EPHEMERAL_DEV_JWT_SECRET
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRATION_MINUTES: int = int(os.getenv("JWT_EXPIRATION_MINUTES", "240"))
    ALLOW_QUERY_TOKEN: bool = _env_bool("ALLOW_QUERY_TOKEN", False)

    # Controle de Acesso da Demo & Rate Limiting
    DEMO_REQUIRE_AUTH_FOR_READ: bool = _env_bool("DEMO_REQUIRE_AUTH_FOR_READ", False)
    DEMO_INVITE_CODE: str = os.getenv("DEMO_INVITE_CODE", "").strip()
    MAX_DEMO_GUEST_ACCOUNTS: int = int(os.getenv("MAX_DEMO_GUEST_ACCOUNTS", "40"))
    DEMO_ALLOW_PRO_TOGGLE: bool = _env_bool("DEMO_ALLOW_PRO_TOGGLE", True)
    PRO_HOURLY_AI_LIMIT: int = int(os.getenv("PRO_HOURLY_AI_LIMIT", "25"))
    ADMIN_EMAILS: str = os.getenv("ADMIN_EMAILS", "apresentador@jurivision.demo")
    RATE_LIMIT_ENABLED: bool = _env_bool("RATE_LIMIT_ENABLED", True)

    # CORS, Docs e Limites de Payload
    CORS_ALLOWED_ORIGINS: str = os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000",
    )
    CORS_ALLOW_ORIGIN_REGEX: str = os.getenv("CORS_ALLOW_ORIGIN_REGEX", "").strip()
    ENABLE_SWAGGER_DOCS: bool = _env_bool("ENABLE_SWAGGER_DOCS", True)
    MAX_PDF_SIZE_MB: int = int(os.getenv("MAX_PDF_SIZE_MB", "15"))
    MAX_CSV_ROWS: int = int(os.getenv("MAX_CSV_ROWS", "200"))

    # Isolamento do Motor de IA (ADR-001 / ADR-002)
    AI_ENGINE_URL: str = os.getenv("AI_ENGINE_URL", "http://ai_engine:8001")
    AI_ENGINE_TIMEOUT_SECONDS: float = float(os.getenv("AI_ENGINE_TIMEOUT_SECONDS", "2.5"))
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "local")
    ALLOW_EXTERNAL_OCR_PII: bool = _env_bool("ALLOW_EXTERNAL_OCR_PII", False)

    # Integração Opcional com Google AI Studio (Gemini Free Tier)
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    GEMINI_TIMEOUT_SECONDS: float = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "25.0"))

    # Integração Híbrida com a API Pública do DataJud (CNJ)
    # Chave pública vigente: https://datajud-wiki.cnj.jus.br/api-publica/acesso (o CNJ pode trocá-la a qualquer momento).
    DATAJUD_API_KEY: str = os.getenv("DATAJUD_API_KEY", "cDZHYzlZa0JadVREZDJCendQbXY6SkJlTzNjLV9TRENyQk1RdnFKZGRQdw==")
    DATAJUD_BASE_URL: str = os.getenv("DATAJUD_BASE_URL", "https://api-publica.datajud.cnj.jus.br")
    DATAJUD_TIMEOUT_SECONDS: float = float(os.getenv("DATAJUD_TIMEOUT_SECONDS", "18.0"))
    DATAJUD_DEFAULT_ALIAS: str = os.getenv("DATAJUD_DEFAULT_ALIAS", "api_publica_tjal")

    # Modelo de negócio freemium (FREE / PRO) e deploy em nuvem
    FREE_PLAN_PDF_LIMIT: int = int(os.getenv("FREE_PLAN_PDF_LIMIT", "3"))
    SERVE_FRONTEND_STATIC: bool = _env_bool("SERVE_FRONTEND_STATIC", False)
    # Dados fictícios de demonstração são opt-in: por padrão a base inicia vazia (usuário real).
    SEED_DEMO_DATA: bool = _env_bool("SEED_DEMO_DATA", False)

    @property
    def admin_emails_set(self) -> set[str]:
        return {e.strip().lower() for e in self.ADMIN_EMAILS.split(",") if e.strip()}

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.CORS_ALLOWED_ORIGINS.split(",") if o.strip()]

    def validate_runtime_security(self) -> None:
        """Valida requisitos mínimos de segurança quando executado em produção."""
        if self.APP_ENV != "production":
            return
        raw_env_secret = os.getenv("JWT_SECRET_KEY", "").strip()
        secret_to_check = raw_env_secret or self.JWT_SECRET_KEY
        if (
            not raw_env_secret
            or len(secret_to_check) < 32
            or secret_to_check == _DEFAULT_INSECURE_JWT
        ):
            raise RuntimeError(
                "Configuração insegura em APP_ENV=production: defina JWT_SECRET_KEY forte (>= 32 caracteres)."
            )

    @property
    def postgres_url(self) -> str:
        if self.DATABASE_URL_OVERRIDE:
            url = self.DATABASE_URL_OVERRIDE
            if url.startswith("postgres://"):
                url = "postgresql+psycopg2://" + url[len("postgres://") :]
            elif url.startswith("postgresql://"):
                url = "postgresql+psycopg2://" + url[len("postgresql://") :]

            if url.startswith("postgresql+psycopg2://"):
                parsed = urlparse(url)
                host = (parsed.hostname or "").lower()
                if host not in ("localhost", "127.0.0.1", "postgres", ""):
                    qs = dict(parse_qsl(parsed.query))
                    if "sslmode" not in qs:
                        qs["sslmode"] = "require"
                        url = urlunparse(parsed._replace(query=urlencode(qs)))
            return url

        return (
            f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


settings = Settings()
