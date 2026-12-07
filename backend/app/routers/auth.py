"""
Router de Autenticação (JWT) — JuriVision.
Rastreabilidade:
- ARCHITECTURE.md: Seção 8.1 (POST /api/v1/auth/login)
- MODELING.md: RF-01 (Autenticação de Profissional do Direito), UC-01, CT-01
"""
import hmac
import secrets
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import check_rate_limit, get_client_ip
from app.core.security import (
    create_access_token,
    get_current_user_strict,
    get_read_user,
    hash_password,
    verify_password,
)
from app.models.entities import Usuario
from app.schemas.contracts import (
    DemoAccessRequest,
    LoginRequest,
    LoginResponse,
    PlanoAssinaturaStatusResponse,
    PlanoUpgradeRequest,
    RegisterRequest,
    RegisterResponse,
    UsuarioProfileSchema,
)

router = APIRouter(prefix="/api/v1/auth", tags=["Autenticação (RF-01)"])


def _validar_codigo_convite(codigo_informado: Optional[str], exigir_sempre: bool = False) -> None:
    expected = (settings.DEMO_INVITE_CODE or "").strip()
    if not expected:
        if exigir_sempre or settings.APP_ENV == "production":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cadastro e acesso de demonstração estão desabilitados no momento.",
            )
        return

    provided = (codigo_informado or "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Código de convite inválido para acesso à demonstração.",
        )


@router.post("/login", response_model=LoginResponse, status_code=status.HTTP_200_OK)
def login_advogado(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """
    Autentica o profissional do direito mediante email e senha, emitindo token JWT assinado.
    Credenciais inválidas retornam HTTP 401 Unauthorized (RF-01 / CT-01).
    """
    client_ip = get_client_ip(request)
    email_norm = payload.email.strip().lower()
    check_rate_limit("auth_login_ip_email", f"{client_ip}:{email_norm}", max_requests=15, window_seconds=300)
    check_rate_limit("auth_login_ip", client_ip, max_requests=60, window_seconds=300)

    usuario = db.query(Usuario).filter(Usuario.email == email_norm).first()
    if not usuario or not verify_password(payload.senha, usuario.senha_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciais inválidas. Verifique o e-mail e a senha informados.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    oab_val = usuario.numero_oab or ""
    token = create_access_token(
        subject=usuario.id,
        extra_claims={"nome": usuario.nome, "oab": oab_val, "email": usuario.email},
    )

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        usuario=UsuarioProfileSchema(
            id=usuario.id,
            nome=usuario.nome,
            oab=oab_val,
        ),
    )


def verificar_conflito_cadastro(db: Session, payload: RegisterRequest) -> None:
    if db.scalar(select(Usuario.id).where(Usuario.email == payload.email).limit(1)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="E-mail já cadastrado.")
    if payload.numero_oab is not None:
        # Considera inscrições armazenadas antes da normalização.
        oab_normalizada = func.upper(func.replace(Usuario.numero_oab, " ", ""))
        if db.scalar(select(Usuario.id).where(oab_normalizada == payload.numero_oab).limit(1)):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Número OAB já cadastrado.")


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register_advogado(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> RegisterResponse:
    """Cria a conta do participante (OAB opcional para estudantes/estagiários) e retorna seus dados públicos."""
    client_ip = get_client_ip(request)
    check_rate_limit("auth_register_ip", client_ip, max_requests=20, window_seconds=300)
    _validar_codigo_convite(payload.codigo_convite, exigir_sempre=False)

    verificar_conflito_cadastro(db, payload)
    novo_usuario = Usuario(
        nome=payload.nome,
        email=payload.email,
        senha_hash=hash_password(payload.senha),
        numero_oab=payload.numero_oab,
    )
    db.add(novo_usuario)
    try:
        db.flush()
        response = RegisterResponse(
            id=novo_usuario.id,
            nome=novo_usuario.nome,
            email=novo_usuario.email,
            oab=novo_usuario.numero_oab or "",
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        verificar_conflito_cadastro(db, payload)
        raise

    return response


@router.post("/demo-access", response_model=LoginResponse, status_code=status.HTTP_200_OK)
def acesso_rapido_demonstracao(
    payload: DemoAccessRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """
    Provisiona uma conta convidada real, isolada e já em plano PRO mediante código da reunião,
    devolvendo um token JWT assinado para testes ao vivo na demonstração.
    """
    client_ip = get_client_ip(request)
    check_rate_limit("auth_demo_access_ip", client_ip, max_requests=30, window_seconds=300)
    _validar_codigo_convite(payload.codigo_convite, exigir_sempre=True)

    total_convidados = (
        db.query(Usuario)
        .filter(Usuario.email.like("convidado-%@jurivision.demo"))
        .count()
    )
    if total_convidados >= settings.MAX_DEMO_GUEST_ACCOUNTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                "Limite máximo de contas convidadas simultâneas da demonstração atingido. "
                "Solicite acesso ao apresentador."
            ),
        )

    guest_uid = uuid.uuid4().hex[:8]
    guest_email = f"convidado-{guest_uid}@jurivision.demo"
    nome_convidado = (payload.nome or "").strip() or f"Convidado Demo ({guest_uid[:4].upper()})"
    convidado = Usuario(
        nome=nome_convidado,
        email=guest_email,
        senha_hash=hash_password(secrets.token_urlsafe(32)),
        numero_oab=None,
        plano="PRO",
    )
    db.add(convidado)
    db.commit()
    db.refresh(convidado)

    token = create_access_token(
        subject=convidado.id,
        extra_claims={"nome": convidado.nome, "oab": "", "email": convidado.email},
    )

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        usuario=UsuarioProfileSchema(
            id=convidado.id,
            nome=convidado.nome,
            oab="",
        ),
    )


@router.get("/me", response_model=RegisterResponse, status_code=status.HTTP_200_OK)
def obter_perfil_autenticado(current_user: Usuario = Depends(get_current_user_strict)) -> RegisterResponse:
    """Retorna os dados do advogado autenticado a partir do token Bearer JWT."""
    return RegisterResponse(
        id=current_user.id,
        nome=current_user.nome,
        email=current_user.email,
        oab=current_user.numero_oab or "",
    )


def build_plano_status(usuario: Optional[Usuario]) -> PlanoAssinaturaStatusResponse:
    """Calcula o estado da assinatura Freemium e cotas disponíveis para o usuário."""
    limite = settings.FREE_PLAN_PDF_LIMIT
    if usuario is None:
        return PlanoAssinaturaStatusResponse(
            usuario_id="anonimo",
            nome="Visitante (Não autenticado)",
            plano="FREE",
            analises_realizadas=0,
            limite_analises_free=limite,
            analises_restantes=0,
            recursos_pro_liberados=False,
            lote_csv_liberado=False,
            tese_aprofundada_liberada=False,
            exportacao_pdf_ilimitada=False,
        )

    plano = "PRO" if (usuario.plano or "FREE").upper() == "PRO" else "FREE"
    usadas = max(int(usuario.analises_realizadas or 0), 0)
    is_pro = plano == "PRO"
    restantes = 999999 if is_pro else max(0, limite - usadas)
    return PlanoAssinaturaStatusResponse(
        usuario_id=usuario.id,
        nome=usuario.nome,
        plano=plano,
        analises_realizadas=usadas,
        limite_analises_free=limite,
        analises_restantes=restantes,
        recursos_pro_liberados=is_pro,
        lote_csv_liberado=is_pro,
        tese_aprofundada_liberada=is_pro,
        exportacao_pdf_ilimitada=is_pro,
    )


@router.get("/plano", response_model=PlanoAssinaturaStatusResponse, status_code=status.HTTP_200_OK)
def obter_status_plano(
    current_user: Optional[Usuario] = Depends(get_read_user),
) -> PlanoAssinaturaStatusResponse:
    """Retorna plano ativo (FREE/PRO), cota restante e permissões do usuário atual."""
    return build_plano_status(current_user)


@router.post("/plano/upgrade", response_model=PlanoAssinaturaStatusResponse, status_code=status.HTTP_200_OK)
def atualizar_plano_assinatura(
    payload: PlanoUpgradeRequest,
    db: Session = Depends(get_db),
    current_user: Usuario = Depends(get_current_user_strict),
) -> PlanoAssinaturaStatusResponse:
    """Atualiza o plano da assinatura do advogado autenticado (FREE <-> PRO) quando permitido."""
    if not settings.DEMO_ALLOW_PRO_TOGGLE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Alteração manual de plano desabilitada neste ambiente.",
        )
    check_rate_limit("plano_upgrade_user", current_user.id, max_requests=15, window_seconds=300)
    current_user.plano = payload.plano
    db.commit()
    db.refresh(current_user)
    return build_plano_status(current_user)
