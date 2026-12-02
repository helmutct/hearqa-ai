"""A fila sai de uma playlist que uma PESSOA montou.

Três chamadas, e cada uma responde o que a anterior não sabe:

    search.list type=playlist   o que alguém juntou sob este pedido   (1 busca)
    playlistItems.list          quais vídeos estão nessas listas      (1 unidade)
    videos.list                 duração, título real, e quem ainda vive

Só a primeira sai do balde escasso (100 buscas/dia para o produto inteiro); as
outras saem do balde de 10.000. O motor gastava 4 buscas por estação — são ~97
estações/dia em vez de ~24.

MEDIDO contra a API real, 6 cenas, uma busca cada (`decisoes-medidas §4.47`):

    anos 80 95 tocáveis · classic rock 92 · fado 90 · forró 70 · sertanejo 50
    enka 7 (de 100 itens — as outras 93 eram compilação)

Todas distintas. Uma lista montada por humano não tem nove uploads da mesma
canção, que era o defeito que o motor não resolvia.

⚠️ OS LIMITES DA FONTE, medidos e aceitos:

    o mix `RD…`         gerado pelo YouTube, não montado por pessoa — e podre:
                        o mesmo cantor albanês em forró, classic rock e fado
    a compilação        onde a cena é mal catalogada (enka), só a duração a
                        separa de uma faixa
    o pedido longo      "musica pra dormir" é legitimamente longo, e o corte
                        de duração come a resposta (§4.47-bis)
    o vídeo apagado     `playlistItems` o devolve como item normal
"""

from __future__ import annotations

import asyncio

import httpx

from hearqa_ai.home.discovery.e_musica import e_faixa_tocavel
from hearqa_ai.home.providers import youtube
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Duas playlists: uma lista curta não enche as 20 vagas, e a terceira não traz
#: canção nova o bastante para pagar a chamada.
PLAYLISTS_POR_PEDIDO = 2

#: 50 é o teto da API por chamada, e `playlistItems` cobra por página, não por
#: item — pedir menos não economiza nada.
ITENS_POR_PLAYLIST = 50


def _e_mix_automatico(playlist_id: str) -> bool:
    """`RD…` é mix gerado pelo YouTube, não lista de pessoa.

    É o prefixo que a própria API define, como `UC…`/`UU…` em
    `uploads_playlist_id` — estrutura, não lista de cenas. Medido: 1 de 14
    pedidos devolveu um, e descartá-lo não encurtou a fila.
    """
    return (playlist_id or "").startswith("RD")


async def busca_playlists(pedido: str, *, interactive: bool = True) -> list[str]:
    """Ids das playlists para `pedido` — **a única chamada que gasta busca**."""
    pedido = (pedido or "").strip()
    chave = youtube._api_key()
    if not pedido or not chave or youtube.is_quota_tripped():
        return []

    from hearqa_ai.home.providers.youtube_budget import try_spend

    if not await try_spend(interactive=interactive):
        log.warning("playlist_sem_orcamento")
        return []

    try:
        async with httpx.AsyncClient(timeout=8.0) as cliente:
            r = await cliente.get(
                f"{youtube.API_BASE}/search",
                params={"key": chave, "q": pedido, "type": "playlist",
                        "part": "snippet",
                        "maxResults": str(PLAYLISTS_POR_PEDIDO)},
            )
            r.raise_for_status()
            itens = r.json().get("items", [])
    except httpx.HTTPError as exc:
        youtube.note_quota_error(exc)
        log.warning("playlist_busca_falhou", erro=str(exc)[:120])
        return []

    ids = [
        pid
        for it in itens
        if (pid := ((it.get("id") or {}).get("playlistId") or "").strip())
        and not _e_mix_automatico(pid)
    ]
    log.info("playlist_busca_ok", pedido=pedido[:40], achou=len(ids))
    return ids


async def itens_da_playlist(playlist_id: str) -> list[str]:
    """Ids de vídeo de uma playlist — 1 unidade por 50, do balde de 10.000.

    ⚠️ IRMÃ: `youtube.list_channel_uploads` faz o mesmo `playlistItems`. Ela
    DERIVA a playlist de um canal e pagina, porque colhe um canal inteiro; esta
    recebe a lista pronta e lê uma página, que é o que uma estação precisa.
    """
    playlist_id = (playlist_id or "").strip()
    chave = youtube._api_key()
    if not playlist_id or not chave or youtube.is_quota_tripped():
        return []
    try:
        async with httpx.AsyncClient(timeout=8.0) as cliente:
            r = await cliente.get(
                f"{youtube.API_BASE}/playlistItems",
                params={"key": chave, "playlistId": playlist_id,
                        "part": "contentDetails",
                        "maxResults": str(ITENS_POR_PLAYLIST)},
            )
            r.raise_for_status()
            corpo = r.json()
    except httpx.HTTPError as exc:
        youtube.note_quota_error(exc)
        log.warning("playlist_itens_falhou", lista=playlist_id[:30],
                    erro=str(exc)[:120])
        return []

    return [
        vid
        for it in corpo.get("items", [])
        if (vid := ((it.get("contentDetails") or {}).get("videoId") or "").strip())
    ]


async def fila_do_pedido(
    pedido: str, *, interactive: bool = True,
) -> list[dict[str, object]]:
    """A fila: `[{videoId, title, channelTitle, durationSeconds}]`.

    Nunca levanta: fila vazia é "nada a relatar".
    """
    listas = await busca_playlists(pedido, interactive=interactive)
    if not listas:
        return []

    paginas = await asyncio.gather(
        *(itens_da_playlist(pid) for pid in listas),
        return_exceptions=True,
    )

    vistos: set[str] = set()
    ids: list[str] = []
    for pagina in paginas:
        # ⚠️ UMA LISTA QUE CAI NÃO LEVA A OUTRA — é a razão do
        # `return_exceptions=True`, e sem este `continue` um erro de rede numa
        # playlist descarta a outra, que respondeu.
        if isinstance(pagina, BaseException):
            log.warning("playlist_pagina_falhou", erro=str(pagina)[:120])
            continue
        for vid in pagina:
            if vid not in vistos:
                vistos.add(vid)
                ids.append(vid)

    fatos: dict[str, dict] = {}
    for i in range(0, len(ids), 50):  # `videos.list` lê 50 por unidade
        fatos.update(await youtube.enrich_videos(ids[i:i + 50]))

    fila: list[dict[str, object]] = []
    for vid in ids:
        f = fatos.get(vid)
        # Ausente aqui é "não existe mais": `videos.list` não devolve vídeo
        # apagado, e um id que ele não devolve não toca no iframe.
        if not f:
            continue
        if not e_faixa_tocavel(
            is_live=False, duration_seconds=f.get("durationSeconds"),
        ):
            continue
        fila.append({
            "videoId": vid,
            "title": str(f.get("title") or ""),
            "channelTitle": str(f.get("channelTitle") or ""),
            "durationSeconds": f.get("durationSeconds"),
            # ⚠️ A CAPA VEM DE GRAÇA, no mesmo `snippet` que já pagamos. Sem
            # ela o app desenha um quadrado de cor gerado do id — e o `Artwork`
            # do cliente já esperava este campo há tempo.
            "artwork": str(f.get("artwork") or ""),
        })

    log.info("playlist_fila", pedido=pedido[:40], listas=len(listas),
             itens=len(ids), tocaveis=len(fila))
    return fila


__all__ = ["busca_playlists", "fila_do_pedido", "itens_da_playlist"]
