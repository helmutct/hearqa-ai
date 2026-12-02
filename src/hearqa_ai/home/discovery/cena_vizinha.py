"""Não temos o que ele pediu — o que ele aceitaria no lugar?

O BURACO QUE ISTO FECHA
=======================
Quando um pedido não tem nada no banco nem na fonte, a rota devolvia `[]` e o
ouvinte via silêncio, sem saber por quê. Isso acontece com cenas que o Last.fm
mal cataloga (`canzone napoletana` tem 14 faixas na tag inteira) e com pedidos
por atividade cujo índice foi construído com música cantada (`musica pra
dormir` tem 2 tocáveis para 200 alvos).

⚠️ SUBSTITUIR NÃO É AFROUXAR. O degrau NÃO baixa a régua de fama: ele troca a
CENA e mantém a exigência. Servir a cauda desconhecida do que foi pedido seria
pior que servir o hit de uma cena vizinha — o produto é "só música famosa que
todo mundo conhece", e essa regra não tem exceção por escassez.

⚠️ E O OUVINTE PRECISA SABER. `similar_to` volta preenchido para a interface
poder dizer "não achei X, tocando Y" — servir outra coisa em silêncio é o que
faz alguém achar que o app está quebrado.

MEDIDO, o que o modelo nomeia e o que a fonte confirma:

    canzone napoletana  -> italian folk (200), italian pop (200)
    rebetiko            -> Greek folk (200), Greek music (200)
    joik                -> Sami (143), Nordic folk (200)
    gamelan             -> Balinese Gamelan (27)
    como trocar um pneu -> NENHUMA, e está certo

⚠️ ELE FICA NA MESMA FAMÍLIA CULTURAL, e é o que separa "vizinha" de "grande".
Sem a cláusula, um pedido regional cai em pop mainstream — que é grande e não é
o que a pessoa quer. Nenhum país, gênero ou idioma aparece como REGRA aqui; os
exemplos do prompt calibram a distância, não enumeram o que vale.

⚠️ ISTO NÃO ENCHE A FILA SOZINHO, e a medição é honesta: das 60 candidatas de
cada cena vizinha, quantas o índice TOCA hoje —

    canzone napoletana   6 reconhecidas   0 tocáveis
    rebetiko            35                0
    musica pra dormir   20                2
    musica pra estudar  20                3

Ou seja: o degrau resolve a DESCOBERTA, não o estoque. Ele entrega alvos que a
colheita compra e o banco cresce, e é por isso que ele roda antes de desistir —
não porque a fila fica cheia hoje.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantas cenas vizinhas nomear. Cinco cobre a família cultural sem diluir:
#: a primeira costuma ser a tradição-mãe e as seguintes, estilos irmãos.
_VIZINHAS = 5

#: Quantas músicas pedir por cena vizinha. O mesmo `POR_TAG` do caminho
#: principal, pela mesma razão — a fonte devolve ordenado e quem corta é o
#: índice.
_POR_TAG = 200

_PROMPT = (
    "A listener asked for music and we have nothing for that exact ask. Name "
    "up to 5 Last.fm tags for the CLOSEST NEIGHBOURING scenes — music the "
    "same listener would accept as a substitute: the parent tradition, a "
    "sibling style from the same region, or the era it belongs to.\n"
    "\n"
    "Never name the ask itself. Never jump to a global mainstream genre just "
    "because it is big — someone asking for a regional style does not want "
    "generic pop, and a big wrong answer is worse than a small right one. "
    "Stay inside the same cultural family.\n"
    "\n"
    "Name tags the way listeners actually write them. If the ask is not about "
    "music at all, answer with an empty string.\n"
    "Answer with tag names separated by commas, nothing else."
)


class _Vizinhas(BaseModel):
    """⚠️ UMA STRING, NÃO UMA LISTA — ver `musicas_do_pedido._Tags`, que mediu
    0/8 contra 6/8 para o mesmo modelo com `list[str]`."""

    vizinhas: str


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Vizinhas, retries=3)


async def cenas_parecidas(pedido: str) -> list[str]:
    """As tags das cenas vizinhas que EXISTEM na fonte. `[]` se não há.

    O modelo propõe e o Last.fm decide, como em `musicas_do_pedido` — ele não
    enxerga o vocabulário da fonte, então verificar é o que impede um nome
    inventado de virar uma fila vazia.
    """
    from hearqa_ai.home.providers.lastfm import tag_top_tracks

    pedido = (pedido or "").strip()
    if not pedido:
        return []
    try:
        r = await _agent().run(f"ask={pedido!r}")
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("cena_vizinha", exc)
        return []

    fora: list[str] = []
    for nome in str(r.output.vizinhas or "").split(","):
        nome = nome.strip()
        if not nome or nome.casefold() == pedido.casefold():
            continue
        try:
            if await tag_top_tracks(nome, limit=_POR_TAG):
                fora.append(nome)
        except Exception:  # noqa: BLE001 - uma tag muda não derruba as outras
            continue
        if len(fora) >= _VIZINHAS:
            break
    log.info("cena_vizinha", pedido=pedido[:40], cenas=len(fora))
    return fora


__all__ = ["cenas_parecidas"]
