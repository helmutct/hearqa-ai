"""As métricas de qualidade de uma estação, POR ESTÁGIO.

POR QUE POR ESTÁGIO
===================
Pedido do fundador: *"se cada estágio é avaliado fica mais fácil apontar locais
de erro e melhorias"*. Um número só diz QUE piorou; um número por estágio diz
ONDE. As quatro etapas são as do pipeline real:

    1. SEMENTE     `_build_seed_set`  — de quem vamos buscar música?
    2. CANDIDATOS  `_from_fanout`     — o que os provedores ofereceram?
    3. ESCRITA     `station_pool.save`— o que guardamos no banco?
    4. FILA        `_spaced`          — o que o ouvinte recebeu?

⚠️ TODA MÉTRICA DECLARA SEU DENOMINADOR
=======================================
Cada uma devolve `Metrica(valor, n, abstidos)` — nunca um float solto. Uma
proporção medida sobre 3 de 200 faixas não é veredicto, e este repositório tem
histórico de tomar amostra por medição (`hearqa-nine-songs-is-not-a-corpus`).

⚠️ E ABSTENÇÃO NÃO É REPROVAÇÃO
===============================
`fame_rate` e `fame_abstention_rate` são SEPARADOS, sempre. Um artista que o
Last.fm não conhece não é um artista ruim — Yo-Yo Ma tem 60 ouvintes lá, Shreya
Ghoshal 185. Dobrar a abstenção dentro do numerador daria a quem "melhora o
número" um incentivo direto a apagar repertório não-anglófono, que é exatamente
o overfit que este produto recusa.

⚠️ E NÃO HÁ NOTA COMPOSTA
=========================
Uma soma ponderada convida a mexer nos pesos até o número andar. A saída é uma
tabela por semente com a linha agregada declarando sobre quantas ela fala.
"""

from __future__ import annotations

import collections
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from hearqa_ai.home.discovery import identity

__all__ = [
    "Metrica",
    "artist_concentration",
    "canon_coverage",
    "canon_musicas",
    "credit_variant_rate",
    "fame",
    "genre_share",
    "queue_fullness",
    "repertoire_rate",
    "song_repeat_rate",
    "tier0_rate",
    "titulo_normalizado",
]


@dataclass(frozen=True)
class Metrica:
    """Um valor, o tamanho da amostra, e quantos não deram para julgar.

    `valor is None` significa SEM SINAL — a métrica se recusa a responder, que é
    diferente de responder zero.
    """

    valor: float | None
    n: int
    abstidos: int = 0
    #: O que a proporção esconde: os NOMES por trás dela. Uma métrica que só
    #: devolve `0.33` obriga quem lê a adivinhar de quantos e quais — e nomear
    #: é o que transforma um número em uma ação ("faltou Luiz Gonzaga").
    detalhe: dict[str, Any] | None = None

    def __str__(self) -> str:
        if self.valor is None:
            return f"——(n={self.n}, abst={self.abstidos})"
        return f"{self.valor:.2f}(n={self.n}" + (
            f", abst={self.abstidos})" if self.abstidos else ")"
        )


#: Acima disto a métrica de fama SE CALA. Metade da amostra sem tabela não é uma
#: estação ruim — é uma cena que o Last.fm não cobre, e pontuá-la puniria
#: qawwali, enka e forró por existirem.
_ABSTENCAO_MAXIMA = 0.5


def titulo_normalizado(env: Any) -> str:
    """A música que esta gravação É, ignorando embalagem e quem tocou.

    ⚠️ MEDIDO POR TÍTULO, DE PROPÓSITO. A chave do produto é `song_key`
    (`artista|título`), e é exatamente por isso que 277 de 278 duplicatas passam:
    trocar o intérprete zera o contador. Uma métrica com a MESMA chave do defeito
    não enxerga o defeito.
    """
    artista = getattr(env, "subtitle", None) or ""
    limpo = identity.clean_title(getattr(env, "title", "") or "", artist=artista)
    dobrado = unicodedata.normalize("NFKD", limpo.lower())
    dobrado = "".join(c for c in dobrado if not unicodedata.combining(c))
    # ⚠️ QUALQUER ESCRITA, e não só `a-z0-9`. O padrão anterior era
    # `[^a-z0-9]+`, que APAGA todo caractere não-latino: 「白い海峡」,
    # `Αργοσβήνεις μόνη` e `اللي` normalizavam para STRING VAZIA, e chave vazia
    # é descartada por `_grupos_repetidos`.
    #
    # O efeito medido: `song_repeat_rate` devolvia 0% para uma fila de `enka`
    # que servia a MESMA música duas vezes. A métrica não estava errando por
    # pouco — ela era CEGA em toda cena não-latina, que é exatamente o viés
    # anglófono que este produto recusa.
    #
    # `str.isalnum()` cobre letra e dígito de qualquer escrita sem nomear
    # idioma nenhum; o espaço some junto porque em CJK ele é decorativo
    # (`大月みやこ` e `大月 みやこ` são o mesmo ato) e em latim dois títulos que
    # só diferem por espaço já são a mesma música.
    return " ".join("".join(
        c if c.isalnum() else " " for c in dobrado
    ).split())


def _chave_artista(env: Any) -> str:
    return identity.artist_key(identity.artist_of(env)) or ""


# ─── Estágio 1 · SEMENTE ─────────────────────────────────────────────────────


# ─── Estágio 2 · CANDIDATOS ──────────────────────────────────────────────────


def tier0_rate(envelopes: Iterable[Any], query: str) -> Metrica:
    """A fatia que o próprio `_rank` já classificou como fundo do poço.

    Reusa `_is_cover` / `_looks_untrustworthy` / `_DERIVATIVE_RX` do
    `search.py` — os classificadores que já decidem a ordenação. A métrica NÃO
    inventa régua nova: ela só conta o que o produto já sabe rejeitar, o que a
    torna automaticamente neutra a gênero, país e idioma.
    """
    from hearqa_ai.home.discovery.search import (
        _DERIVATIVE_RX,
        _is_cover,
        _looks_untrustworthy,
    )

    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0)
    n = 0
    for env in itens:
        t = getattr(env, "title", "") or ""
        if _is_cover(t, query) or _looks_untrustworthy(t) or _DERIVATIVE_RX.search(t):
            n += 1
    return Metrica(n / len(itens), len(itens))


# ─── Estágio 3 · ESCRITA ─────────────────────────────────────────────────────


#: Até que posição na tabela do artista uma faixa conta como conhecida.
#:
#: ⚠️ O MESMO NÚMERO das outras duas peças que fazem esta pergunta
#: (`coverage.HITS_ATE`, `named_seeds._RANK_QUE_VALE_COMPRAR`), e um teste
#: prende isso: a medição não pode aprovar o que a compra recusa.
#:
#: E é uma POSIÇÃO, nunca um piso de ouvintes — `lastfm.py:700` registra que
#: todo limiar absoluto testado rejeitou Yo-Yo Ma (60 ouvintes) e Shreya
#: Ghoshal (185).
_RANK_CONHECIDO = 10

#: O rank de quem não está na tabela: pior que qualquer posição real.
_FUNDO = 10**6


def fame(
    envelopes: Iterable[Any], tabelas: dict[str, dict[str, int]]
) -> tuple[Metrica, Metrica]:
    """`(fame_rate, fame_abstention_rate)` — SEMPRE os dois, nunca um só.

    `fame_rate` é medido **apenas sobre o que dá para julgar**: faixas cujo
    artista tem tabela no Last.fm. As outras entram em `fame_abstention_rate`.

    ⚠️ POR QUE SEPARADOS, e esta é a decisão anti-overfit mais importante do
    arquivo. Dobrar a abstenção no numerador faria uma estação de qawwali
    perfeita pontuar 5%, e daria a quem quer "subir o número" o incentivo direto
    de apagar todo repertório que o Last.fm não cataloga — que é a maior parte do
    mundo não-anglófono. Com abstenção acima de `_ABSTENCAO_MAXIMA` a fama se
    CALA (`valor is None`) em vez de reprovar.

    ⚠️ E O RANK É DENTRO DO PRÓPRIO ARTISTA, nunca um piso global de ouvintes:
    `lastfm.py:700` registra que todo limiar absoluto testado rejeitou Yo-Yo Ma
    (60 ouvintes) e Shreya Ghoshal (185).
    """
    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0), Metrica(None, 0)

    julgaveis = 0
    reconhecidas = 0
    for env in itens:
        chave = _chave_artista(env)
        tabela = tabelas.get(chave) or {}
        if not tabela:
            continue  # abstenção: sem tabela não há veredicto
        julgaveis += 1
        titulo = titulo_normalizado(env)
        musica = identity.musica_do_titulo(titulo, set(tabela)) if titulo else None
        # ⚠️ A POSIÇÃO, E NÃO O PERTENCIMENTO — e esta linha é a razão de a
        # métrica ter mentido durante toda uma sessão de investigação.
        #
        # Ela perguntava "o título está na tabela?", e a tabela tem 200 nomes:
        # o rank 0 e o rank 199 contavam igual. Medido, três faixas do Bon
        # Jovi — "Livin' on a Prayer" (rank 0), "Misunderstood" (17) e "These
        # Days" (22) — davam **fama = 1.0**, enquanto duas delas têm 8% e 6%
        # dos ouvintes da primeira.
        #
        # Era por isso que o relatório dizia "✅ 20 das 20 são hits do artista"
        # sobre uma fila que o fundador ouvia e reprovava. A métrica media
        # ARTISTA CERTO; ele pedia MÚSICA CERTA.
        #
        # `_RANK_CONHECIDO` é a mesma constante de `coverage.HITS_ATE` e
        # `named_seeds._RANK_QUE_VALE_COMPRAR`: as três respondem "isto é um
        # hit dele?" e divergir faria a medição aprovar o que a compra recusa.
        if musica is not None and tabela.get(musica, _FUNDO) < _RANK_CONHECIDO:
            reconhecidas += 1

    abstidos = len(itens) - julgaveis
    taxa_abst = Metrica(abstidos / len(itens), len(itens))
    if not julgaveis or abstidos / len(itens) > _ABSTENCAO_MAXIMA:
        return Metrica(None, len(itens), abstidos=abstidos), taxa_abst
    return Metrica(reconhecidas / julgaveis, julgaveis, abstidos=abstidos), taxa_abst


def _grupos_repetidos(envelopes: list[Any]) -> dict[str, list[Any]]:
    """Agrupa por título, em QUALQUER escrita.

    ⚠️ A MÉTRICA MENTIA EM CENA NÃO-LATINA. Medido numa fila de `enka` de
    partida fria: `song_repeat_rate` devolvia 0% enquanto a fila servia
    「白い海峡」 duas vezes (`大月みやこ` e `大月 みやこ`, diferença de UM
    espaço) e `GET ALONG WITH YOU` duas.

    A CAUSA estava em `titulo_normalizado`, que apagava todo caractere
    não-latino e devolvia string VAZIA para japonês, grego e árabe — e chave
    vazia é descartada aqui. ⚠️ A correção fica na MÉTRICA e não em
    `identity.normalise`, que decide chave de banco: lá mudar a normalização
    mudaria a identidade de linhas já gravadas.

    A transliteração continua invisível (`Argosvinis Moni` vs
    `Αργοσβήνεις μόνη`) — ver o registro; custa ~1 vaga em 20 e o índice real
    não tem o caso.
    """
    grupos: dict[str, list[Any]] = collections.defaultdict(list)
    for env in envelopes:
        # ⚠️ SEM O ESPAÇO **AQUI**, e não em `titulo_normalizado`: a fama
        # compara o título com a tabela real do Last.fm (`musica_do_titulo`),
        # onde o espaço separa palavras de verdade. Tirá-lo lá zerava a fama.
        # No agrupamento ele só atrapalha: `大月みやこ` e `大月 みやこ` são o
        # mesmo ato, e "SoWhat"/"So What" a mesma música.
        chave = titulo_normalizado(env).replace(" ", "")
        if chave:
            grupos[chave].append(env)
    return {k: v for k, v in grupos.items() if len(v) > 1}


def song_repeat_rate(envelopes: Iterable[Any]) -> Metrica:
    """A fatia das vagas ocupada por uma gravação de música já presente."""
    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0)
    extras = sum(len(v) - 1 for v in _grupos_repetidos(itens).values())
    return Metrica(extras / len(itens), len(itens))


#: ⚠️ UMA REGRA, E ELA MORA EM `identity` (L0). Nasceu aqui, na MEDIÇÃO,
#: enquanto a fila e o pool deduplicavam por outra regra — e consertar a
#: métrica não consertava a fila. Ver `identity.mesmo_ato`.
_mesmo_ato = identity.mesmo_ato


def _particiona_repeticoes(
    envelopes: list[Any], tabelas: dict[str, dict[str, int]]
) -> tuple[int, int]:
    """`(variantes_de_credito, repertorio_real)` em vagas excedentes."""
    variante = repertorio = 0
    for grupo in _grupos_repetidos(envelopes).values():
        chaves = [_chave_artista(e) for e in grupo]
        vistos: list[str] = []
        for k in chaves:
            if any(_mesmo_ato(k, v, tabelas) for v in vistos):
                variante += 1
            else:
                vistos.append(k)
        repertorio += len(vistos) - 1
    return variante, repertorio


def credit_variant_rate(
    envelopes: Iterable[Any], tabelas: dict[str, dict[str, int]] | None = None
) -> Metrica:
    """Repetições que são o MESMO artista recreditado. **Deve ir a zero.**"""
    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0)
    variante, _ = _particiona_repeticoes(itens, tabelas or {})
    return Metrica(variante / len(itens), len(itens))


def repertoire_rate(
    envelopes: Iterable[Any], tabelas: dict[str, dict[str, int]] | None = None
) -> Metrica:
    """Repetições de INTÉRPRETES distintos. ⚠️ **Não pode ir a zero.**

    As 8 versões de "Windows" (Chick Corea, Gary Burton, Joe Pass, Bobby
    McFerrin) e as 9 de "Carta ao Tom 74" são o repertório do gênero, não lixo.
    Este par com `credit_variant_rate` existe para que "consertar duplicata" não
    vire "apagar jazz e samba": uma queda AQUI é regressão, não melhora.
    """
    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0)
    _, repertorio = _particiona_repeticoes(itens, tabelas or {})
    return Metrica(repertorio / len(itens), len(itens))


def artist_concentration(envelopes: Iterable[Any]) -> Metrica:
    """A maior fatia de um artista só. `n` é o número de artistas distintos."""
    itens = list(envelopes)
    if not itens:
        return Metrica(None, 0)
    c = collections.Counter(_chave_artista(e) for e in itens)
    c.pop("", None)
    if not c:
        return Metrica(None, 0, abstidos=len(itens))
    return Metrica(c.most_common(1)[0][1] / len(itens), len(c))


# ─── Estágio 4 · FILA ────────────────────────────────────────────────────────


def queue_fullness(fila: Iterable[Any], limite: int) -> Metrica:
    """⚠️ O CONTRAPESO. Sem ele toda métrica acima é maximizada entregando MENOS.

    Uma queda aqui é regressão mesmo que tudo mais suba: uma estação de 6 faixas
    perfeitas não é uma estação.
    """
    n = len(list(fila))
    return Metrica(min(1.0, n / limite) if limite else None, n)


def genre_share(fila: Iterable[Any], artistas_da_tag: Iterable[str]) -> Metrica:
    """A fatia da fila que pertence à cena pedida.

    ⚠️ JULGA O ARTISTA, NÃO A FAIXA — e este é o limite que a métrica não
    consegue passar hoje.

    Medido em produção: uma estação de `forró` serviu "Pabllo Vittar - K.O.",
    que é pop. E TODOS os degraus estavam certos isoladamente: ela ESTÁ na tag
    `forro` do Last.fm (posição 53 de 100, dentro do alcance de rotação de 60),
    e "K.O." É um hit dela, então o filtro de fama aprovou. O app pergunta
    "quais as músicas mais tocadas deste artista?" — globalmente. Para Luiz
    Gonzaga isso dá forró; para uma artista pop que gravou forró uma vez, dá
    pop.

    ⚠️ E A VIA ÓBVIA NÃO FUNCIONA. `track.gettoptags` responderia "que gênero é
    ESTA música", e medido contra a API real ele cobre 1 de 6 casos — só
    "Bohemian Rhapsody". "Asa Branca", "Enter Sandman", "O Sol Nascerá",
    "Allah Hoo" e "K.O." devolvem TODOS lista vazia. Um sinal que só existe
    para rock anglófono é o viés que este produto recusa, não a solução.

    Então a métrica mede o que dá para medir com honestidade, e quem lê precisa
    saber que ela não separa "artista do gênero" de "faixa do gênero".

    ⚠️ SUBESTIMA DE PROPÓSITO, e um número baixo é MOTIVO PARA OLHAR, NUNCA
    VEREDICTO — o aviso vem junto de `scripts/audit_pool_relevance.py`, que mediu
    `qawwali|pk|ur` em 5% estando correto e `pagode|br|` em 27% idem. Reusa os
    mesmos guardas: uma tag com menos de `_TAG_MIN_LISTED` artistas não é
    autoridade e a métrica se cala.
    """
    itens = list(fila)
    listados = {identity.artist_key(a) for a in artistas_da_tag if a}
    listados.discard("")
    if len(itens) < _MIN_FAIXAS or len(listados) < _TAG_MIN_LISTED:
        return Metrica(None, len(itens), abstidos=len(itens))
    dentro = sum(1 for e in itens if _chave_artista(e) in listados)
    return Metrica(dentro / len(itens), len(itens))


#: Uma tag com menos artistas que isto não é autoridade sobre o que pertence a
#: ela. Calibrado em `scripts/audit_pool_relevance.py:88`: gêneros reais
#: devolvem 100 ("samba", "jazz", "qawwali"), enquanto "pop hits" devolve 2 e
#: "rock classics" devolve 0 — essas são frases de busca, não gêneros.
_TAG_MIN_LISTED = 20

#: Abaixo disto a fila é curta demais para julgar por proporção — um punhado de
#: faixas erra a lista por acaso. Idem `audit_pool_relevance.py:82`.
_MIN_FAIXAS = 8

#: Quantos nomes do topo da cena contam como "o cânone". A tag já vem ordenada
#: por popularidade DENTRO do gênero, então os primeiros são os que qualquer
#: ouvinte do estilo reconhece. Doze é a mesma janela que
#: `policy.GENRE_ARTIST_WINDOW` usa para semear — a fila deveria vir de lá.
_CANONE = 12


def canon_coverage(
    fila: Iterable[Any], artistas_da_tag: Iterable[str]
) -> Metrica:
    """Quantos dos artistas CANÔNICOS da cena a fila alcançou.

    ⚠️ `artistas_da_tag` É A TAG DO LAST.FM, NÃO O CÂNONE DA CENA.
    `lastfm.tag_top_artists` devolve quem o provedor ASSOCIA à tag, sem filtro
    de gênero nenhum — a tag `sertanejo` lista **Pabllo Vittar**. Quem lê o
    resultado desta função como "o cânone que falta" erra, e foi o que
    aconteceu: o relatório apresentou uma cantora pop como sertanejo ausente.
    O nome da métrica promete cânone; o dado entrega tag. Rotule como TAG.

    ⚠️ A PERGUNTA QUE FALTAVA, e nenhuma das outras responde:

        "quem gosta de forró vai ver essa lista e identificar como o melhor
         que existe?"

    `genre_share` diz se a fila é DO gênero; esta diz se ela tem o que o gênero
    tem de melhor. São coisas diferentes, e uma fila pode passar na primeira e
    falhar feio na segunda.

    MEDIDO numa estação de forró real: 40% on-genre, zero repetição, zero
    cover — todas as métricas aprovando — e apenas **2 dos 12 canônicos**
    (Calcinha Preta e Banda Magníficos). Faltavam Luiz Gonzaga, Dominguinhos,
    Falamansa, Alceu Valença, Mastruz com Leite, Flávio José. Uma seleção do
    meio da lista, não o cânone.

    ⚠️ E É RELATIVO À CENA, não a um gosto: a tag vem ordenada por popularidade
    DENTRO do gênero, então "o topo" é o topo daquele mundo — de Mozart a
    Khaled a Marília Mendonça. Nenhuma lista escrita à mão, que envelheceria e
    codificaria a preferência de uma pessoa.

    Abstém quando a tag não é autoridade — mesmo guarda de `genre_share`.
    """
    itens = list(fila)
    listados = [a for a in artistas_da_tag if a]
    if len(itens) < _MIN_FAIXAS or len(listados) < _TAG_MIN_LISTED:
        return Metrica(None, len(itens), abstidos=len(itens))
    # ⚠️ POR NOME, e não só a proporção. "0.33" não diz de quantos, nem quais,
    # nem QUEM FALTOU — e é o nome que faz alguém agir: "faltou Luiz Gonzaga"
    # é acionável, "0.33" não é.
    topo = [a for a in listados[:_CANONE] if identity.artist_key(a)]
    if not topo:
        return Metrica(None, len(itens), abstidos=len(itens))
    na_fila = {_chave_artista(e) for e in itens}
    presentes = [a for a in topo if identity.artist_key(a) in na_fila]
    ausentes = [a for a in topo if identity.artist_key(a) not in na_fila]
    return Metrica(
        len(presentes) / len(topo), len(topo),
        detalhe={"presentes": presentes, "ausentes": ausentes},
    )


def canon_musicas(
    fila: Iterable[Any], musicas_da_tag: Iterable[tuple[str, str]]
) -> Metrica:
    """Quantas das MÚSICAS canônicas da cena a fila alcançou.

    ⚠️ A COMPANHEIRA DE `canon_coverage`, E A QUE O PRODUTO PEDE. Aquela conta
    ARTISTAS, e por isso não vê a única coisa que o fundador repete: "o
    objetivo é MÚSICA famosa, não artista famoso".

    MEDIDO — uma fila de 20 faixas com os 20 artistas canônicos de
    `classic rock` e títulos INVENTADOS ("Deep Cut 0", "Deep Cut 1", …):

        canon_coverage   1.0    <- nota máxima
        canon_musicas    0.0    <- o que a fila realmente vale

    As duas ficam, e ficam JUNTAS: `canon_coverage` responde "a cena está
    representada?" e esta responde "são as músicas que ela reconhece?". Uma
    fila pode passar na primeira e falhar feio na segunda, que é exatamente o
    estado que este projeto passou a semana consertando.

    ⚠️ POR NOME, e não só a proporção — mesma razão de `canon_coverage`:
    "faltou Asa Branca" é acionável, "0.33" não é.

    Abstém quando a tag não é autoridade, com a mesma guarda das outras.
    """
    itens = list(fila)
    listadas = [(a, t) for a, t in musicas_da_tag if a and t]
    if len(itens) < _MIN_FAIXAS or len(listadas) < _TAG_MIN_LISTED:
        return Metrica(None, len(itens), abstidos=len(itens))
    topo = listadas[:_CANONE_DE_MUSICAS]
    if not topo:
        return Metrica(None, len(itens), abstidos=len(itens))

    def _chave(artista: str, titulo: str) -> str:
        return identity.song_key(artista, titulo)

    na_fila = {
        _chave(_nome_do_ato(e), getattr(e, "title", "") or "") for e in itens
    }
    na_fila.discard("")
    presentes = [
        f"{a} — {t}" for a, t in topo if _chave(a, t) in na_fila
    ]
    ausentes = [
        f"{a} — {t}" for a, t in topo if _chave(a, t) not in na_fila
    ]
    return Metrica(
        len(presentes) / len(topo), len(topo),
        detalhe={"presentes": presentes, "ausentes": ausentes},
    )


def _nome_do_ato(envelope: Any) -> str:
    """O artista deste envelope — o CANAL não é o artista.

    Reusa `identity.artist_of`, a mesma regra que o índice usa para a chave;
    reimplementá-la criaria a segunda resposta para a mesma pergunta.
    """
    try:
        return identity.artist_of(envelope)
    except Exception:  # noqa: BLE001 - uma métrica nunca derruba a medição
        return getattr(envelope, "subtitle", "") or ""


#: Quantas músicas do topo da cena contam como o cânone dela. VINTE, que é a
#: fila: o produto entrega 20, então "a fila trouxe as 20 que a cena
#: reconhece?" é literalmente a pergunta do produto. `canon_coverage` usa 12
#: porque conta ARTISTAS, e uma fila de 20 não cabe 20 artistas distintos sem
#: quebrar a variedade.
_CANONE_DE_MUSICAS = 20


#: Formas que NÃO são uma faixa de música, em qualquer idioma que as use na
#: forma latina. Deliberadamente curto: é uma rede para o scorecard ver o que
#: passou, não um filtro de produto — o repo já deletou duas listas de palavras
#: por serem cegas em 2 dos 8 locales.
_NAO_E_FAIXA = re.compile(
    r"\b(?:top\s*\d+|ranked|tiny\s+desk|interview|entrevista|tutorial|"
    r"documentar(?:y|io)|medley|reaction|react)\b",
    re.IGNORECASE,
)


