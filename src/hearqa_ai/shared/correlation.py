"""Per-request correlation ID middleware.

Why
===

Two observability streams need the SAME correlation ID for any given
request so events from both can be joined post-hoc:

1. The E1 canonical telemetry event (``ai_call_complete``, CloudWatch).
2. The autoheal SNS event (published on 5xx via ``shared/errors.py``,
   consumed by the autoheal daemon to fingerprint + propose fixes).

Before this middleware: the autoheal handler read ``x-correlation-id``
from request headers (defaulting to empty string when absent — which
is most calls today, since the frontend doesn't set the header). The
telemetry generated a fresh UUID per call. The two events on the same
failing request had DIFFERENT IDs and couldn't be joined.

After this middleware: every request has exactly one ``correlation_id``
on ``request.state``. Both observability streams read from the same
source. The middleware accepts an inbound ``x-correlation-id`` header
when present (cross-service tracing from upstream) and generates a
fresh UUID16 otherwise.

The middleware also echoes the correlation ID back in the
``x-correlation-id`` response header so the caller (frontend, gateway,
log-streaming SSE client) can correlate its own client-side telemetry.
"""

from __future__ import annotations

import uuid

import structlog

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp


def _make_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


def get_correlation_id(request: Request) -> str:
    """Return the request's correlation ID.

    Set by ``CorrelationIDMiddleware`` on every request. Falls back to
    a fresh UUID if the middleware wasn't installed (only happens in
    direct unit tests of handler functions; production wiring always
    has the middleware in the stack)."""
    cid = getattr(request.state, "correlation_id", None)
    if not cid:
        cid = _make_correlation_id()
    return str(cid)


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """Ensure every request has exactly one ``correlation_id``.

    Order of precedence:
      1. Inbound ``x-correlation-id`` header (cross-service tracing).
      2. Fresh UUID16 generated server-side.

    The chosen value is:
      * Stored on ``request.state.correlation_id``.
      * Echoed in the response's ``x-correlation-id`` header.

    The middleware fires for every route, including OPTIONS preflight
    and health checks — keeping the dimension uniform across the wire."""

    async def dispatch(
        self,
        request: Request,
        call_next,
    ) -> Response:
        incoming = request.headers.get("x-correlation-id") or ""
        cid = incoming.strip() or _make_correlation_id()
        request.state.correlation_id = cid
        # ⚠️ NO CONTEXTO, E AQUI — não em cada rota.
        #
        # `merge_contextvars` é o PRIMEIRO processador (`logging_config.py:60`),
        # então o que se liga aqui aparece em TODA linha de log de dentro da
        # requisição — inclusive fundo de `radio.py`, `search.py` e
        # `station_pool.py` — sem tocar em nenhum desses arquivos.
        #
        # O DEFEITO QUE ISTO CONSERTA, medido no log de produção: 38
        # `radio_batch_built` para 8 `home_radio_request` na mesma janela do
        # mesmo usuário. Os eventos não se pareiam, e um diagnóstico só
        # conseguia agrupar por `user_sub` + janela de tempo — dois toques
        # seguidos se misturam, e o `frevo` custou uma hora de dedução por
        # causa disso.
        #
        # ⚠️ COMO CONTEXT MANAGER, não `bind_contextvars` solto: uma ligação
        # sem desfazer vaza para a próxima requisição que reusar a mesma task
        # do event loop. `shared/auth.py:350` liga sem desfazer, e esse
        # precedente não deve ser estendido às cegas.
        with structlog.contextvars.bound_contextvars(correlation_id=cid):
            response = await call_next(request)
        response.headers["x-correlation-id"] = cid
        # Every response here is a per-user, dynamic API payload — never something
        # a browser (or any shared cache) should store. CloudFront already uses
        # CachingDisabled; this stops the BROWSER from holding stale authed
        # responses (e.g. a movie list not refreshing after a change). setdefault
        # so an endpoint that deliberately sets its own Cache-Control still wins.
        response.headers.setdefault("Cache-Control", "no-store")
        return response


def install_correlation_middleware(app: FastAPI | ASGIApp) -> None:
    """Register ``CorrelationIDMiddleware`` on the FastAPI app.

    Call once, from ``main.py``, alongside the other middleware
    registrations. Idempotent only by convention — Starlette will
    append the middleware again if called twice."""
    # FastAPI's add_middleware signature accepts the middleware class
    # + kwargs. No kwargs needed here.
    app.add_middleware(CorrelationIDMiddleware)  # type: ignore[union-attr]


__all__ = [
    "CorrelationIDMiddleware",
    "get_correlation_id",
    "install_correlation_middleware",
]
