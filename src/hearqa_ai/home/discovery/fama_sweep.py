"""Julga a fama do que já está guardado — o degrau C11, que faltava.

O BURACO QUE ISTO FECHA
=======================
O veredito de fama é o que ordena a fila: `_fame_score_of` soma
`_PESO_DO_VEREDITO` para "famosa" e subtrai para "funda". Sem ele, uma faixa
com 3 ouvintes pontua igual a um hit de 300 mil, e a fila sai na ordem que o
pool tinha.

MEDIDO no índice vivo, 14.085 linhas:

    com veredito       2.408   (17%)
    na régua ATUAL        15   (0,1%)

Os outros 2.393 foram julgados pela régua 4 e pararam de responder quando ela
virou 5 — que é o comportamento CERTO de `ainda_vale` (uma régua melhor
corrige o banco em vez de conviver com ele), e que só funciona se alguém
re-perguntar. Ninguém re-perguntava.

O sintoma, medido numa estação de `cumbia`:

    pool: 46, no_banco: 0, conhecidas: 0

Quarenta e seis faixas, zero vereditos — e a fila serviu "El Camarón Pelao" em
QUATRO gravações diferentes (3, 54, 105 e 46 ouvintes) enquanto "Cómo Te Voy A
Olvidar" e "17 Años" faltavam no banco.

⚠️ POR QUE NÃO NO CAMINHO QUENTE. `radio` chama `vereditos_de` com
`julgar_faltantes=False` de propósito: medido, 20 faixas desconhecidas somam
1,7s a uma rota que tem 2,5s para a fila inteira. A decisão está certa — quem
paga a pergunta é a ESCRITA, e a escrita só cobre o que entra depois dela. As
11.677 linhas antigas não tinham ninguém, e é esse o buraco.

⚠️ E POR QUE ISTO NÃO CUSTA COTA DO YOUTUBE. O veredito vem de
`reconhecimento` (um modelo) e de `em_quantas_cenas` (Last.fm cacheado). O
balde de 100 buscas/dia — o recurso escasso do produto — não é tocado.
"""

from __future__ import annotations

from typing import Any

from hearqa_ai.home.discovery import song_store
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantas linhas julgar por execução.
#:
#: ⚠️ O TETO É DE TEMPO, não de custo. Uma execução do EventBridge tem o
#: timeout da Lambda, e `reconhecimento` julga em lotes de 25 — 500 linhas são
#: 20 chamadas de modelo, alguns segundos. O índice inteiro leva ~28 execuções,
#: e a varredura roda todo dia: em um mês o banco está julgado, e daí em diante
#: só o que entra novo precisa de atenção.
_POR_EXECUCAO = 500

#: Quantas faixas por consulta ao índice. O mesmo lote que `get_many` aceita.
_LOTE = 100


async def _sem_veredito_valido(limite: int) -> list[dict[str, Any]]:
    """As linhas que a régua ATUAL ainda não respondeu.

    ⚠️ INCLUI AS JULGADAS POR UMA RÉGUA ANTERIOR, e é metade do trabalho:
    medido, 2.393 dos 2.408 vereditos existentes estão na régua 4 e pararam de
    responder quando ela virou 5. `fame.ainda_vale` é quem decide, e reusá-lo
    aqui garante que a varredura e a leitura concordem — duas respostas para
    "este veredito vale?" é como este projeto já criou dois `_fold` que
    divergiam em 28% do índice.
    """
    from hearqa_ai.home.discovery import fame, rechave
    from hearqa_ai.home.discovery.song_key import SONG_PK
    from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix

    # ⚠️ A CONSTANTE, NUNCA O LITERAL. `song_key` é dona da partição, e
    # `test_no_module_outside_song_key_writes_a_song_partition_literal` existe
    # para impedir que uma segunda grafia nasça — ela pegou este arquivo.
    linhas = await query_by_pk_with_sk_prefix(SONG_PK, "")
    pendentes = [
        l for l in linhas
        if not fame.ainda_vale(l)
        and not rechave.colidiu(str(l.get("SK") or ""))
    ]

    # ⚠️ O BALDE NÃO É UMA MÚSICA, ENTÃO NÃO TEM VEREDITO A DAR. Uma linha
    # cujo título é o próprio artista (`s1|cyndi lauper|cyndi lauper`) guarda
    # até 8 faixas DIFERENTES, e o juiz seria perguntado sobre a primeira
    # delas — gravando o veredito de "Girls Just Want To Have Fun" numa chave
    # que não nomeia música nenhuma.
    #
    # MEDIDO no índice vivo: 312 linhas assim, 245 delas na fila desta
    # varredura (2,8% de 8.834).
    #
    # ⚠️ E NÃO SE PERDE NADA, que é o que torna pular a resposta certa em vez
    # de uma desistência. As faixas do balde JÁ TÊM a sua própria linha: o
    # dry-run de `rechave.rechaveia` sobre as 312 produz 2.361 chaves, e as
    # 2.361 já existem, cada uma com o seu veredito —
    #
    #     s1|10cc|10cc  (balde)  ->  s1|10cc|i m not in love      famosa
    #                                s1|10cc|dreadlock holiday    famosa
    #
    # O balde é DUPLICATA, nunca prisão, e este projeto já se enganou uma vez
    # lendo linhas colididas como catálogo preso.
    #
    # ⚠️ A PERGUNTA TEM UM DONO. `rechave.colidiu` já responde "esta chave
    # nomeia o artista no lugar da música?" e é reusada aqui de propósito —
    # uma segunda grafia da mesma regra é como este projeto criou dois `_fold`
    # que divergiam em 28% do índice.

    # ⚠️ A ORDEM É O QUE DECIDE SE ESTA VARREDURA VALE ALGUMA COISA.
    #
    # O DynamoDB devolve por chave, que é ordem ALFABÉTICA — e as primeiras
    # 14.085 linhas começam assim:
    #
    #     21 savage — asmr
    #     1thek — twice cheer up dance cover
    #     1kilo — studio rec 8 primeira vez
    #
    # Julgar isso é gastar o dia confirmando que a cauda é cauda, enquanto o
    # cânone de cumbia — "Cómo Te Voy A Olvidar", "17 Años" — segue sem
    # veredito e a fila serve "El Camarón Pelao" em quatro gravações.
    #
    # MAIS OUVIDA PRIMEIRO, e o número já está guardado: 2.830 linhas têm
    # `listeners`, mediana 175.460, e 1.850 delas passam de 50 mil. É o mesmo
    # sinal que `_fame_score_of` lê, e não custa chamada nenhuma aqui.
    #
    # ⚠️ SEM NÚMERO VAI PARA O FIM, NUNCA PARA FORA. "Não sei" não é "é
    # ruim" — enka e qawwali vivem em 2-5 mil ouvintes — e a varredura roda
    # todo dia até o índice inteiro estar julgado. É ORDEM, jamais corte.
    def _ouvintes(linha: dict[str, Any]) -> int:
        try:
            return int(linha.get("listeners") or 0)
        except (TypeError, ValueError):
            return 0

    pendentes.sort(key=_ouvintes, reverse=True)
    return pendentes[:limite]


async def _com_veredito_sem_rank(limite: int) -> list[dict[str, Any]]:
    """As linhas JÁ JULGADAS que ainda não sabem onde a música fica no catálogo.

    ⚠️ É A SELEÇÃO OPOSTA DA DE CIMA, E POR ISSO PRECISA EXISTIR.
    `_sem_veredito_valido` devolve quem falta JULGAR — e MEDIDO hoje ele
    devolve ZERO: a varredura já alcançou tudo que sabe alcançar. O laço do
    juiz nem roda, e era lá que o rank pegaria carona.

    Rank e veredito são fatos INDEPENDENTES, e o rank ficou para trás:

        verdict         12.296 de 16.687   (73,7%)
        rankNoArtista    3.125 de 16.687   (18,7%)

    ⚠️ O BURACO TEM DONO, e não é código morto. `fame.grava_o_rank_que_falta`
    está viva, atrás de `if tabelas:` — e o único chamador que passa tabelas é
    `station_pool.save`, que rodou 5 vezes em 30 dias. Daí os 18,7%: só ganhou
    rank quem passou por uma escrita de pool.

    ⚠️ POR QUE ISSO DECIDE A FILA. `_degrau_do_rank` é o degrau do MEIO de
    `_banda_da_fama`, e sem rank ele devolve abstenção para todo mundo. MEDIDO
    no pool de `new wave`: 29 faixas empatadas na banda do topo para 20 vagas,
    todas `famosa` — e o SORTEIO escolhia quais 20. É por isso que "Hold the
    Line" (2ª do Toto) empata com "Africa": as duas com `rank=None`.

    ⚠️ AS MESMAS EXCLUSÕES DA OUTRA SELEÇÃO, e não uma segunda grafia delas. O
    balde (`s1|cyndi lauper|cyndi lauper`) não nomeia música, então não tem
    rank a receber — `rechave.colidiu` já responde isso e é reusada aqui.

    ⚠️ MAIS OUVIDA PRIMEIRO, pelo mesmo motivo da outra: a ordem do DynamoDB é
    alfabética, e gastar a execução em "21 savage — asmr" deixa o cânone sem
    rank por mais um dia.
    """
    from hearqa_ai.home.discovery import fame, rechave
    from hearqa_ai.home.discovery.song_key import SONG_PK
    from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix

    linhas = await query_by_pk_with_sk_prefix(SONG_PK, "")
    alvo = [
        linha for linha in linhas
        if linha.get("rankNoArtista") is None
        and fame.ainda_vale(linha)
        and not rechave.colidiu(str(linha.get("SK") or ""))
    ]

    def _ouvintes(linha: dict[str, Any]) -> int:
        try:
            return int(linha.get("listeners") or 0)
        except (TypeError, ValueError):
            return 0

    alvo.sort(key=_ouvintes, reverse=True)
    return alvo[:limite]


def _descreve_a_linha(artista: str, titulo: str, sk: str) -> bool:
    """Este par (artista, título) é o DESTA linha?

    A prova é a própria chave: `chave_de` é o que o índice usa para gravar, e
    se o par não a reproduz, o veredito iria para OUTRA linha. Ver o bloco
    medido em `run_sweep` — 73% dos campos brutos falham nesta prova.
    """
    from hearqa_ai.home.discovery import fame
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    try:
        env = MediaEnvelope(
            id="x", kind="music", adapter="youtube", title=titulo,
            subtitle=artista, src="x",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        chave = fame.chave_de(env)
    except Exception:  # noqa: BLE001 - um nome estranho não para a varredura
        return False
    return bool(chave) and chave.sk == sk


def _envelopes_de(linhas_do_indice: list[dict[str, Any]]) -> list[Any]:
    """As linhas do índice como envelopes, pela chave — UMA regra, dois passos.

    ⚠️ EXTRAÍDA EM VEZ DE COPIADA. O passo do juiz e o passo do rank precisam
    da mesma reconstrução, e uma segunda grafia dela é como este projeto criou
    dois `_fold` que divergiam em 28% do índice.
    """
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    envelopes: list[MediaEnvelope] = []
    descartadas = 0
    for linha in linhas_do_indice:
        sk = str(linha.get("SK") or "")
        cand = (linha.get("candidates") or [{}])[0]
        # ⚠️ A CHAVE É A ÚNICA FONTE QUE DESCREVE ESTA LINHA, e medir isso foi
        # o que impediu um desastre silencioso. MEDIDO em 400 linhas pendentes,
        # perguntando "este campo reproduz a chave em que está gravado?":
        #
        #     artistRaw / titleRaw     27%
        #     candidates[0]             0%
        #     a própria chave         100%
        #
        # Ou seja, os campos brutos NÃO DESCREVEM A LINHA EM QUE ESTÃO. A linha
        # `s1|fall out boy|thnks fr th mmrs` carrega `artistRaw='Fiona Apple'`
        # e `titleRaw='Criminal'` — a forma que este projeto já registra em
        # `harvest-overwrites-attribution`, onde uma escrita de título cru
        # deixou os campos de uma música na linha de outra.
        #
        # Julgar por eles manda o veredito de Fiona Apple para a linha do Fall
        # Out Boy: a linha pedida nunca sai da pendência (MEDIDO: 500 pedidas,
        # 410 julgadas, apenas 175 saem) e a próxima execução a re-pede para
        # sempre.
        #
        # ⚠️ E A CHAVE DOBRADA CUSTA ACERTO — "titas — epitafio" acerta 2/7
        # onde "Titãs — Epitáfio" acerta 7/7. Então o nome bonito é USADO, e
        # não descartado: ele só precisa PROVAR que é desta linha, reproduzindo
        # a chave dela. É propor-e-verificar, a mesma disciplina de
        # `nome_real` e `tag_canonical`.
        artista = titulo = ""
        for a, t in (
            (linha.get("nomeArtista"), linha.get("nomeMusica")),
            (linha.get("artistRaw"), linha.get("titleRaw")),
            (cand.get("channelTitle"), cand.get("title")),
        ):
            a, t = str(a or ""), str(t or "")
            if not a or not t:
                continue
            if _descreve_a_linha(a, t, sk):
                artista, titulo = a, t
                break
        if not artista:
            # A chave é sempre desta linha, por construção. Dobrada, mas certa.
            partes = sk.split("|")
            if len(partes) > 2:
                artista, titulo = partes[1], partes[2]
        vid = str(cand.get("videoId") or "")
        if not titulo or not artista:
            descartadas += 1
            continue
        envelopes.append(MediaEnvelope(
            id=f"yt-{vid}" if vid else f"row-{linha.get('SK')}",
            kind="music", adapter="youtube", title=titulo, subtitle=artista,
            src=vid or "x",
            provider=ProviderRef(id="youtube", label="YouTube"),
        ))
    if descartadas:
        # Uma linha sem nome nenhum é lixo estrutural, e saber QUANTAS é o que
        # separa "o índice tem cauda" de "a varredura está cega" — a diferença
        # que custou 87% de uma execução antes de alguém contar.
        log.info("fama_sweep_sem_nome", n=descartadas, de=len(linhas_do_indice))
    return envelopes


async def run_sweep() -> dict[str, int]:
    """Julga um lote do índice. Nunca levanta.

    Devolve o que aconteceu, para o chamador logar — uma varredura que falha
    em silêncio é indistinguível de uma que não roda, e este projeto já perdeu
    duas sweeps por meses exatamente assim (`scheduled-but-never-succeeded`).
    """
    from hearqa_ai.home.discovery import fame

    try:
        pendentes = await _sem_veredito_valido(_POR_EXECUCAO)
    except Exception as exc:  # noqa: BLE001 - a varredura falha, o app não
        log.warning("fama_sweep_falhou", error=type(exc).__name__)
        return {"pedidas": 0, "julgadas": 0, "erro": 1}
    if not pendentes:
        # ⚠️ NÃO RETORNA AQUI SEM CARIMBAR O RANK. Este é o caminho NORMAL —
        # medido, `_sem_veredito_valido` devolve zero — e sair por ele é o que
        # deixaria o segundo passo tão inerte quanto o problema que ele conserta.
        ranqueadas = await _carimba_o_rank(_POR_EXECUCAO)
        log.info(
            "fama_sweep", pedidas=0, julgadas=0,
            ranqueadas=ranqueadas, motivo="nada_pendente",
        )
        return {"pedidas": 0, "julgadas": 0, "ranqueadas": ranqueadas}

    # ⚠️ ENVELOPES, PORQUE `vereditos_de` FALA ESSA LÍNGUA. Reconstruir aqui é
    # o mesmo que `envelope_from_stored_song` faz na leitura; o que importa
    # para o veredito é o par (artista, título), e é o que a chave já tem.
    envelopes = _envelopes_de(pendentes)
    if not envelopes:
        return {"pedidas": len(pendentes), "julgadas": 0}

    julgadas = 0
    for i in range(0, len(envelopes), _LOTE):
        bloco = envelopes[i:i + _LOTE]
        try:
            # ⚠️ `julgar_faltantes=True` — É O PONTO INTEIRO DESTA VARREDURA.
            # O caminho quente passa `False` porque tem 2,5s; aqui não há
            # ouvinte esperando, e a pergunta é justamente o trabalho.
            vereditos = await fame.vereditos_de(bloco, julgar_faltantes=True)
        except Exception as exc:  # noqa: BLE001 - um lote ruim não para a sweep
            log.warning("fama_sweep_lote_falhou", error=type(exc).__name__)
            continue
        julgadas += sum(1 for v in vereditos.values() if v is not None)

    # ⚠️ O SEGUNDO PASSO RODA SEMPRE, inclusive quando o primeiro não teve o
    # que julgar — que é o estado NORMAL hoje (`_sem_veredito_valido` devolve
    # zero). Amarrá-lo ao primeiro o deixaria inerte pelo mesmo motivo que o
    # rank ficou em 18,7%.
    ranqueadas = await _carimba_o_rank(_POR_EXECUCAO)

    log.info(
        "fama_sweep",
        pedidas=len(pendentes), julgadas=julgadas, ranqueadas=ranqueadas,
    )
    return {
        "pedidas": len(pendentes),
        "julgadas": julgadas,
        "ranqueadas": ranqueadas,
    }


async def _carimba_o_rank(limite: int) -> int:
    """O SEGUNDO PASSO: grava `rankNoArtista` em quem já tem veredito.

    ⚠️ SEM ISTO O DEGRAU DO MEIO DA FÓRMULA É INERTE em 81% do índice, e a
    fila desempata 29 famosas no sorteio.

    ⚠️ CHAMA O GRAVADOR DIRETO, E NÃO `vereditos_de`. Passar por lá funcionaria
    — a guarda `if tabelas:` dispara o mesmo gravador — mas pagaria uma segunda
    leitura de `fatos_de` para responder uma pergunta (o veredito) que estas
    linhas JÁ têm gravada. Aqui o trabalho é só o rank.

    ⚠️ CUSTO ZERO DA COTA DE BUSCA, que é o que torna a carona legítima. As
    tabelas vêm do Last.fm, sem teto diário e cacheado 7 dias; `search.list`
    (100 chamadas/dia no produto INTEIRO) não é tocado. MEDIDO: 9.549 linhas
    alvo, 2.362 artistas, ~93 artistas por execução de 500 — 20 execuções
    cobrem tudo, uma por dia.

    ⚠️ E NÃO REESCREVE QUEM JÁ TEM. `grava_o_rank_que_falta` pula a linha cujo
    `rankNoArtista` existe, e `fatos_de` projeta o campo (`CAMPOS_DA_MUSICA`),
    então a guarda lê valor de verdade em vez de achar que falta em todas.

    Nunca levanta: sem rank a fila fica como está.
    """
    from hearqa_ai.home.discovery import fame

    try:
        alvo = await _com_veredito_sem_rank(limite)
    except Exception as exc:  # a varredura falha, o app não
        log.warning("fama_rank_selecao_falhou", error=type(exc).__name__)
        return 0
    if not alvo:
        return 0

    envelopes = _envelopes_de(alvo)
    if not envelopes:
        return 0

    feitas = 0
    for i in range(0, len(envelopes), _LOTE):
        bloco = envelopes[i:i + _LOTE]
        try:
            tabelas = await fame.tables_for(bloco)
            if not tabelas:
                continue
            chaves = {id(e): fame.chave_de(e) for e in bloco}
            validas = [k for k in chaves.values() if k]
            guardado = await song_store.fatos_de(validas)
            feitas += await fame.grava_o_rank_que_falta(
                bloco, chaves, guardado, tabelas
            )
        except Exception as exc:  # um lote ruim não para a sweep
            log.warning("fama_rank_lote_falhou", error=type(exc).__name__)
            continue
    return feitas


__all__ = ["run_sweep"]
