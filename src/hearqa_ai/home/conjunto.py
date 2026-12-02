"""Um álbum, uma trilha, uma coletânea — devolvidos em MÚSICAS.

O QUE ISTO RESOLVE
==================
    "esse app não busca trilha sonora de uma vez, ele busca apenas música;
     se alguém pede um álbum ou trilha sonora ou qualquer tipo de conjunto
     de músicas o app precisa conseguir retornar, mas em músicas, não em uma
     música com várias coisas, pra isso usamos LLM."

Um pedido como "trilha sonora de vingadores" ou "álbum abbey road" não nomeia
uma cena, e por isso atravessa a escada de sementes inteira sem resposta:

    tag_canonical    não é uma cena, não há nome canônico
    tag_top_artists  o Last.fm não tem essa tag
    tag_fits         responde False, e corretamente
    station_plan     pede ARTISTAS, e um conjunto não é um artista
    _decompose_tag   quebra a frase e busca "sonora" como tag — medido,
                     devolve Abraham Cupeiro, GRUPO LABERINTO, AccordTrio,
                     e para "album abbey road" devolve `user218`

⚠️ O DEGRAU CERTO PERGUNTA POR MÚSICAS, E NÃO POR ARTISTAS. É a diferença
inteira: "quem toca isto" não tem resposta para um álbum; "o que está nele"
tem. Medido:

    trilha sonora de vingadores -> Alan Silvestri — Endgame, The Avengers
    album abbey road            -> The Beatles — Come Together, Something
    trilha sonora de star wars  -> John Williams — Main Title, Throne Room

⚠️ E ELE SÓ FALA QUANDO HÁ UM CONJUNTO. "musica pra correr" e "como trocar um
pneu" devolvem vazio aqui — o primeiro porque é uma ATIVIDADE (e o
`station_plan` já a atende com 8 artistas), o segundo porque não é música.
Este módulo não substitui nenhum degrau; ele cobre o buraco entre eles.
"""

from __future__ import annotations

import structlog
from pydantic import BaseModel

log = structlog.get_logger(__name__)

#: Quantas faixas pedir. Doze é o tamanho de um álbum e cobre o que um ouvinte
#: reconheceria de uma trilha — pedir mais convida o modelo a inventar a cauda,
#: que é onde ele erra.
_FAIXAS = 12

#: Quantas vezes reapresentar um erro de VALIDAÇÃO ao modelo. A saída aqui é
#: uma lista de pares, mais larga que um veredito — e é aí que ele erra o
#: formato. Ver `station_plan._RETRIES_DE_SAIDA`, pela mesma razão.
_RETRIES_DE_SAIDA = 3

#: ⚠️ REPETIR NÃO É RETENTAR, e este módulo herda a lição de `station_plan`:
#: com `temperature=0.0` a mesma pergunta reproduz a mesma falha. Duas
#: tentativas existem para o caso de rede, não para o de conteúdo.
_TENTATIVAS = 2

_PROMPT = (
    "The user asked for a SET of music: an album, a film or game soundtrack, a "
    "compilation, or a chart. Name the individual TRACKS in it — the ones a "
    "listener would actually recognise — giving artist and title for each, "
    f"at most {_FAIXAS}. "
    "The artist is whoever PERFORMS or composed the track, never the film or "
    "the album. "
    "If the request does not name such a set — a genre, a mood, an activity, "
    "or anything that is not music — return an empty list."
)


class Faixa(BaseModel):
    artist: str
    title: str


class _Conjunto(BaseModel):
    tracks: list[Faixa]


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(
        system_prompt=_PROMPT, output_type=_Conjunto, retries=_RETRIES_DE_SAIDA
    )


async def faixas_de(
    pedido: str, *, country: str | None = None, lang: str | None = None
) -> tuple[list[Faixa], bool]:
    """`(faixas, respondeu)` — as músicas de um conjunto nomeado.

    ⚠️ DEVOLVE O SEGUNDO VALOR PELA MESMA RAZÃO QUE `station_plan.plano_para`:
    lista vazia significa duas coisas opostas — "isto não é um conjunto" (uma
    resposta) e "o provedor não respondeu" (nenhuma). Confundi-las foi o que
    fez o app entregar zero faixas para um pedido legítimo.

    Nunca levanta: um degrau da escada não pode derrubar o pedido.
    """
    texto = (pedido or "").strip()
    if not texto:
        return [], True
    contexto = (
        f"request={texto!r} market={(country or '??').upper()} "
        f"language={(lang or '??').lower()}"
    )
    for tentativa in range(1, _TENTATIVAS + 1):
        try:
            r = await _agent().run(contexto)
        except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
            if tentativa >= _TENTATIVAS:
                from hearqa_ai.shared.agents import note_unavailable

                note_unavailable("conjunto", exc)
                return [], False
            continue
        faixas = [
            f for f in (r.output.tracks or [])
            if f.artist and f.artist.strip() and f.title and f.title.strip()
        ]
        log.info(
            "conjunto_faixas", pedido=texto[:40], faixas=len(faixas),
        )
        return faixas[:_FAIXAS], True
    return [], False


__all__ = ["Faixa", "faixas_de"]
