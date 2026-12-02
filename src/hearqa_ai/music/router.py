"""As duas rotas do app novo. A terceira (`/v1/voice/understand`) já existe.

Sem login: a conta existia para proteger a cota de busca, e uma busca por
estação em vez de quatro já a protege — `youtube_budget` continua no caminho.
Curtidas, histórico e listas moram no aparelho.

⚠️ A CHAVE DO YOUTUBE É A RAZÃO DE ESTAS ROTAS EXISTIREM, em vez de o navegador
falar direto com a API: uma chave no bundle é uma chave esgotada em horas.
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from hearqa_ai.logging_config import get_logger

router = APIRouter(prefix="/v1/music", tags=["music"])
log = get_logger(__name__)


class Faixa(BaseModel):
    videoId: str
    title: str = ""
    channelTitle: str = ""
    durationSeconds: int | None = None
    #: A capa do vídeo, a maior que o YouTube oferece (até 1280x720).
    #:
    #: ⚠️ CUSTO ZERO: vem no `snippet` que `enrich_videos` já pede para saber a
    #: duração. Estávamos a pagar por ela e a deitá-la fora, enquanto o app
    #: desenhava um quadrado de cor gerado do id (`decisoes-medidas §4.80`).
    #:
    #: ⚠️ E É SÓ ISTO QUE VEM DO YOUTUBE. A descrição, as tags, as contagens e
    #: os títulos decorados ficam de fora de propósito — são ruído do VÍDEO, não
    #: fatos da música. O fundador foi explícito: *"coisas piores, como nomes
    #: complexos ou descricoes que poluem nao precisa, nem interacoes como
    #: curtir de lá"*.
    artwork: str = ""


class FilaResposta(BaseModel):
    #: ⚠️ DOIS FATOS, DOIS CAMPOS: "o YouTube não achou nada" e "a cota do dia
    #: acabou" dão a mesma fila vazia, e o cliente diz coisas diferentes —
    #: "não existe" contra "volte amanhã".
    fila: list[Faixa] = Field(default_factory=list)
    #: ⚠️ A PERGUNTA É "DÁ PARA BUSCAR AGORA?", não "sobrou número no balde".
    #: MEDIDO: o contador marcava `remaining 3` enquanto toda busca voltava
    #: vazia, porque o disjuntor estava aberto depois de um 429 — e o cliente
    #: ouvia "tem orçamento" e dizia "não existe" para uma cena que existe.
    #: Um balde com saldo e a API indisponível são o MESMO vazio para quem
    #: pediu música, então quem responde é `is_unavailable()`, que já cobre o
    #: disjuntor E a chave ausente (`decisoes-medidas §4.70`).
    temOrcamento: bool = True


@router.get("/queue", response_model=FilaResposta)
async def queue(q: str = Query(..., min_length=1, max_length=200)) -> FilaResposta:
    """A fila para um pedido em texto livre, em qualquer língua. Nunca levanta."""
    from hearqa_ai.home import playlist
    from hearqa_ai.home.providers import youtube, youtube_budget

    fila = await playlist.fila_do_pedido(q, interactive=True)
    # Lido DEPOIS da busca de propósito: é a busca desta requisição que pode ter
    # gasto a última unidade ou aberto o disjuntor, e o cliente precisa do
    # estado que vale para a PRÓXIMA tentativa dele.
    #
    # ⚠️ O QUE ESTE CAMPO NÃO SEPARA, e por que não se separa aqui: o cliente
    # mostra `search.outOfBudget` ("tente de novo amanhã"), que é exato para o
    # dia esgotado (disjuntor de 30 min) e exagerado para uma rajada
    # (`BURST_COOLDOWN_SECONDS = 20`). Distinguir exigiria um terceiro estado
    # atravessando a resposta por uma janela de 20 segundos que se cura sozinha
    # antes de a pessoa conseguir agir — e o campo já existe para impedir o
    # erro GRAVE, que era dizer "esta cena não existe".
    pode_buscar = not youtube.is_unavailable() and await youtube_budget.remaining_today() > 0
    log.info("music_queue", pedido=q[:40], faixas=len(fila), pode_buscar=pode_buscar)
    return FilaResposta(
        fila=[Faixa(**f) for f in fila],  # type: ignore[arg-type]
        temOrcamento=pode_buscar,
    )


class LetraResposta(BaseModel):
    #: ⚠️ TRÊS ESTADOS, NÃO DOIS, e esta base já pagou por colapsá-los: um
    #: probe gravou `hasSyncedLyrics=False` por 90 dias em cima de um
    #: rate-limit. `found` diz se tem letra; `disponivel` diz se deu para
    #: perguntar.
    found: bool = False
    #: Lista `[{time, text}]`, nunca texto — o tempo de cada linha é o
    #: primitivo do karaokê.
    synced: list[dict[str, object]] = Field(default_factory=list)
    plain: str = ""
    disponivel: bool = True


@router.get("/lyrics", response_model=LetraResposta)
async def lyrics(
    title: str = Query(..., min_length=1, max_length=200),
    # Opcional: num vídeo de karaokê o "artista" é o canal ("Sing King"), não
    # quem canta. O título sozinho resolve pelo índice do LRCLIB.
    artist: str = "",
    # ⚠️ A DURAÇÃO ESCOLHE A VERSÃO: "Bohemian Rhapsody" vai de 218s a 357s, e
    # a errada desloca as palavras em até dois minutos.
    duration: float = 0.0,
) -> LetraResposta:
    """Letra sincronizada pelo LRCLIB — grátis, sem chave, e o YouTube não dá.

    ⚠️ Esta rota morava em `/v1/home/lyrics`, que é enganoso: **não é código de
    estação**, e uma varredura por prefixo de rota a apagaria com o motor.
    """
    from hearqa_ai.home.providers.lrclib import LyricsUnavailable, fetch_lyrics

    try:
        r = await fetch_lyrics(artist, title, duration)
    except LyricsUnavailable as exc:
        log.warning("music_lyrics_indisponivel", erro=str(exc)[:120])
        return LetraResposta(found=False, disponivel=False)
    except Exception as exc:  # a letra falha, a música não
        log.warning("music_lyrics_falhou", erro=str(exc)[:120])
        return LetraResposta(found=False, disponivel=False)

    if r is None:  # o LRCLIB respondeu: esta música não tem letra
        return LetraResposta(found=False, disponivel=True)
    return LetraResposta(found=True, synced=r.synced or [], plain=r.plain or "")


__all__ = ["router"]
