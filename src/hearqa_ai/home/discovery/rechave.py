"""Devolve às músicas enterradas a sua própria chave.

O QUE ISTO CONSERTA
===================
Uma busca pelo nome do ARTISTA — o pedido mais comum que existe — gravava a
linha com o título igual ao artista, porque `title` chega como
`_strip_artist(search_query, artist)` e para `"alcione"` não sobra nada a tirar:

    busca 'alcione'         -> chave `s1|alcione|alcione`
    busca 'alcione a loba'  -> chave `s1|alcione|a loba`

E a linha guarda até 8 CANDIDATOS, que são 8 músicas DIFERENTES. Medido no
índice vivo:

    7.299 linhas  ->  309 colididas (4,2%)  ->  2.406 músicas dentro delas
    2.102 (87%) sem chave própria — descobertas com busca paga e inalcançáveis

A ~4 unidades de `search.list` por faixa, é catálogo que custou o recurso
escasso do produto e não responde a uma consulta pelo nome da música.

A escrita já foi consertada (`search._dual_write_song`). Este módulo é a outra
metade: as linhas JÁ GRAVADAS não se curam sozinhas.

⚠️ ZERO COTA DO YOUTUBE. Cada candidato guarda o seu próprio `artist` e
`title`, então `song_key.parts` deriva a chave certa dos dados que já estão na
mesa. É exatamente o caminho que `song_key.py` prescreve — *"a future change to
the key RULE is a rewrite — read, re-key, write — not an orphaning"* — e a
razão de aquele módulo ter insistido em guardar os raws.

⚠️ COPIA, NUNCA MOVE. A linha colidida permanece, e isso é deliberado: ela é
alcançada por um alias (`s1|alcione|alcione` é o destino legítimo da busca
"alcione") e apagá-la quebraria essa leitura para ganhar nada. O que faltava
não era remover a linha errada — era existir a linha certa.

⚠️ E `upsert` MERGEIA. Se a chave própria já existe (304 das 2.406 já existiam),
os candidatos são somados à linha real em vez de sobrescrevê-la.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from hearqa_ai.home.discovery import identity, song_key, song_store
from hearqa_ai.home.discovery.song_key import SONG_PK
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import update_item

log = get_logger(__name__)


def colidiu(sk: str) -> bool:
    """A chave nomeia o artista no lugar da música?

    Lê o SK em vez de recalcular, porque o defeito é sobre o que foi GRAVADO —
    uma linha correta que por acaso derivasse a mesma chave não é um problema a
    consertar.
    """
    partes = (sk or "").split("|")
    return len(partes) >= 3 and bool(partes[1]) and partes[1] == partes[2]


def _sk_de(linha: dict[str, Any]) -> str:
    """A chave da linha, seja qual for o leitor que a trouxe.

    ⚠️ `iter_all` NÃO DEVOLVE `SK` — ele projeta a linha como
    `{songKey, artistKey, titleKey, candidates}`. Uma primeira versão deste
    módulo lia só `SK`, então a varredura encontrou **0 linhas colididas** num
    índice com 309, e os testes passaram porque as linhas do teste eram
    fabricadas por mim com o campo que eu esperava. Um fixture tem de vir de
    quem escreve, ou ele mede a minha expectativa.
    """
    return str(linha.get("SK") or linha.get("songKey") or "")


def rechaveia(linha: dict[str, Any]) -> dict[Any, list[dict[str, Any]]]:
    """`{SongKey: [candidatos]}` para uma linha colidida.

    ⚠️ DEVOLVE O `SongKey`, NÃO A STRING. `song_key.py` proíbe um chamador de
    construir, fatiar ou indexar uma chave — foi assim que três strippers
    diferentes surgiram. O chamador recebe o objeto e o repassa.

    Puro: nenhuma rede, nenhum store. Devolve vazio quando não há nada a
    recuperar — uma linha cujo único candidato já casa com a chave gravada não
    ganha nada com uma cópia.
    """
    sk = _sk_de(linha)
    if not colidiu(sk):
        return {}
    # ⚠️ O ARTISTA VEM DA LINHA, NÃO DO CANDIDATO — e a diferença é a diferença
    # entre recuperar catálogo e poluí-lo.
    #
    # O `artist` de um candidato é frequentemente o nome do CANAL, não do
    # artista. Medido no índice vivo: derivando a chave nova do candidato,
    # **567 das 2.402 (24%) inventavam outro artista** — `Deck` (a gravadora)
    # no lugar de Arlindo Cruz, `Peu Heise` e `Moisés Lourenço` no lugar de
    # 14 Bis, `Salim Sulaiman Music` no lugar de Abida Parveen.
    #
    # Um índice sem TTL guarda isso para sempre, e uma linha atribuída ao
    # artista errado é PIOR que a música enterrada: a enterrada só não aparece,
    # a errada aparece na estação de quem nunca a pediu.
    #
    # A linha colidida já sabe o dono — é a metade da chave que está correta.
    dono = (sk.split("|") + ["", ""])[1]
    if not dono:
        return {}
    saida: dict[Any, list[dict[str, Any]]] = {}
    for c in linha.get("candidates") or []:
        artista = (c.get("artist") or "").strip()
        titulo = (c.get("title") or "").strip()
        if not artista or not titulo:
            continue  # sem os dois não há chave a derivar: abstém
        # O TÍTULO é limpo com o artista do CANDIDATO (é o nome que aparece
        # dentro do título do upload — "Bruno Mars - 24K Magic"), mas a chave
        # é montada com o dono da LINHA.
        limpo = song_key.parts(artista, titulo).title_key
        if not limpo:
            continue
        chave = song_key.parts(dono, limpo)
        if not chave.title_key or chave.sk == sk:
            continue
        saida.setdefault(chave, []).append(c)
    return saida


async def repara(*, limite: int | None = None) -> dict[str, int]:
    """Percorre o índice e dá a cada música enterrada a sua própria linha.

    ⚠️ IDEMPOTENTE: rodar duas vezes escreve as mesmas chaves com os mesmos
    candidatos, e `upsert` mergeia por `videoId`. Uma varredura interrompida
    pode ser simplesmente repetida.
    """
    lidas = colididas = escritas = 0
    for linha in await song_store.iter_all():
        lidas += 1
        recuperado = rechaveia(linha)
        if not recuperado:
            continue
        colididas += 1
        for chave, cands in recuperado.items():
            # ⚠️ A CHAVE QUE `rechaveia` DECIDIU, nunca uma re-derivada aqui.
            #
            # Uma versão anterior reconstruía a chave a partir do candidato —
            # `song_key.parts(cands[0]["artist"], ...)` — e isso desfazia
            # silenciosamente a regra de que o artista vem da LINHA: a gravação
            # ia parar sob o nome do canal (`Deck`, `Peu Heise`), que é
            # exatamente o que `rechaveia` existe para evitar.
            titulo = (cands[0].get("title") or "").strip()
            # ⚠️ O NOME DE EXIBIÇÃO, NUNCA `chave.artist_key`. A chave é dobrada
            # (minúscula, sem acento) e `artistRaw` é o campo que um HUMANO lê —
            # e, mais que isso, é a cópia verbatim de que `song_store.upsert`
            # depende para poder RE-CHAVEAR a linha se a regra mudar. Gravar a
            # chave aqui fechava essa saída e escrevia "acdc" onde deveria estar
            # "AC/DC".
            artista = (cands[0].get("artist") or "").strip() or chave.artist_key
            try:
                await song_store.upsert(
                    chave, cands,
                    artist_raw=artista, title_raw=titulo,
                )
                escritas += 1
            except Exception as exc:  # noqa: BLE001 - uma linha não para a varredura
                log.warning(
                    "rechave_falhou", sk=chave.sk[:60], error=str(exc)[:120]
                )
        if limite and escritas >= limite:
            break
    log.info(
        "rechave_concluida", lidas=lidas, colididas=colididas, escritas=escritas
    )
    return {"lidas": lidas, "colididas": colididas, "escritas": escritas}


#: Uma string com a cara de saída de dobra: minúscula, sem acento, sem
#: pontuação — e com pelo menos uma letra ASCII, para não acusar japonês/coreano.
_SEM_PONTUACAO_RX = re.compile(r"[^\w\s]", re.UNICODE)
_TEM_LETRA_ASCII_RX = re.compile(r"[a-z]")


def _parece_dobrado(s: str) -> bool:
    if not s or s != s.lower():
        return False
    if not _TEM_LETRA_ASCII_RX.search(s):
        return False
    decomposto = unicodedata.normalize("NFD", s)
    if any(unicodedata.combining(c) for c in decomposto):
        return False
    return not _SEM_PONTUACAO_RX.search(s)


def cru_dobrado(linha: dict[str, Any]) -> str | None:
    """O título verdadeiro desta linha, se `titleRaw` guardou a forma dobrada.

    `song_store.upsert` promete que `artistRaw`/`titleRaw` são guardados
    VERBATIM, "so the row can be RE-KEYED if the rule ever changes again" — é a
    saída que permite reescrever a regra da chave sem orfanar nada, e foi ela
    que fez a migração anterior custar zero unidade de YouTube.

    Um escritor gravava ali o título já limpo. MEDIDO antes da correção: 3.283
    linhas (19% do índice), **2.742 escritas nos últimos 7 dias**.

    ⚠️ E ISTO TEM PRAZO. O nome verdadeiro só sobrevive enquanto um candidato o
    carregar, e `refresh_sweep` reescreve `candidates` a cada passagem — 190
    linhas já eram irrecuperáveis quando isto foi medido.

    Devolve `None` quando não há nada a fazer: ou o cru já está cru, ou nenhum
    candidato guarda uma forma melhor. Puro — nenhuma rede, nenhum store.

    ⚠️ O DETECTOR NÃO É PONTO-FIXO DE `normalise`, e a diferença é um bug que
    este arquivo já teve. `normalise` **descarta palavras de ruído** ("official",
    "video"), então `"ac dc thunderstruck official video"` — inegavelmente
    dobrado — não é igual à própria normalização, e a regra ingênua concluía
    "já está verbatim". Aqui a pergunta é se a string TEM A CARA de uma saída de
    dobra: sem maiúscula, sem acento, sem pontuação.

    ⚠️ E EXIGE UMA LETRA ASCII. Medido no índice vivo: sem isso, 8 títulos em
    japonês e coreano (`夏の日の思い出　日野てる子`, `나에게로 떠나는 여행`) são
    lidos como dobrados só por não terem caixa nem pontuação latina — e seriam
    "consertados" para outra string sem nunca terem tido defeito.
    """
    cru = str(linha.get("titleRaw") or "")
    if not _parece_dobrado(cru):
        return None  # ausente, ou já verbatim
    for c in linha.get("candidates") or []:
        titulo = (c.get("title") or "").strip()
        # O candidato serve se NÃO parece dobrado e fala da MESMA música — a
        # dobra dele tem de bater com o que está guardado, senão o "reparo"
        # trocaria o nome por outro.
        if titulo and not _parece_dobrado(titulo):
            if identity.normalise(titulo) == identity.normalise(cru):
                return titulo
    return None


async def repara_o_cru(*, limite: int | None = None) -> dict[str, int]:
    """Devolve a cada linha o título como a fonte o escreveu.

    ⚠️ NÃO RE-CHAVEIA. A chave fica exatamente onde está: `song_key.parts` dobra
    internamente, então o cru não participa dela. Este reparo restaura a CÓPIA
    VERBATIM, que é o que uma futura mudança de regra vai ler.

    Idempotente: uma linha já verbatim é ignorada, então repetir não escreve.
    Zero cota de YouTube — só relê o que já está no banco.
    """
    # ⚠️ `iter_para_reparo`, NUNCA `iter_all` — e a diferença já custou uma
    # varredura inteira. `iter_all` projeta a chave dobrada e NÃO traz
    # `titleRaw`, então esta função devolveu `dobradas=0` sobre 17.022 linhas
    # que continham 3.163 defeitos. Os testes passaram porque os fixtures eram
    # dicionários que eu montei com o campo presente: um dublê tem de vir de
    # quem lê de verdade, ou ele mede a minha expectativa.
    lidas = dobradas = escritas = perdidas = 0
    for linha in await song_store.iter_para_reparo():
        lidas += 1
        cru = str(linha.get("titleRaw") or "")
        if not cru or cru != identity.normalise(cru):
            continue
        dobradas += 1
        verdadeiro = cru_dobrado(linha)
        if not verdadeiro:
            perdidas += 1  # nenhum candidato guarda mais o nome real
            continue
        sk = _sk_de(linha)
        try:
            # ⚠️ ESCRITA PARCIAL, NUNCA `put`. `HOME#SONG` tem dois escritores
            # (os dois apps), então sobrescrever a linha inteira descartaria o
            # que o outro somou entre a nossa leitura e a nossa escrita — é o
            # mesmo motivo pelo qual `refresh_sweep` usa `update_item`.
            await update_item(
                str(linha.get("PK") or SONG_PK),
                sk,
                update_expression="SET titleRaw = :t",
                expression_attribute_values={":t": verdadeiro},
            )
            escritas += 1
        except Exception as exc:  # noqa: BLE001 - uma linha não para a varredura
            log.warning("cru_falhou", sk=sk[:60], error=str(exc)[:120])
        if limite and escritas >= limite:
            break
    log.info(
        "cru_reparado",
        lidas=lidas, dobradas=dobradas, escritas=escritas, perdidas=perdidas,
    )
    return {
        "lidas": lidas, "dobradas": dobradas,
        "escritas": escritas, "perdidas": perdidas,
    }


__all__ = ["colidiu", "cru_dobrado", "rechaveia", "repara", "repara_o_cru"]
