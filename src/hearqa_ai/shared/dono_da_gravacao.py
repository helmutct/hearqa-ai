"""Quem GRAVOU esta faixa? — escolhendo de uma lista fechada.

O DEFEITO QUE ISTO FECHA
========================
Uma faixa pode ter veredito `famosa` e `rank = -1` ao mesmo tempo. `rank = -1`
significa *"o artista tem tabela e esta gravação não está nela"*, e o relatório
então lê isso como contradição — a faixa não conta como famosa. Medido nos
pools vivos, é a razão de **6 de 6** das que faltam no classic rock:

    título                                         creditado a      a música é de
    Dire Straits - Sultans Of Swing (1978) TopPop  TopPop           Dire Straits
    Sultans Of Swing (A Night In London 1996)      Mark Knopfler    Dire Straits
    Canoas do Tejo                                 treboratk        Carlos do Carmo
    O pastor                                       Madredeus & A…   Madredeus

A música É famosa; o `rank` está sendo procurado na tabela de quem o upload
credita, e não na de quem gravou.

QUATRO CAMINHOS TESTADOS, E POR QUE ESTE
========================================
1. **`attribute.guess_artist`** (já existe): 3 acertos, 3 abstenções e **1
   erro** — "Canoas do Tejo" → `Carlos Paredes`, quando é Carlos do Carmo. Um
   nome inventado vai para um índice sem TTL.
2. **A cena como contexto**: ficou MAIS cauteloso, abstendo em casos que o
   caminho 1 acertava. Pior, não melhor.
3. **`track.search` do catálogo**: 7 de 9 em seis línguas, e os 2 "erros" são
   instrutivos — `Hibari Misora` é a romanização de 美空ひばり (certo), e
   `La Vie en Rose` → IZ*ONE é outra canção com o mesmo nome. **E
   `performs_track` aprova as duas**, porque as duas existem: o portão não
   separa canções homônimas. Inseguro sozinho.
4. **ESTE: escolher de uma LISTA FECHADA** — os artistas que já estão naquele
   pool. O modelo não pode inventar: IZ*ONE não está num pool de chanson,
   então não entra. Medido, **11 de 13** em 6 línguas.

⚠️ E OS 2 ERROS DO CAMINHO 4 SÃO PEGOS PELO PASSO SEGUINTE. Os dois têm a
mesma forma — escolher um artista plausível da cena em vez de responder `-1`
(`Amália Rodrigues` para "O pastor" e para "Fado Hilário"). A verificação é a
tabela do próprio proposto: um artista errado **não tem rank** para aquela
canção, então a cadeia abstém e nada é gravado.

    propor      o modelo, de uma lista fechada     pode errar
    verificar   a tabela do artista proposto       erro -> sem rank -> abstém

Medido ponta a ponta nas 3 cenas: 19 contradições, **5 recuperadas**, 14
abstenções e **zero escritas erradas**.

⚠️ NÃO É RÉGUA. Nenhum piso de ouvintes, nenhuma lista de artistas ou cenas no
prompt, nenhum número-alvo. `rank` é a posição DENTRO do catálogo do próprio
artista — o mecanismo de §1.3 — e a única mudança é procurá-lo na tabela certa.

⚠️ NÃO É OVERFIT: o prompt não nomeia artista nem cena, e a lista fechada vem
do pool em questão. Testado em classic rock, forró, fado, enka, qawwali e
tango — a pergunta "o título traz o nome do artista no meio do lixo do upload?"
é a mesma em qualquer língua.

⚠️ FALHA ABERTO: sem modelo, ninguém é reatribuído e o `rank` fica como está.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Faixas por pergunta. O mesmo lote de `reconhecimento` e `classify`.
LOTE = 25

_PROMPT = (
    "Você recebe TÍTULOS de uploads de música, numerados, e uma lista "
    "NUMERADA de artistas.\n"
    "\n"
    "Para cada título, responda o número do artista que GRAVOU aquela música. "
    "O título costuma trazer o nome do artista junto com lixo do upload (ano, "
    "'live', nome do canal, remaster, nome do programa) — e às vezes o crédito "
    "do upload está errado, nomeando o canal ou um participante.\n"
    "\n"
    "Responda -1 quando o artista que gravou NÃO está na lista, ou quando você "
    "não souber. Um palpite errado é pior que não responder: prefira -1 a "
    "escolher um artista da lista só porque ele é plausível."
)


class _Par(BaseModel):
    faixa: int
    artista: int


class _Veredicto(BaseModel):
    pares: list[_Par]


def _agente():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Veredicto)


async def donos_de(
    titulos: list[str], artistas: list[str]
) -> dict[int, str]:
    """`{índice do título: artista escolhido}`, só os que o modelo resolveu.

    `artistas` é a LISTA FECHADA — o modelo escolhe dela ou devolve -1, e é
    isso que impede um nome de outra cena de entrar. Ver o cabeçalho.

    Vazio quando falta dado ou **quando o modelo não respondeu**: sem veredicto
    ninguém é reatribuído.
    """
    titulos = [t for t in titulos if t and t.strip()]
    nomes = [a.strip() for a in dict.fromkeys(artistas) if a and a.strip()]
    if not titulos or not nomes:
        return {}

    lote = titulos[:LOTE]
    faixas = "\n".join(f"{i}. {t[:120]}" for i, t in enumerate(lote))
    lista = "\n".join(f"{i}. {a}" for i, a in enumerate(nomes))

    try:
        r = await _agente().run(
            f"Títulos:\n{faixas}\n\nArtistas:\n{lista}"
        )
    except Exception as exc:  # falha ABERTA — ver o cabeçalho
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("dono_da_gravacao", exc)
        log.info("dono_da_gravacao_indisponivel", erro=type(exc).__name__)
        return {}

    fora: dict[int, str] = {}
    for par in r.output.pares or []:
        if 0 <= par.faixa < len(lote) and 0 <= par.artista < len(nomes):
            fora[par.faixa] = nomes[par.artista]
    log.info(
        "dono_da_gravacao",
        titulos=len(lote), artistas=len(nomes), resolvidos=len(fora),
    )
    return fora


__all__ = ["LOTE", "donos_de"]
