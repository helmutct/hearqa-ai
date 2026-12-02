"""Quem tocar numa estação, quando o Last.fm não sabe. Zero quota do YouTube.

O BURACO QUE ISTO FECHA
=======================
Um pedido de estação é aberto — "sertanejo moderno", "música para dormir",
"mpb antiga", "reggaeton viejo", "musique des années 80". Medido em 16 pedidos
realistas: **9 não existem como tag do Last.fm**, e a estação caía na
expansão por variações, que devolve compilações e livestreams.

Nenhuma regra cobre esse espaço — a primeira tentativa foi uma regex mapeando
"anos 80" → "80s"; ela cobria cinco línguas latinas, quebrava três de onze
bandas com número no nome (matchbox 20 → 20s) e não tocava em "sertanejo
moderno". Foi revertida.

POR QUE A ORDEM É "TAG PRIMEIRO"
================================
As duas fontes erram em lugares OPOSTOS, e é isso que decide a ordem:

    tag existe        "sertanejo raiz" -> Tião Carreiro, Zilo & Zalo    ✓
    modelo no mesmo   "sertanejo raiz" -> Zé Vaqueiro, Zé Ramalho…      ✗ alucinou por nome

    tag não existe    "sertanejo moderno" -> nada
    modelo            "sertanejo moderno" -> Zé Neto e Cristiano,
                                             Gusttavo Lima, Marília M.  ✓

⚠️ E O LAST.FM NÃO PODE ARBITRAR O MODELO por popularidade: o alucinado Zé
Vaqueiro tem 119.131 ouvintes, o correto Tião Carreiro tem 367. Qualquer
esquema de "validar o modelo pela audiência" escolhe o errado.

O MERCADO É O QUE FAZ O MODELO ACERTAR
======================================
Sem ele, "axé" vira Led Zeppelin e AC/DC (lido como *axe*, machado) e "forró"
vira Jorge & Mateus (sertanejo). Com `market` e `language` no pedido, viram
Ivete Sangalo / Carlinhos Brown e Alceu Valença / Elba Ramalho.

E o mercado também escolhe a leitura certa de um pedido ambíguo: `rock anos 80`
em português devolve Legião Urbana, Barão Vermelho e Titãs — não Bon Jovi.
Medido nos 8 idiomas do app: 8 de 8 sensatos.

MEDIDO PONTA A PONTA
====================
Em 15 pedidos de mercados e formatos variados: **tag respondeu 8, modelo 6,
falhou 1** — e o que falhou passou na segunda tentativa. Um pedido que não é
sobre música ("como fazer bolo", "asdfghjkl") devolve lista VAZIA em vez de
inventar.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantos artistas pedir. Oito porque `_MAX_SEED_SET` usa quatro por lote e
#: a rotação por página precisa de folga para não repetir na segunda rodada.
_WANT = 8

#: Uma segunda tentativa, e não mais. As falhas medidas (`UnexpectedModelBehavior`)
#: eram de CONCORRÊNCIA — seis chamadas sequenciais iguais passaram 6 de 6,
#: enquanto oito em paralelo falharam 4. Uma repetição cobre a colisão; insistir
#: além disso põe o modelo no caminho de quem espera.
#:
#: ⚠️ ISTO NÃO SUBSTITUI `retries`, e por um motivo que custou meia medição:
#: os agentes rodam com `temperature=0.0`, então repetir a MESMA chamada
#: reproduz a MESMA falha. Medido: `deutsche rockmusik` falhou 3 de 3 e
#: `80년대 록` 100%. O que consertou foi o retry de SAÍDA dentro do agente
#: (`retries=3`, abaixo), que reapresenta o erro de validação ao modelo em vez
#: de repetir a pergunta: 24 de 24 contra intermitente.
_TENTATIVAS = 2

#: Quantas vezes o agente pode reapresentar um erro de VALIDAÇÃO ao modelo.
#: O padrão do pydantic-ai é 1, e a saída aqui é uma lista de oito nomes — bem
#: mais larga que o veredito de um título para o qual `judge_agent` foi
#: escolhido, e é aí que ele erra o formato.
_RETRIES_DE_SAIDA = 3

#: MEDIDO A/B, e cada pedaço desta frase foi comprado separadamente.
#:
#: "`market` is where the listener is, not necessarily what they want" é a
#: metade que corrigiu o app inteiro para quem ouve música internacional. A
#: versão anterior dizia "answer from that market's own canon", e numa conta
#: brasileira TODO botão global do app virava nacional:
#:
#:     80s hits       -> Legião Urbana, Titãs, Barão Vermelho
#:     rock classics  -> Legião Urbana, Barão Vermelho
#:     90s hits       -> Kid Abelha, Lulu Santos, Cazuza
#:     pop hits       -> Anitta, Pabllo Vittar
#:
#: Um brasileiro que gosta de rock internacional não tinha NENHUMA entrada:
#: nem o botão de gênero, nem o de década, nem "melhores rocks". Com esta
#: versão os mesmos botões devolvem Michael Jackson / U2, Beatles / Zeppelin,
#: Nirvana, Taylor Swift — e `sertanejo moderno`, `mpb antiga`, `axé anos 90`,
#: `bollywood 90s` e `rock nacional` (AR -> Soda Stereo, Charly García)
#: continuam locais, porque o PEDIDO é que aponta para a cena.
#:
#: E ELE É CURTO DE PROPÓSITO — medido três vezes nesta ordem:
#:
#:     versão                          acertos de mercado   chamadas ok
#:     "market's own canon"            botões globais errados      24/24
#:     5 regras em lista               certos                      falhas
#:     esta, uma frase                 certos                      21/21
#:
#: A de 5 regras acertava o francês (France Gall) e devolvia BANDAS
#: BRASILEIRAS para `rock nacional` numa conta argentina, 2 de 3 vezes. Este
#: modelo erra o FORMATO da saída quanto mais longo o prompt, e erra o
#: CONTEÚDO nos casos de borda quando a instrução vira uma lista de regras.
#:
#: ⚠️ FALHA ABERTA CONHECIDA: `musique des années 80` numa conta FR devolve o
#: cânone global (Michael Jackson, Madonna) em vez de France Gall e Téléphone.
#: Consertar isso custou o `rock nacional` argentino na tentativa anterior, e
#: um francês ouvindo Michael Jackson nos anos 80 não é um erro grave — um
#: argentino ouvindo Legião Urbana é.
_PROMPT = (
    "You plan a music station. `language` tells you how to read the request "
    "('axé' is Brazilian music, not an axe); `market` is where the listener is, "
    "not necessarily what they want. If the request points at a scene, country "
    "or language, answer from there; if it points at nothing in particular "
    "('80s hits', 'jazz'), answer with the artists most associated with it "
    "worldwide. Name 8 artists, names only. If it is not about music, return an "
    "empty list."
)


class _Plan(BaseModel):
    artists: list[str]


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(
        system_prompt=_PROMPT, output_type=_Plan, retries=_RETRIES_DE_SAIDA
    )


async def plano_para(
    request: str, *, country: str | None = None, lang: str | None = None
) -> tuple[list[str], bool]:
    """`(artistas, respondeu)` — e o segundo é o que faltava.

    ⚠️ `[]` SIGNIFICAVA DUAS COISAS OPOSTAS, e o chamador só sabia ler uma.
    Este módulo devolvia lista vazia tanto para

        RECUSA  — "não é sobre música" ("como trocar um pneu"), e aí o app
                  deve mesmo parar;
        FALHA   — o provedor não respondeu, e aí o app tem de SEGUIR.

    `seeds.artists_for_genre` lia as duas como recusa e devolvia
    `(_, _, e_musica=False)`, o que faz `radio` abortar a estação inteira com
    o comentário "duas recusas independentes concordando". Não eram duas
    recusas: era uma recusa e um provedor mudo.

    MEDIDO: "trilha sonora de vingadores" falhou 6 de 6 vezes no modelo e o
    app entregou ZERO faixas — enquanto o mesmo modelo, quando responde,
    devolve Alan Silvestri. O produto nunca se abstém; foi um `[]` ambíguo
    que o fez abster.

    É a mesma armadilha que este projeto já registra em outros três lugares —
    "one return value, two facts", "an empty model result is not a verdict" —
    e aqui ela custava o pedido inteiro do usuário.
    """
    pedido = (request or "").strip()
    if not pedido:
        return [], True
    contexto = (
        f"request={pedido!r} market={(country or '??').upper()} "
        f"language={(lang or '??').lower()}"
    )
    for tentativa in range(1, _TENTATIVAS + 1):
        try:
            r = await _agent().run(contexto)
        except Exception as exc:  # noqa: BLE001
            if tentativa >= _TENTATIVAS:
                from hearqa_ai.shared.agents import note_unavailable

                note_unavailable("station_plan", exc)
                # NÃO RESPONDEU. O chamador tem de seguir a cadeia, e não
                # tratar isto como "o pedido não é sobre música".
                return [], False
            continue
        nomes = [a.strip() for a in (r.output.artists or []) if a and a.strip()]
        log.info(
            "station_plan_ok",
            request=pedido[:40], country=(country or "")[:4], found=len(nomes),
        )
        return nomes[:_WANT], True
    return [], False


__all__ = ["plano_para"]
