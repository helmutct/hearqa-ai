"""Quando o pedido não enche a fila: o que tocar no lugar, e com que aviso.

A REGRA, nas palavras do fundador
=================================
    "as 20 músicas famosas precisam sempre ser retornadas, o mais similar
     possível"

Então o app cede em UMA coisa — quão parecida é a música — e nunca no tamanho da
fila. Esta é a escada que faz isso, do mais próximo ao mais distante:

    1. cenas VIZINHAS do pedido      `cena_vizinha.cenas_parecidas`
    2. a cena do PRÓPRIO ARTISTA     `lastfm.artist_top_tag`

⚠️ POR QUE É UM MÓDULO, E NÃO MAIS 192 LINHAS DENTRO DE `radio.py`
==================================================================
`radio.py` é o orquestrador e passou de 7.100 linhas; "o que tocar quando não
temos o pedido" é uma pergunta inteira, com regras próprias e um vocabulário
próprio (substituir × completar), que não precisa de nada do orquestrador para
ser respondida — nem uma função, nem o `_Batch`.

⚠️ A DIREÇÃO DAS CAMADAS É ÚNICA: `radio` conhece este módulo; este módulo NUNCA
importa `radio`. `tests/home/test_as_camadas.py` prende isso — a catraca que
existia para essa regra foi apagada junto com a suíte antiga, e sem ela um
import de volta criaria um ciclo cujo sintoma é um erro longe da causa.

⚠️ ZERO COTA DO YOUTUBE em toda a escada: `cena_vizinha` e `artist_top_tag` são
Last.fm cacheado, e as faixas saem do índice.
"""

from __future__ import annotations

from hearqa_ai.home.discovery import cena_vizinha, musicas_do_pedido
from hearqa_ai.home.providers.lastfm import artist_top_tag
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: O piso de credibilidade de uma cena SUBSTITUTA — metade da fila.
#:
#: ⚠️ VALE PARA SUBSTITUIR, NUNCA PARA COMPLETAR. Com a fila vazia é o que separa
#: "achei uma cena parecida" de "achei uma faixa solta e chamei de parecida"
#: (MEDIDO: `joik` casou com reggae jamaicano por UMA faixa). Completando, exigir
#: 10 faixas para preencher 1 vaga deixaria a fila curta para proteger um
#: critério que existe para o caso oposto.
_VIZINHA_QUE_RESPONDE = 10

#: Quantos candidatos ler por vaga a preencher.
_CANDIDATOS_POR_VAGA = 5


async def completa_a_fila(
    *, pedido: str, limit: int, aviso: dict[str, str] | None,
    ja_servidas: list[MediaEnvelope] | None = None,
    country: str | None = None,
) -> list[MediaEnvelope]:
    """A fila de uma cena PARECIDA. SUBSTITUI quando não há nada, COMPLETA quando
    a fila saiu curta. Nunca levanta.

    ⚠️ AS DUAS PERGUNTAS SÃO DIFERENTES, E O PISO SÓ VALE PARA UMA DELAS.

        substituir  fila VAZIA    -> o piso `_VIZINHA_QUE_RESPONDE` vale
        completar   fila em 19/20 -> o piso NÃO vale

    Substituir é responder outra coisa: uma faixa solta viraria "estamos tocando
    algo parecido" com base em nada — foi assim que `joik` casou com reggae
    jamaicano por UMA faixa. Completar é outra coisa: a fila já é do que foi
    pedido, e a vizinha só preenche as vagas que sobraram. Exigir 10 faixas para
    preencher 1 vaga deixaria a fila curta para proteger um critério que existe
    para o caso oposto.

    A REGRA DO FUNDADOR manda nos dois casos: *"as 20 músicas famosas precisam
    sempre ser retornadas, o mais similar possível"* — degradar pela
    SIMILARIDADE, nunca pela fama, e nunca pelo comprimento.

    `ja_servidas` é o que a fila já tem; as faixas voltam deduplicadas por `id`,
    porque a mesma linha vinda de duas listas são objetos distintos e as duas
    passariam (o defeito que `_completa_repetindo` já registra ter tido).

    ⚠️ E O OUVINTE FICA SABENDO: `aviso["similar_to"]` leva a cena que tocou,
    para a interface poder dizer "não achei X, tocando Y". Trocar em silêncio é
    o que faz alguém concluir que o app está errado.

    ⚠️ ZERO COTA DO YOUTUBE: `cena_vizinha` é Last.fm cacheado, e as faixas vêm
    do índice. Se o banco não tiver nada delas, a fila continua vazia — MEDIDO,
    das 60 candidatas de cada cena vizinha o índice toca de 0 a 3 hoje. O
    degrau resolve a DESCOBERTA (a colheita passa a ter alvos certos para
    comprar), e o estoque vem depois.
    """
    if not pedido:
        return []
    servidas = list(ja_servidas or [])
    vistos = {e.id for e in servidas}
    faltam = max(0, limit - len(servidas))
    if not faltam:
        return servidas
    try:
        cenas = await cena_vizinha.cenas_parecidas(pedido)
        if not cenas:
            # ⚠️ NÃO PARE AQUI — ESTE É O CASO KASH DOLL.
            #
            # Um nome próprio pouco catalogado não tem cena vizinha nenhuma, e
            # era exatamente aqui que a escada morria: devolvia a fila curta e
            # degradava pelo COMPRIMENTO, que é o que a regra proíbe.
            #
            # ⚠️ E ESTA É A TERCEIRA VEZ, NESTE MESMO ARQUIVO, QUE UMA CORREÇÃO
            # PEGOU UMA SAÍDA E ESQUECEU A OUTRA (`_drop_unheard` no retorno
            # final; o preenchimento no ramo quente). Toda saída de uma escada
            # precisa do MESMO degrau seguinte.
            return await _do_estilo_do_artista(
                pedido=pedido, faltam=faltam, vistos=vistos,
                servidas=servidas, aviso=aviso, country=country,
            )
        # ⚠️ TODAS AS VIZINHAS, NÃO SÓ A PRIMEIRA. O modelo as nomeia em ordem
        # de proximidade, e a mais próxima é frequentemente a mais ESTREITA —
        # que é justamente a que o índice não tem. MEDIDO em `canzone
        # napoletana`: a primeira era `naples`, com 18 alvos e ZERO tocáveis,
        # enquanto `italian folk` tem 200. Parar na primeira desperdiçava as
        # outras quatro por nada: cada tentativa é uma leitura do índice, sem
        # cota nenhuma.
        escolhida, envelopes = "", []
        for cena in cenas:
            achadas = await musicas_do_pedido.do_banco(
                cena, limite=limit * _CANDIDATOS_POR_VAGA
            )
            # ⚠️ A VIZINHA TEM DE RESPONDER, e "uma faixa" não responde.
            #
            # Parar na primeira cena com QUALQUER resultado servia lixo com
            # cara de resposta: MEDIDO, `joik` casava com `indigenous music`
            # por UMA faixa — Barrington Levy "Murderer (In Dub)", reggae
            # jamaicano para um pedido de música sami. Uma fila de 1 faixa
            # errada é pior que fila nenhuma, porque o ouvinte não tem como
            # saber que foi acidente.
            #
            # O piso é a própria fila: se a cena vizinha não enche as vagas,
            # ela não é substituta — é outra coisa que por acaso tem uma
            # linha no índice.
            # SÓ O QUE A FILA AINDA NÃO TEM.
            achadas = [e for e in achadas if e.id not in vistos]
            if len(achadas) >= faltam:
                escolhida, envelopes = cena, achadas
                break
            # A MELHOR PARCIAL FICA GUARDADA, para o caso de nenhuma encher.
            if len(achadas) > len(envelopes):
                escolhida, envelopes = cena, achadas
        # ⚠️ E UMA PARCIAL SÓ VALE SE FOR UMA FILA — **QUANDO SUBSTITUI**.
        #
        # Com a fila vazia, o piso é o que separa "achei uma cena parecida" de
        # "achei uma faixa solta e chamei de parecida". COMPLETANDO, ele não faz
        # sentido: a fila já é do que foi pedido, e recusar 1 faixa para uma
        # vaga deixaria a fila curta para proteger um critério do caso oposto.
        if not servidas and len(envelopes) < _VIZINHA_QUE_RESPONDE:
            envelopes = []
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        log.info("radio_cena_vizinha_falhou", error=type(exc).__name__)
        return servidas
    if not envelopes:
        # ⚠️ AS VIZINHAS NÃO RESPONDERAM — E AINDA HÁ DOIS DEGRAUS.
        #
        # "as 20 músicas famosas precisam SEMPRE ser retornadas, o mais similar
        # possível". Devolver a fila curta aqui degradava pelo COMPRIMENTO, que
        # é justamente o que a regra proíbe; só a SIMILARIDADE pode ceder.
        return await _do_estilo_do_artista(
            pedido=pedido, faltam=faltam, vistos=vistos,
            servidas=servidas, aviso=aviso, country=country,
        )
    fila = servidas + envelopes[:faltam]
    if aviso is not None:
        # ⚠️ PARCIAL OU TOTAL, O OUVINTE SABE. Completando, o aviso diz de onde
        # vieram as vagas que faltavam; substituindo, diz o que tocou no lugar.
        aviso["similar_to"] = escolhida
        if servidas:
            aviso["similar_parcial"] = "1"
    log.info(
        "radio_cena_vizinha_serviu",
        pedido=pedido[:40], cena=escolhida[:40], faixas=len(fila),
    )
    return fila


async def _do_estilo_do_artista(
    *, pedido: str, faltam: int, vistos: set[str],
    servidas: list[MediaEnvelope], aviso: dict[str, str] | None,
    country: str | None = None,
) -> list[MediaEnvelope]:
    """Os dois últimos degraus: a CENA DO ARTISTA, depois qualquer famosa.

    O CASO QUE ISTO RESOLVE, nas palavras do fundador
    =================================================
        "eu nunca ouvi falar de Kash Doll, não quer dizer que ela não tenha uma
         famosa, mas pode não ter, nesse caso o app deveria trazer a música
         específica do usuário e enfileirar famosas NO ESTILO (não dela)."

    O buraco era estrutural: nenhum caminho derivava a CENA de um artista. As
    vizinhas (`cena_vizinha`) partem do PEDIDO — e para um nome próprio pouco
    catalogado elas devolvem outros nomes igualmente desconhecidos. MEDIDO no
    pool dela: 69 faixas / 12 artistas, 21 dela, 20 LightSkinKeisha, 19
    Lakeyah — vizinhas por `similar_seeds`, nenhuma famosa.

    `artist_top_tag` responde a pergunta que faltava, e o banco já tem o resto.
    MEDIDO agora, sem gastar uma unidade de YouTube:

        Kash Doll         -> rap           13 famosas no banco
        LightSkinKeisha   -> Hip-Hop       16
        Cartola           -> samba         60
        Saxon             -> heavy metal   50

    ⚠️ E O ÚLTIMO DEGRAU ACEITA DISTÂNCIA MAIOR EM TROCA DE FAMA, que é a
    direção que a regra pede. "Similar" é genérico e pode não existir famosa
    similar — então a escada termina em algo que alguém reconhece, nunca em
    fila curta.

    ⚠️ ZERO COTA DO YOUTUBE nos dois degraus: `artist_top_tag` é Last.fm
    cacheado 30 dias e as faixas saem do índice.
    """
    if not faltam:
        return servidas
    try:
        # DEGRAU 1: a cena do próprio artista pedido.
        cena = await artist_top_tag(pedido)
        if cena:
            achadas = [
                e for e in await musicas_do_pedido.do_banco(
                    cena, limite=faltam * _CANDIDATOS_POR_VAGA
                )
                if e.id not in vistos
            ]
            if achadas:
                fila = servidas + achadas[:faltam]
                if aviso is not None:
                    aviso["similar_to"] = cena
                    if servidas:
                        aviso["similar_parcial"] = "1"
                log.info(
                    "radio_estilo_do_artista_serviu",
                    pedido=pedido[:40], cena=cena[:40], faixas=len(fila),
                )
                return fila
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        log.info("radio_estilo_do_artista_falhou", error=type(exc).__name__)
    return await _do_que_o_mercado_conhece(
        faltam=faltam, vistos=vistos, servidas=servidas,
        aviso=aviso, country=country,
    )


async def _do_que_o_mercado_conhece(
    *, faltam: int, vistos: set[str], servidas: list[MediaEnvelope],
    aviso: dict[str, str] | None, country: str | None,
) -> list[MediaEnvelope]:
    """O ÚLTIMO degrau: aceita distância maior em troca de fama.

    ⚠️ É AQUI QUE A REGRA SE CUMPRE OU FALHA. *"As 20 músicas famosas precisam
    sempre ser retornadas, o mais similar possível"* — degradar pela
    SIMILARIDADE, nunca pelo comprimento. Sem este degrau a escada terminava em
    `return servidas`, e MEDIDO nas três formas de esgotamento (sem cena
    vizinha, sem cena do artista, banco vazio para a cena) a fila voltava com
    **11 de 20**.

    ⚠️ "SIMILAR" QUANDO NÃO SE SABE NADA É O MERCADO DO OUVINTE, e a ordem vem
    pronta: `stations_for(country)` devolve as REGIONAIS primeiro e as
    universais depois — a definição publicada do app para o que é próximo num
    mercado. Um ouvinte no Brasil recebe samba e sertanejo antes de pop global;
    um em Berlim recebe o catálogo universal, porque é o que existe para ele.

    ⚠️ E SEM `country` AINDA FUNCIONA: `stations_for(None)` devolve a prateleira
    universal, então há sempre material. Nenhum pedido sai curto por falta de
    mercado conhecido.

    ⚠️ ZERO COTA E ZERO MODELO: o catálogo de estações é uma lista curada no
    código e as faixas saem do índice.
    """
    if not faltam:
        return servidas
    # ⚠️ COMPLETA, NUNCA SUBSTITUI — e esta guarda é o teste `joik` em código.
    #
    # Com a fila VAZIA, preencher daqui é responder outra coisa inteira: o
    # ouvinte pediu música sami e recebe a prateleira do mercado dele, sem ter
    # como saber que foi acidente. MEDIDO, é o incidente que o piso
    # `_VIZINHA_QUE_RESPONDE` existe para impedir — e uma primeira versão deste
    # degrau passava por cima do veredito dele.
    #
    # "As 20 sempre" governa DEGRADAR UMA FILA QUE EXISTE, não inventar uma do
    # nada. Sem nada do pedido, vazio é a resposta honesta, e a colheita da
    # próxima visita é quem conserta.
    if not servidas:
        return servidas
    try:
        from hearqa_ai.home.stations import stations_for

        achadas: list[MediaEnvelope] = []
        for estacao in stations_for(country):
            if len(achadas) >= faltam:
                break
            try:
                do_banco = await musicas_do_pedido.do_banco(
                    estacao.seed, limite=faltam * _CANDIDATOS_POR_VAGA
                )
            except Exception:  # noqa: BLE001 - uma cena ruim não para a escada
                continue
            for e in do_banco:
                if e.id not in vistos and all(x.id != e.id for x in achadas):
                    achadas.append(e)
        if not achadas:
            # ⚠️ VAZIO AQUI É HONESTO: o índice não tem NENHUMA famosa deste
            # mercado. A fila curta é o que sobra, e a colheita da próxima
            # visita é quem conserta.
            return servidas
        fila = servidas + achadas[:faltam]
        if aviso is not None:
            aviso["similar_to"] = "o que o mercado conhece"
            if servidas:
                aviso["similar_parcial"] = "1"
        log.info(
            "radio_mercado_completou",
            country=(country or "-")[:4], faixas=len(fila),
        )
        return fila
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        log.info("radio_mercado_falhou", error=type(exc).__name__)
        return servidas


__all__ = ["completa_a_fila"]
