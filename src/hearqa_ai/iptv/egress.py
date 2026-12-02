"""A camada de busca das requisições à origem de um painel IPTV.

Um painel só responde ao que o usuário cadastrou: nada aqui é empacotado,
indexado ou redistribuído por este projeto.

O que esta camada faz:

  1. Busca DIRETA, com User-Agent que se identifica como HearQA.
  2. Teto de bytes (`_read_capped`), porque um painel pode devolver um M3U de
     centenas de MB e um Lambda não tem memória para isso.
  3. CLASSIFICA o resultado em três — `server`, `client`, `error` — e é essa
     classificação que decide quem busca a fonte daqui para frente.

Sobre (3), que é a razão de o módulo existir: muitos painéis ficam atrás de
Cloudflare ou de uma cerca geográfica e respondem 403/503 a IP de datacenter,
mesmo com a credencial do usuário válida e mesmo que o IP residencial dele
carregue tudo. Quando isso acontece a resposta é `client`: a fonte passa a ser
buscada pelo aparelho do próprio usuário (a TV, o telefone), que está na rede
certa. Um 401 de senha errada ou um 404 NÃO são bloqueio de borda — esses são
devolvidos na hora, com o motivo honesto.

Até 2026-12 havia um quarto passo: repetir a requisição por um proxy
residencial para furar o bloqueio. Saiu. O caminho honesto para um painel que
não fala com este servidor é o aparelho de quem assinou o painel — que é
exatamente o que `ACCESS_CLIENT` já faz.
"""

from __future__ import annotations

import httpx

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# UA padrão de toda busca a painel. Identifica-se como HearQA: nada de
# fingir ser um browser. Público porque `source_probe` usa o MESMO.
DEFAULT_UA = "Mozilla/5.0 (compatible; HearQA/1.0)"
_DEFAULT_UA = DEFAULT_UA  # nome antigo, usado dentro deste módulo

# HTTP statuses that, when served by a Cloudflare-class edge, mean the EDGE
# blocked us (bot / datacenter / geo) rather than the origin returning a real
# error. É o que distingue "o painel não responde a este servidor" de "o
# painel respondeu que não" — um 401/404 genuíno fica de fora de propósito.
_EDGE_BLOCK_STATUSES = {403, 429, 503}


def looks_blocked(
    *,
    status: int | None = None,
    headers: httpx.Headers | None = None,
) -> bool:
    """Heurística: esta resposta é um bloqueio de BORDA (bot / datacenter /
    geo) em vez de um erro real da origem? É o que produz `ACCESS_CLIENT`, ou
    seja, "só o aparelho do próprio usuário alcança este painel"."""
    if status in _EDGE_BLOCK_STATUSES and headers is not None:
        server = (headers.get("server") or "").lower()
        if "cloudflare" in server or headers.get("cf-ray") or headers.get("cf-mitigated"):
            return True
    return False


async def _open(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float | httpx.Timeout,
    follow_redirects: bool,
) -> tuple[httpx.Response, httpx.AsyncClient]:
    """Open a streaming GET. Returns (response, client); both must be closed by
    the caller. Status + headers are available before the body is read."""
    client = httpx.AsyncClient(
        timeout=timeout, follow_redirects=follow_redirects,
    )
    try:
        resp = await client.send(
            client.build_request("GET", url, headers=headers), stream=True,
        )
    except Exception:
        await client.aclose()
        raise
    return resp, client


async def open_stream(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> tuple[httpx.Response, httpx.AsyncClient]:
    """Streaming GET direto. Devolve ``(response, client)`` — quem chama TEM
    de fechar os dois (``await response.aclose(); await client.aclose()``)
    depois de consumir o corpo.

    Status e cabeçalhos ficam disponíveis antes de tocar no corpo, então um
    bloqueio é detectado sem consumir o corpo (bloqueado).
    """
    hdrs = {"User-Agent": _DEFAULT_UA, **(headers or {})}
    return await _open(
        url, headers=hdrs, timeout=timeout, follow_redirects=follow_redirects,
    )


async def _read_capped(resp: httpx.Response, max_bytes: int) -> bytes:
    """Read a streaming body with a hard byte cap (OOM guard)."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"upstream body exceeded {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def fetch_capped(
    url: str,
    max_bytes: int,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> bytes:
    """Streaming GET direto com teto rígido de bytes.

    Aborta a leitura do corpo ao passar de ``max_bytes``, para que um upstream
    malicioso ou mal configurado não estoure a memória. Levanta em status
    não-2xx."""
    resp, client = await open_stream(
        url, headers=headers, timeout=timeout,
        follow_redirects=follow_redirects, country=country,
    )
    try:
        resp.raise_for_status()
        return await _read_capped(resp, max_bytes)
    finally:
        await resp.aclose()
        await client.aclose()


class _EdgeBlocked(Exception):
    """Internal: the panel edge (Cloudflare/geo) blocked this attempt."""


# Capability of a provider panel as seen FROM the server, for source routing.
# ⚠️ Estes três valores são PERSISTIDOS na linha de meta da fonte: mudar a
# string invalida em silêncio as fontes já cadastradas.
# server = este servidor busca o catálogo, então funciona em qualquer cliente,
#          inclusive o PWA do navegador.
# client = o painel bloqueia IP de datacenter — só o aparelho do próprio
#          usuário, na rede dele (app da TV/telefone), alcança.
# error  = a genuine failure (DNS, timeout, dead host, non-edge 4xx/5xx).
ACCESS_SERVER = "server"
ACCESS_CLIENT = "client"
ACCESS_ERROR = "error"


async def fetch_classified(
    url: str,
    max_bytes: int,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> tuple[bytes | None, str]:
    """Fetch + classify panel reachability for capability detection.

    Returns ``(body, access)``:
      - ``(bytes, "server")`` — fetched OK. Body present, usable by the caller.
      - ``(None, "client")`` — the panel EDGE-BLOCKED this server; só o
        aparelho do próprio usuário, na rede dele, alcança. Body None.
      - ``(None, "error")`` — a genuine failure unrelated to edge blocking.

    This is the single signal that drives per-source routing (server-cacheable vs
    must-be-fetched-by-the-TV/phone-app).
    """
    hdrs = {"User-Agent": _DEFAULT_UA, **(headers or {})}

    async def _via() -> bytes:
        resp, client = await _open(
            url, headers=hdrs, timeout=timeout,
            follow_redirects=follow_redirects,
        )
        try:
            if looks_blocked(status=resp.status_code, headers=resp.headers):
                raise _EdgeBlocked()
            resp.raise_for_status()
            return await _read_capped(resp, max_bytes)
        finally:
            await resp.aclose()
            await client.aclose()

    try:
        return await _via(), ACCESS_SERVER
    except _EdgeBlocked:
        # Uma RESPOSTA de bloqueio de borda (403/429/503 + Cloudflare): o painel
        # existe e respondeu, só não para este servidor → o aparelho do usuário.
        return None, ACCESS_CLIENT
    except Exception as exc:
        # Falha de conexão / DNS / HTTP genuína, sem resposta de bloqueio. É
        # "error" (host morto, erro de digitação, não é um painel) — NÃO
        # "client" — porque um bloqueio real da Cloudflare responde com uma
        # página 403, não cai em silêncio.
        log.info("iptv_classify_error", host_err=type(exc).__name__)
        return None, ACCESS_ERROR


__all__ = [
    "ACCESS_CLIENT",
    "ACCESS_ERROR",
    "ACCESS_SERVER",
    "DEFAULT_UA",
    "fetch_capped",
    "fetch_classified",
    "looks_blocked",
    "open_stream",
]
