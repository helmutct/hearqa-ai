"""A fila saiu curta de música famosa. Quem preenche o resto?

A REGRA, na palavra do fundador
===============================
    "quando o banco não tem famoso suficiente é melhor não retornar o que não
     é famoso e deixar o trabalho pra colheita do youtube (a menos que a quota
     do youtube tenha acabado, aí retorna o melhor que tem e pronto)"

Há três respostas possíveis e a escolha depende de UMA coisa — se ainda existe
busca no dia:

    COLHEITA   há cota. As vagas ficam para a colheita, que traz música que
               alguém reconhece. Servir faixa funda agora seria PIOR que
               esperar: ela entra no pool guardado e volta a cada refil.
    O_QUE_TEM  a cota acabou. Uma fila curta é pior que uma fila imperfeita —
               o produto entrega 20 para qualquer pedido, sempre.
    NADA       o banco já encheu as vagas com música famosa.

⚠️ AS DUAS CHAVES TÊM COTAS SEPARADAS, e confundi-las já custou uma noite. O
contador é por GRANT (`youtube_budget._grant_id`, uma impressão da chave),
porque as 10.000 unidades/dia são por PROJETO do Google e a chave de
desenvolvimento vive noutro projeto. Em 2026-08-07 um contador compartilhado
fez a produção esgotada recusar toda busca da chave de dev: a colheita rodou
até o fim relatando faixas "bancadas" e gravou ZERO linhas.

⚠️ E ISTO NUNCA DEVOLVE `COLHEITA` QUANDO A COTA NÃO DÁ PARA UMA BUSCA. Uma
promessa de colheita que não pode ser cumprida deixa a fila curta e não traz
nada — o pior dos dois mundos.
"""

from __future__ import annotations

from enum import Enum

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


class Decisao(Enum):
    NADA = "nada"
    COLHEITA = "colheita"
    O_QUE_TEM = "o_que_tem"


async def quem_completa(
    *, famosas: int, vagas: int, pode_gastar: bool = True
) -> Decisao:
    """Quem preenche as vagas que a música famosa não encheu.

    `pode_gastar` é o que o CHAMADOR sabe e este módulo não: o `/play` tem
    2,5s e a regra `no_spend`, então mesmo com cota sobrando ele não pode
    esperar por uma busca. Nesse caso a resposta é `O_QUE_TEM`.
    """
    if famosas >= vagas:
        return Decisao.NADA
    if not pode_gastar:
        return Decisao.O_QUE_TEM

    from hearqa_ai.home.providers import youtube, youtube_budget

    # ⚠️ O DISJUNTOR PRIMEIRO. `is_quota_tripped` reage a um 429 que o Google
    # JÁ devolveu — o contador pode achar que há saldo enquanto a API recusa.
    if youtube.is_quota_tripped():
        log.info("quem_completa", decisao="o_que_tem", motivo="disjuntor")
        return Decisao.O_QUE_TEM

    try:
        resta = await youtube_budget.remaining_today()
    except Exception:  # noqa: BLE001 - sem contador, o disjuntor decide
        resta = youtube_budget.SEARCH_UNITS

    if resta < youtube_budget.SEARCH_UNITS:
        log.info("quem_completa", decisao="o_que_tem", motivo="sem_cota",
                 resta=resta)
        return Decisao.O_QUE_TEM

    log.info(
        "quem_completa", decisao="colheita",
        famosas=famosas, vagas=vagas, resta=resta,
    )
    return Decisao.COLHEITA


__all__ = ["Decisao", "quem_completa"]
