"""A mesma gravação não ocupa duas vagas — e duas músicas homônimas não viram uma.

POR QUE ESTE ARQUIVO EXISTE
===========================
`e_duplicata` responde a pergunta que QUATRO caminhos fazem (fan-out, pool
guardado, contribuição do pool, refil), e cada regra dentro dela nasceu de uma
fila real repetida:

    3x Beatles, 3x Eagles, 3x Beach Boys   duas chaves para a MESMA gravação
    Guns N' Roses "You Could Be Mine" 2x   artista no CANAL de um lado,
                                           no TÍTULO do outro
    "Paloma Ajena" 2x em `cumbia`          `Los Ecos de Beto Cuestas` e
                                           `Los Ecos` — o mesmo ato, dois créditos

⚠️ E O PERIGO ESTÁ NO LADO OPOSTO: dobrar demais APAGA repertório. Dobrar só
pelo título funde o "Hello" de Adele com o de Lionel Richie, e "Windows" deixa
de tocar por Chick Corea E por Joe Pass numa estação de jazz. Cada teste aqui
tem o par que prova a dobra e o par que prova a NÃO-dobra.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import dedupe
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, titulo: str, *, canal: str = "") -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=titulo, subtitle=canal or None,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _lote():
    return set(), set()


class TestAMesmaGravacaoNaoOcupaDuasVagas:
    def test_o_acento_nao_cria_duas_musicas(self) -> None:
        """MEDIDO no catálogo brasileiro: "Marília Mendonça - Infiel" e
        "Marilia Mendonca - Infiel" tocavam as duas na mesma fila."""
        seen, keys = _lote()
        a = _env("yt-1", "Marília Mendonça - Infiel")
        b = _env("yt-2", "Marilia Mendonca - Infiel")

        assert dedupe.e_duplicata(a, seen, keys) is False
        assert dedupe.e_duplicata(b, seen, keys) is True

    def test_o_mesmo_ato_com_dois_creditos_dobra(self) -> None:
        """`Los Ecos de Beto Cuestas` e `Los Ecos`, mesma "Paloma Ajena" —
        duas das vinte vagas de `cumbia` para a mesma gravação."""
        seen, keys = _lote()
        a = _env("yt-1", "Los Ecos de Beto Cuestas - Paloma Ajena")
        b = _env("yt-2", "Los Ecos - Paloma Ajena")

        assert dedupe.e_duplicata(a, seen, keys) is False
        assert dedupe.e_duplicata(b, seen, keys) is True

    def test_o_reupload_dobra_contra_a_ancora(self) -> None:
        """O artista está no CANAL de um lado e no TÍTULO do outro; sem a
        âncora, a mesma gravação recebe duas chaves e toca duas vezes.

        ⚠️ O FIXTURE PRECISA DE UM CANAL ESTRANHO, e a primeira versão deste
        teste não tinha. Com `convar HUN` no subtitle mas o nome do artista no
        título, `artist_of` resolve AMBOS para "Guns N' Roses" — as chaves
        ficam idênticas e a dobra pela CHAVE pega o par antes da âncora. O
        teste passava sem nunca exercitar o que afirmava: apagar a âncora
        inteira deixava tudo verde (mutação sobrevivente).

        MEDIDO, com um canal que `artist_of` realmente adota:

            oficial   key='guns n roses|you could be mine'
            reupload  key='rockvault|guns n roses you could be mine'
            mesmo_ato('guns n roses', 'rockvault') = False
            clean_title(âncora) = 'you could be mine' nos DOIS

        Chaves diferentes e atos diferentes: só a âncora pode fundir.
        """
        seen, keys = _lote()
        oficial = _env("yt-1", "You Could Be Mine", canal="Guns N' Roses - Topic")
        copia = _env("yt-2", "Guns N' Roses You Could Be Mine", canal="RockVault")

        assert dedupe.e_duplicata(oficial, seen, keys, anchor="Guns N' Roses") is False
        assert dedupe.e_duplicata(copia, seen, keys, anchor="Guns N' Roses") is True


class TestDuasMusicasHomonimasNaoViramUma:
    """⚠️ O LADO QUE APAGA REPERTÓRIO — e a primeira versão da dobra por âncora
    fez exatamente isto."""

    def test_hello_de_adele_e_de_lionel_richie_convivem(self) -> None:
        seen, keys = _lote()
        adele = _env("yt-1", "Adele - Hello")
        lionel = _env("yt-2", "Lionel Richie - Hello")

        assert dedupe.e_duplicata(adele, seen, keys, anchor="Adele") is False
        assert dedupe.e_duplicata(lionel, seen, keys, anchor="Adele") is False, (
            "a dobra por âncora apagou uma música de OUTRO artista"
        )

    def test_dois_interpretes_da_mesma_musica_convivem(self) -> None:
        """"Windows" por Chick Corea e por Joe Pass é repertório legítimo."""
        seen, keys = _lote()
        corea = _env("yt-1", "Chick Corea - Windows")
        pass_ = _env("yt-2", "Joe Pass - Windows")

        assert dedupe.e_duplicata(corea, seen, keys) is False
        assert dedupe.e_duplicata(pass_, seen, keys) is False


class TestReivindicaOArtista:
    def test_o_canal_do_proprio_artista_reivindica(self) -> None:
        env = _env("yt-1", "You Could Be Mine", canal="Guns N' Roses - Topic")
        assert dedupe.reivindica_o_artista(env, "Guns N' Roses") is True

    def test_o_nome_no_titulo_reivindica(self) -> None:
        """É assim que um reupload se identifica com o que copiou."""
        env = _env("yt-1", "Guns N' Roses - You Could Be Mine", canal="convar HUN")
        assert dedupe.reivindica_o_artista(env, "Guns N' Roses") is True

    def test_outro_artista_nao_reivindica(self) -> None:
        env = _env("yt-1", "Metallica - Enter Sandman", canal="Metallica")
        assert dedupe.reivindica_o_artista(env, "Guns N' Roses") is False

    def test_sem_artista_nao_reivindica(self) -> None:
        assert dedupe.reivindica_o_artista(_env("yt-1", "x"), "") is False


class TestADobraPelaChaveEOTIMIZACAONaoVeredito:
    """⚠️ MEDIDO, e é por isso que NÃO existe teste exigindo veredito dela.

    `if key and key in seen_song_keys: return True` parece uma quarta regra,
    mas não decide nada sozinha: duas chaves iguais implicam a MESMA string de
    artista dobrada, e `mesmo_ato(x, x)` é sempre `True` — então a dobra por
    "mesmo ato" cobre exatamente o mesmo terreno.

        mesmo_ato('adele','adele') = mesmo_ato('10cc','10cc') = True

    O valor dela é CUSTO: um lookup O(1) no lugar de até 20 comparações com
    `mesmo_ato` a cada faixa avaliada.

    Um teste que exigisse veredito DIFERENTE ao removê-la estaria afirmando
    algo falso — e foi tentando escrevê-lo que se descobriu a natureza da
    linha. Fica registrado aqui para o próximo leitor não repetir a tentativa.
    """

    def test_o_veredito_nao_muda_sem_o_curto_circuito(self) -> None:
        """A mesma gravação é duplicata pelos dois caminhos."""
        seen, keys = _lote()
        a = _env("yt-1", "Queen - Bohemian Rhapsody")
        b = _env("yt-2", "Queen - Bohemian Rhapsody")

        assert dedupe.e_duplicata(a, seen, keys) is False
        assert dedupe.e_duplicata(b, seen, keys) is True


class TestEEUmPassoDeReivindicacao:
    def test_a_faixa_aceita_entra_nos_conjuntos(self) -> None:
        """⚠️ A função MUTA os dois conjuntos — é isso que a torna o passo de
        "reivindicar", e é por isso que ela não mora em `identity`."""
        seen, keys = _lote()
        env = _env("yt-1", "Queen - Bohemian Rhapsody")

        assert dedupe.e_duplicata(env, seen, keys) is False
        assert "yt-1" in seen, "a faixa aceita não foi reivindicada"
        assert keys, "a chave da música não entrou no conjunto"
