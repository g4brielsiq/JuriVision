"""
Suíte de Verificação de Segurança (AppSec), Controle de Acesso Demo e Persistência — JuriVision.
"""
from dataclasses import replace
import io
from pathlib import Path
import sys
import uuid
import zlib

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import app.core.ai_gateway as gateway_mod
import app.core.config as config_mod
import app.core.rate_limit as rl_mod
import app.core.security as sec_mod
import app.main as main_mod
from app.core.ai_gateway import ExtratorDocumental, GeminiAIAdapter
from app.core.database import Base, SessionLocal
from app.core.rate_limit import reset_rate_limits
from app.main import app, init_db_and_seed
from app.models.entities import Processo, Usuario
from app.routers import auth as auth_router
from app.routers import processos as proc_router
from app.routers.relatorios import _build_pdf_document
from manage_demo_db import backup_database, reset_guest_data, restore_database, seed_curated_demo


@pytest.fixture(scope="module")
def client() -> TestClient:
    init_db_and_seed()
    with TestClient(app) as test_client:
        yield test_client


def _cnj(seq: int) -> str:
    return f"{seq:07d}-11.2026.8.02.0001"


def _sample_pdf(cnj: str) -> bytes:
    return _build_pdf_document(
        [
            "EXCELENTISSIMO SENHOR JUIZ DA 1a VARA CIVEL DE MACEIO",
            f"Processo: {cnj}",
            "Magistrado: Dr. Rafael De Amorim",
            "Autor: Juliana Costa Lima, CPF 111.222.333-44.",
            "Reu: Companhia Aerea Linhas Brasil S.A.",
            "Cancelamento de voo internacional sem assistencia material ao passageiro.",
        ]
    )


def test_sec01_anonimo_bloqueado_401_em_todas_mutacoes(client: TestClient):
    """Visitantes sem JWT recebem HTTP 401 em qualquer escrita, upload, comparador ou sync."""
    pdf_bytes = _sample_pdf(_cnj(9001001))
    csv_bytes = (
        "numero_processo,tema,magistrado,comarca,autor,reu,texto_resumo,resultado,data_julgamento\n"
        f"{_cnj(9001002)},Dano Moral,Dr. Teste,1a Vara,Maria,Banco S.A.,Resumo valido teste,Procedente,2026-10-01\n"
    ).encode("utf-8")

    assert client.post("/api/v1/processos", json={}).status_code == 401
    assert client.put("/api/v1/processos/proc-1001", json={}).status_code == 401
    assert client.delete("/api/v1/processos/proc-1001").status_code == 401
    assert client.post("/api/v1/processos/anonimizacao/previa", json={"autor": "A"}).status_code == 401
    assert (
        client.post(
            "/api/v1/processos/upload-pdf",
            files={"file": ("p.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/processos/upload-csv",
            files={"file": ("l.csv", io.BytesIO(csv_bytes), "text/csv")},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/processos/comparar-pecas",
            files={
                "peticao_inicial": ("a.pdf", io.BytesIO(pdf_bytes), "application/pdf"),
                "contestacao": ("b.pdf", io.BytesIO(pdf_bytes), "application/pdf"),
            },
        ).status_code
        == 401
    )
    assert client.post("/api/v1/processos/datajud/sincronizar", json={"tribunal": "TJAL"}).status_code == 401
    assert client.post("/api/v1/auth/plano/upgrade", json={"plano": "PRO"}).status_code == 401

    # Visitante não recebe mais plano PRO gratuito
    plano_anon = client.get("/api/v1/auth/plano").json()
    assert plano_anon["plano"] == "FREE"
    assert plano_anon["recursos_pro_liberados"] is False


def test_sec02_leitura_fechada_com_demo_require_auth_for_read(client: TestClient, monkeypatch):
    """Com DEMO_REQUIRE_AUTH_FOR_READ=true, rotas GET de dados exigem JWT e /health segue 200."""
    monkeypatch.setattr(sec_mod, "settings", replace(sec_mod.settings, DEMO_REQUIRE_AUTH_FOR_READ=True))

    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/processos").status_code == 401
    assert client.get("/api/v1/processos/filtros").status_code == 401
    assert client.get("/api/v1/processos/proc-1001").status_code == 401
    assert client.get("/api/v1/dashboard/metricas").status_code == 401
    assert client.get("/api/v1/relatorios/processo/proc-1001/pdf").status_code == 401
    assert client.get("/api/v1/auth/plano").status_code == 401


def test_sec03_demo_access_codigo_convite_limite_convidados_e_isolamento(client: TestClient, monkeypatch):
    """
    Valida POST /api/v1/auth/demo-access:
    - Rejeita código errado ou vazio com 403
    - Provisiona convidados isolados em plano PRO com JWT válido
    - Permite dois convidados enviarem a mesma petição demo sem colisão 409
    - Bloqueia quando atinge MAX_DEMO_GUEST_ACCOUNTS
    """
    patched = replace(
        auth_router.settings,
        DEMO_INVITE_CODE="UFAL-DIREITO-2026",
        MAX_DEMO_GUEST_ACCOUNTS=2,
        APP_ENV="production",
        JWT_SECRET_KEY="chave-secreta-producao-muito-forte-para-testes-2026",
    )
    monkeypatch.setattr(auth_router, "settings", patched)
    monkeypatch.setattr(sec_mod, "settings", patched)
    monkeypatch.setattr(proc_router, "settings", patched)

    assert client.post("/api/v1/auth/demo-access", json={"codigo_convite": "ERRADO"}).status_code == 403

    r1 = client.post("/api/v1/auth/demo-access", json={"codigo_convite": "UFAL-DIREITO-2026"})
    assert r1.status_code == 200, r1.text
    t1 = r1.json()["access_token"]
    u1_id = r1.json()["usuario"]["id"]

    r2 = client.post("/api/v1/auth/demo-access", json={"codigo_convite": "UFAL-DIREITO-2026"})
    assert r2.status_code == 200, r2.text
    t2 = r2.json()["access_token"]
    u2_id = r2.json()["usuario"]["id"]

    # 3º convidado bloqueado por MAX_DEMO_GUEST_ACCOUNTS=2
    r3 = client.post("/api/v1/auth/demo-access", json={"codigo_convite": "UFAL-DIREITO-2026"})
    assert r3.status_code == 429

    # Ambos convidados têm plano PRO e podem testar a mesma petição sem colisão 409
    cnj_demo = _cnj(7778889)
    pdf_demo = _sample_pdf(cnj_demo)
    up1 = client.post(
        "/api/v1/processos/upload-pdf",
        files={"file": ("demo.pdf", io.BytesIO(pdf_demo), "application/pdf")},
        headers={"Authorization": f"Bearer {t1}"},
    )
    up2 = client.post(
        "/api/v1/processos/upload-pdf",
        files={"file": ("demo.pdf", io.BytesIO(pdf_demo), "application/pdf")},
        headers={"Authorization": f"Bearer {t2}"},
    )
    assert up1.status_code == 200, up1.text
    assert up2.status_code == 200, up2.text
    assert up1.json()["id_processo"] != up2.json()["id_processo"]

    # Convidado não pode alterar/apagar acervo curado nem datajud sync em produção
    assert (
        client.delete(
            "/api/v1/processos/proc-1001",
            headers={"Authorization": f"Bearer {t1}"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/processos/datajud/sincronizar",
            json={"tribunal": "TJAL", "limite": 1},
            headers={"Authorization": f"Bearer {t1}"},
        ).status_code
        == 403
    )

    # Limpeza
    with SessionLocal() as db:
        for pid in (up1.json()["id_processo"], up2.json()["id_processo"]):
            p = db.query(Processo).filter(Processo.id_processo == pid).first()
            if p:
                db.delete(p)
        db.flush()
        for uid in (u1_id, u2_id):
            u = db.query(Usuario).filter(Usuario.id == uid).first()
            if u:
                db.delete(u)
        db.commit()


def test_sec04_cadastro_estudantes_sem_oab_nao_colide_e_exige_convite(client: TestClient, monkeypatch):
    """Múltiplos estudantes/estagiários sem OAB se cadastram com codigo_convite sem UniqueViolation."""
    monkeypatch.setattr(
        auth_router,
        "settings",
        replace(auth_router.settings, DEMO_INVITE_CODE="CONV-2026"),
    )

    # Sem código -> 403
    sem_convite = client.post(
        "/api/v1/auth/register",
        json={
            "nome": "Estudante Sem Convite",
            "email": f"sem-{uuid.uuid4().hex[:6]}@example.com",
            "senha": "SenhaForte2026!",
            "numero_oab": "",
        },
    )
    assert sem_convite.status_code == 403

    created_ids: list[str] = []
    try:
        for idx, oab_input in enumerate(["", "Estudante", "Estagiário"]):
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "nome": f"Estudante {idx}",
                    "email": f"estudante-{idx}-{uuid.uuid4().hex[:6]}@example.com",
                    "senha": "SenhaForte2026!",
                    "numero_oab": oab_input,
                    "codigo_convite": "CONV-2026",
                },
            )
            assert reg.status_code == 201, reg.text
            assert reg.json()["oab"] == ""
            created_ids.append(reg.json()["id"])
    finally:
        with SessionLocal() as db:
            for uid in created_ids:
                u = db.query(Usuario).filter(Usuario.id == uid).first()
                if u:
                    db.delete(u)
            db.commit()


def test_sec05_rate_limit_nat_friendly_com_x_forwarded_for(client: TestClient, monkeypatch):
    """Rate limit respeita X-Forwarded-For e aplica limite por usuario_id em rotas autenticadas."""
    monkeypatch.setattr(rl_mod, "settings", replace(rl_mod.settings, RATE_LIMIT_ENABLED=True))
    reset_rate_limits()

    # Login com IP distinto via X-Forwarded-For
    headers_ip_a = {"X-Forwarded-For": "203.0.113.10, 10.0.0.1"}
    headers_ip_b = {"X-Forwarded-For": "203.0.113.20, 10.0.0.1"}

    for _ in range(15):
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "inexistente@example.com", "senha": "senhaerrada"},
            headers=headers_ip_a,
        )
        assert resp.status_code == 401

    # 16ª tentativa mesmo ip+email -> 429 com Retry-After
    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "inexistente@example.com", "senha": "senhaerrada"},
        headers=headers_ip_a,
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers

    # Outro IP atrás de outro NAT continua funcionando
    other_ip = client.post(
        "/api/v1/auth/login",
        json={"email": "inexistente@example.com", "senha": "senhaerrada"},
        headers=headers_ip_b,
    )
    assert other_ip.status_code == 401


def test_sec06_pdf_bomb_bloqueado_e_ocr_externo_pii_desativado(monkeypatch):
    """Stream zlib bomb (>5MB) é rejeitado com ValueError e OCR externo de PDF bruto fica bloqueado (RN-01)."""
    bomb_stream = zlib.compress(b"A" * (6 * 1024 * 1024))
    bomb_pdf = b"%PDF-1.4\n1 0 obj << /Filter /FlateDecode >>\nstream\n" + bomb_stream + b"\nendstream\n%%EOF"
    with pytest.raises(ValueError) as exc:
        ExtratorDocumental.extract_text_from_pdf_bytes(bomb_pdf)
    assert "5MB" in str(exc.value)

    monkeypatch.setattr(
        gateway_mod,
        "settings",
        replace(
            gateway_mod.settings,
            GEMINI_API_KEY="fake_key",
            AI_PROVIDER="gemini",
            ALLOW_EXTERNAL_OCR_PII=False,
        ),
    )
    assert ExtratorDocumental._ocr_via_gemini(b"%PDF-1.4 dummy") is None


def test_sec07_fallback_local_mantido_em_429_gemini(monkeypatch):
    """Se Gemini retornar 429, o comparador cai para motor local sem quebrar e ativa cooldown curto."""
    GeminiAIAdapter.clear_cache()

    def fake_429(_req):
        return httpx.Response(429, json={"error": {"code": 429, "message": "Quota exceeded"}})

    transporte = httpx.MockTransport(fake_429)
    http_client = httpx.Client
    monkeypatch.setattr(
        gateway_mod,
        "settings",
        replace(gateway_mod.settings, GEMINI_API_KEY="fake_key", AI_PROVIDER="gemini"),
    )
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: http_client(transport=transporte, **kwargs))

    res = GeminiAIAdapter().comparar_pecas(
        "Em 10/11/2026 houve atraso de voo.",
        "A ré confirma a data de 10/11/2026.",
    )
    assert res.motor_analise == "local"
    assert res.total_teses >= 1
    GeminiAIAdapter.clear_cache()


def test_sec08_seed_curado_idempotente_backup_restore_e_persistencia(tmp_path: Path):
    """
    Prova idempotência de seed_curated_demo (60 curados + apresentador),
    backup/restore/reset-guests e persistência após reiniciar engine SQLAlchemy.
    """
    db_file = tmp_path / "persistencia_demo.sqlite3"
    db_url = f"sqlite:///{db_file.as_posix()}"

    eng1 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session1 = sessionmaker(autocommit=False, autoflush=False, bind=eng1)
    Base.metadata.create_all(bind=eng1)

    with Session1() as db:
        res1 = seed_curated_demo(db, presenter_password="SenhaApresentadorForte2026!")
        assert res1["inseridos"] == 60
        assert res1["total_curado"] == 60

        # Segunda execução é 100% idempotente
        res2 = seed_curated_demo(db, presenter_password="SenhaApresentadorForte2026!")
        assert res2["inseridos"] == 0
        assert res2["total_curado"] == 60

        # Cria convidado e processo de convidado, depois faz backup e reset
        guest = Usuario(
            nome="Convidado Temp",
            email="convidado-abcd@jurivision.demo",
            senha_hash="x",
            numero_oab=None,
            plano="PRO",
        )
        db.add(guest)
        db.flush()
        db.add(
            Processo(
                id_processo="proc-guest-1",
                usuario_id=guest.id,
                numero_processo="0123456-78.2026.8.02.0001",
                arquivo_nome="teste.pdf",
                origem_ingestao="PDF",
                tema="Dano Moral",
                magistrado="Dr. Teste",
                comarca="1a Vara",
                autor_anonimizado="Autor ***",
                reu_anonimizado="Banco S.A.",
                resumo_nlp="Resumo teste persistencia.",
            )
        )
        db.commit()

        backup_path = tmp_path / "backup.json"
        bkp = backup_database(db, backup_path)
        assert bkp["processos"] == 61

        reset_res = reset_guest_data(db)
        assert reset_res["processos_removidos"] == 1
        assert reset_res["convidados_removidos"] == 1
    eng1.dispose()

    # Reinicia engine apontando para o mesmo arquivo -> dados persistem intactos
    eng2 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)
    with Session2() as db:
        assert db.query(Processo).filter(Processo.usuario_id.is_(None)).count() == 60
        assert db.query(Usuario).filter(Usuario.email == "apresentador@jurivision.demo").count() == 1
        rest = restore_database(db, tmp_path / "backup.json")
        assert rest["processos"] == 1
    eng2.dispose()


def test_sec09_validacao_seguranca_em_producao(monkeypatch):
    """APP_ENV=production deve recusar JWT_SECRET_KEY ausente ou insegura."""
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    prod_invalido = replace(
        config_mod.settings,
        APP_ENV="production",
        JWT_SECRET_KEY="change_me_jwt_secret_local_jurivision_2026",
    )
    with pytest.raises(RuntimeError):
        prod_invalido.validate_runtime_security()

    monkeypatch.setenv("JWT_SECRET_KEY", "segredo-producao-forte-32-caracteres-2026")
    prod_valido = replace(
        config_mod.settings,
        APP_ENV="production",
        JWT_SECRET_KEY="segredo-producao-forte-32-caracteres-2026",
    )
    prod_valido.validate_runtime_security()
