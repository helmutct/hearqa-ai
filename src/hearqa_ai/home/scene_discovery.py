"""As cenas musicais de um país que ninguém codificou. Zero quota do YouTube.

O BURACO QUE ISTO FECHA
=======================
O seletor de países das Configurações mostra `available` = "mercados que têm
prateleiras", e essa lista vinha inteira de `stations.py` — **22 países num
mundo de duzentos**. Um finlandês não conseguia nem SELECIONAR a Finlândia: o
país não estava vazio, estava invisível.

E o que restava não era neutro. `rock nacional` é uma tag ARGENTINA no Last.fm,
então um turco, um grego, um finlandês e um tailandês pedindo o rock do próprio
país recebiam Callejeros — medido em 6 de 10 mercados não codificados.

PROPOR E VERIFICAR, e nenhuma das duas metades funciona sozinha
===============================================================
As duas rotas automáticas óbvias falham, e ambas foram medidas:

  * PEDIR A TAG ao modelo: acerta 8 países, inventa `svenskrock` e `cz rock`
    (as duas vazias) e se abstém em TR/GR/FI/GB, que TÊM cena.
  * PEDIR OS ARTISTAS: devolve **Legião Urbana para 14 países seguidos** — ele
    lê a expressão "rock nacional" em português e ignora o mercado.

O que funciona é o modelo NOMEAR as cenas e o Last.fm CONFIRMAR cada uma.
Medido em 12 países não codificados, **10 produziram cenas confirmadas**:

    Finlândia   suomirock (Eppu Normaali), suomipop
    Polônia     polish rock (Lady Pank), disco polo
    Turquia     anadolu rock, turkish pop, turkish folk
    Ucrânia     ukrainian rock (Океан Ельзи)
    Noruega     norwegian black metal (Mayhem)
    Grécia      rebetiko, laiko

TRÊS DETALHES DO PROMPT QUE DECIDIRAM TUDO
==========================================
Cada um foi medido, e sem qualquer um deles a engine não funciona:

  1. **O NOME do país, não o código ISO.** `country=GR` se abstém; `Greece`
     devolve rebetiko e laiko. O mesmo vale para PL, TH e GB.
  2. **"Every country has music; always answer".** Com "empty list if unsure" o
     modelo devolveu `[]` três de três para Finlândia, Suécia e Chéquia — uma
     recusa consistente, não instabilidade. A VERIFICAÇÃO é o que torna um
     palpite errado barato, então abster não compra nada e custa países
     inteiros.
  3. **Proibir o gênero NU.** Sem essa frase a Suécia voltava `pop`, `rock`,
     `metal` — as tags globais, não uma cena sueca.

⚠️ A VERIFICAÇÃO NÃO É OPCIONAL: o modelo propôs `svenskrock`, `cz rock`,
`nederhiphop` e `česká rock`, e nenhuma existe.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantas cenas pedir. Oito porque uma prateleira de país no app tem entre
#: três e seis cards hoje (o Brasil tem seis), e a verificação derruba parte.
_QUANTAS = 8

#: Uma tag precisa de artistas suficientes para virar uma estação ENDLESS: a
#: rotação por página serve quatro por refill, então vinte dão cinco páginas
#: antes de repetir. Abaixo disso é uma cena que existe mas não sustenta rádio.
#:
#: ⚠️ ISTO NÃO É UM PISO DE FAMA, que este projeto reprovou três vezes. Não se
#: pergunta se os artistas são famosos — se fossem, `enka` (氷川きよし, 1.721
#: ouvintes) e `fado` (Amália, 30.208) seriam rejeitados, e ambos são canônicos.
#: Pergunta-se se a tag tem MATERIAL, que é uma propriedade da estação.
_MIN_ARTISTAS = 20

#: A saída é uma lista curta de strings.
_RETRIES_DE_SAIDA = 3

#: Onde as cenas descobertas ficam. Um país é uma linha, e a descoberta roda
#: UMA VEZ por país no produto inteiro — não por usuário, não por requisição.
_PK = "HOME#SCENES"

#: A versão do resultado. Bumpar invalida tudo, que é como uma mudança de
#: prompt ou de critério passa a valer — o mesmo mecanismo do `station_pool`.
_VERSAO = "v1"

#: Redescobrir passado esse prazo. Uma cena musical não muda em semanas, mas
#: as tags do Last.fm ganham e perdem tração, e um país que hoje não rende nada
#: pode render depois.
_REDESCOBRIR_APOS = 90 * 24 * 3600

_PROMPT = (
    "You name the music scenes of a country as Last.fm indexes them. Given a "
    "country, list the canonical Last.fm tags for the genres people there "
    "actually listen to — their OWN music, not imports. Use the exact string "
    "scrobblers use ('sertanejo', 'j-rock', 'deutschrock', 'nederpop', "
    "'suomirock', 'anadolu rock', 'rebetiko'), including the local-language "
    "form when that is what the tag is. A BARE genre name like 'pop' or 'rock' "
    "is never an answer: it is the global tag, not that country's scene. "
    "Up to 8, most listened first. Every country has music; always answer."
)


class _Cenas(BaseModel):
    tags: list[str]


async def cached_scenes(country_code: str, country_name: str) -> list[str]:
    """As cenas deste país, descobrindo na primeira vez e reusando depois.

    A descoberta é UMA chamada de modelo mais até oito de Last.fm, e nada disso
    pode acontecer no caminho de quem abre o app. Então roda uma vez por país
    para o produto inteiro e fica gravada.

    Uma falha de leitura ou escrita nunca custa a resposta: o pior caso é
    redescobrir, que é lento e correto, em vez de rápido e vazio.
    """
    codigo = (country_code or "").strip().upper()
    if not codigo:
        return []
    sk = f"{_VERSAO}|{codigo}"

    from hearqa_ai.shared import dynamodb

    try:
        linha = await dynamodb.get_item(_PK, sk)
    except Exception as exc:  # noqa: BLE001
        log.warning("scenes_read_failed", country=codigo, error=str(exc))
        linha = None

    if linha:
        import time

        idade = time.time() - float(linha.get("discoveredAt") or 0)
        if idade < _REDESCOBRIR_APOS:
            return [str(t) for t in (linha.get("tags") or [])]

    cenas = await discover(country_name)
    if cenas is None:
        # O MODELO NÃO RESPONDEU. Não grava: a próxima visita tenta de novo,
        # em vez de o país ficar vazio noventa dias por causa de um instante.
        # Se havia uma linha velha, ela é melhor que nada.
        return [str(t) for t in ((linha or {}).get("tags") or [])]

    # GRAVA MESMO VAZIO, e isso é deliberado: um país sem cenas confirmadas
    # não pode repagar a descoberta a cada visita. A linha vazia é a resposta
    # "já perguntamos", e o TTL a revisita mais tarde. Medido: a Grécia devolve
    # `[]` três de três — é uma recusa consistente do modelo, não um tropeço.
    try:
        import time

        await dynamodb.put_item(
            _PK, sk, {"tags": cenas, "discoveredAt": int(time.time())}
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("scenes_write_failed", country=codigo, error=str(exc))
    return cenas


async def discover(country_name: str) -> list[str] | None:
    """As tags de cena deste país que o Last.fm confirma.

    `[]` = perguntamos e nada se confirmou. `None` = não foi possível
    perguntar. O chamador grava o primeiro e nunca o segundo.

    `country_name` é o NOME por extenso ("Finland"), nunca o código ISO — ver
    o item 1 do cabeçalho. Nunca levanta: um país sem cenas descobertas cai
    para a espinha universal, que é o comportamento de hoje.
    """
    nome = (country_name or "").strip()
    if not nome:
        return []

    from hearqa_ai.home.providers.lastfm import tag_top_artists
    from hearqa_ai.shared.agents import judge_agent

    try:
        r = await judge_agent(
            system_prompt=_PROMPT,
            output_type=_Cenas,
            retries=_RETRIES_DE_SAIDA,
        ).run(f"country={nome}")
    except Exception as exc:  # noqa: BLE001
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("scene_discovery", exc)
        # `None` É DIFERENTE DE `[]`, e a distinção custa um país inteiro.
        # `[]` significa "perguntamos e não há cena confirmada" — grava e não
        # repergunta por 90 dias. `None` significa "não conseguimos perguntar",
        # e gravar isso deixaria o país vazio até o prazo vencer só porque o
        # modelo estava fora do ar num instante.
        return None

    propostas = [t.strip() for t in (r.output.tags or []) if t and t.strip()]
    confirmadas: list[str] = []
    for tag in propostas[:_QUANTAS]:
        try:
            artistas = await tag_top_artists(tag, limit=100)
        except Exception:  # noqa: BLE001 - uma tag falha, as outras seguem
            continue
        if len(artistas or []) >= _MIN_ARTISTAS:
            confirmadas.append(tag)

    log.info(
        "scenes_discovered",
        country=nome[:24],
        proposed=len(propostas),
        confirmed=len(confirmadas),
    )
    return confirmadas


__all__ = ["cached_scenes", "discover"]
