"""
Rate limiter em memória thread-safe (sliding window) compatível com proxy reverso e NAT.
"""
from collections import defaultdict, deque
import math
from threading import Lock
import time

from fastapi import HTTPException, Request, status

from app.core.config import settings

_LOCK = Lock()
_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def get_client_ip(request: Request) -> str:
    """Extrai o IP real do cliente respeitando Cloudflare Tunnel e Render (X-Forwarded-For)."""
    cf_ip = request.headers.get("CF-Connecting-IP")
    if cf_ip and cf_ip.strip():
        return cf_ip.strip()
    xff = request.headers.get("X-Forwarded-For")
    if xff and xff.strip():
        first = xff.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_rate_limit(bucket: str, key: str, max_requests: int, window_seconds: int) -> None:
    """Aplica janela deslizante por bucket+chave e lança HTTP 429 com Retry-After ao exceder."""
    if not settings.RATE_LIMIT_ENABLED or max_requests <= 0:
        return

    now = time.monotonic()
    cutoff = now - window_seconds
    full_key = f"{bucket}:{key}"

    with _LOCK:
        dq = _BUCKETS[full_key]
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= max_requests:
            retry_after = max(1, math.ceil(dq[0] + window_seconds - now))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Limite de requisições atingido temporariamente. "
                    f"Aguarde {retry_after}s e tente novamente."
                ),
                headers={"Retry-After": str(retry_after)},
            )
        dq.append(now)


def reset_rate_limits() -> None:
    """Limpa todos os contadores de rate limit (uso em suítes de teste)."""
    with _LOCK:
        _BUCKETS.clear()
