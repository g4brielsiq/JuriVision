"""
Configuração global da suíte de testes automatizados (Pytest) — JuriVision.
Garante isolamento completo do banco de dados de testes em um arquivo SQLite temporário
por sessão (`tmp_path_factory`), preservando intacto o banco local `jurivision_local.sqlite3`
e evitando chamadas reais à API do Gemini durante a execução da suíte.
"""
from dataclasses import replace
import pytest
from sqlalchemy import create_engine

import app.core.ai_gateway as gateway_mod
import app.core.config as config_mod
import app.core.database as db_mod
from app.core.rate_limit import reset_rate_limits
import app.main as main_mod
from app.core.database import Base, SessionLocal
from app.core.seed import seed_initial_data


@pytest.fixture(scope="session", autouse=True)
def isolated_test_database(tmp_path_factory: pytest.TempPathFactory):
    """
    Redireciona `engine` e `SessionLocal` para um SQLite temporário isolado durante
    toda a execução do pytest, evitando poluir `jurivision_local.sqlite3`.
    """
    safe_settings = replace(
        config_mod.settings,
        APP_ENV="development",
        AI_PROVIDER="local",
        GEMINI_API_KEY="",
        DEMO_INVITE_CODE="",
        DEMO_REQUIRE_AUTH_FOR_READ=False,
        RATE_LIMIT_ENABLED=False,
        ALLOW_QUERY_TOKEN=False,
        ALLOW_EXTERNAL_OCR_PII=False,
        REQUIRE_PERSISTENT_DB=False,
        ADMIN_EMAILS="advogado@escritorio.com,apresentador@jurivision.demo",
    )
    for mod in (config_mod, gateway_mod, main_mod):
        setattr(mod, "settings", safe_settings)

    import app.core.security as sec_mod
    import app.routers.auth as auth_mod
    import app.routers.processos as proc_mod

    for mod in (sec_mod, auth_mod, proc_mod):
        setattr(mod, "settings", safe_settings)

    db_dir = tmp_path_factory.mktemp("jurivision_test_db")
    db_file = db_dir / "test_jurivision.sqlite3"
    test_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    original_db_engine = db_mod.engine
    original_main_engine = main_mod.engine

    db_mod.engine = test_engine
    main_mod.engine = test_engine
    SessionLocal.configure(bind=test_engine)

    Base.metadata.create_all(bind=test_engine)
    with SessionLocal() as db:
        seed_initial_data(db)

    yield test_engine

    test_engine.dispose()
    db_mod.engine = original_db_engine
    main_mod.engine = original_main_engine
    SessionLocal.configure(bind=original_db_engine)


@pytest.fixture(autouse=True)
def _clean_rate_limits():
    reset_rate_limits()
    gateway_mod.GeminiAIAdapter.clear_cache()
    yield
    reset_rate_limits()
    gateway_mod.GeminiAIAdapter.clear_cache()
