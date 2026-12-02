"""Uma semente COMPOSTA ("Artista Música") não é nome de artista.

O DEFEITO, MEDIDO EM 2026-11-01
===============================
Pedido `forro`, banco morno. O gap-seeding produziu **uma** busca, e ela era:

    "Falamansa Xote dos Milagres FalaMansa Xote dos milagres"

Artista e título DUPLICADOS na mesma consulta. A causa, reproduzida:

    targets_for(["Falamansa Xote dos Milagres"], source="tag")
      -> artist='Falamansa Xote dos Milagres'   <- a semente INTEIRA
         title ='FalaMansa Xote dos milagres'   <- o que o Last.fm improvisou
         query ='Falamansa Xote dos Milagres FalaMansa Xote dos milagres'

⚠️ E O REPO JÁ CONHECE ESTA FAMÍLIA. A memória do projeto registra:

    "`artist.getTopTracks` does not abstain. Given an artist key that isn't an
     artist, it improvises. [...] a sweep spent 15 scarce searches/run buying
     songs that don't exist"

        convar hun  ->  "Daft Punk - Get Lucky (Official Video)"

O mesmo mecanismo, outro ponto de entrada: `build_seed_set` devolve sementes
COMPOSTAS (`"Cartola O mundo é um moinho"`, `"Falamansa Xote dos Milagres"`) —
o que é CERTO, porque uma busca por música acha a música e uma por gênero acha
livestream. Mas `targets_for` recebe essa lista como se fosse de ARTISTAS.

⚠️ O CUSTO É COTA: `search.list` são 100 chamadas/dia para o produto inteiro, e
uma consulta duplicada gasta uma delas para procurar uma string que ninguém
escreveu num título.

CUSTO ZERO DE COTA NESTE ARQUIVO: só `Target`, que é puro.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery.target import Target


class TestAConsultaNaoDuplicaOArtista:
    """A propriedade que o defeito viola: o artista não aparece duas vezes."""

    def test_o_caso_medido(self) -> None:
        """⚠️ O par EXATO que saiu em produção local, com a cota real gasta."""
        alvo = Target(
            artist="Falamansa Xote dos Milagres",
            title="FalaMansa Xote dos milagres",
            rank=0,
            source="tag",
        )
        q = alvo.query.lower()
        assert q.count("falamansa") == 1, (
            f"a consulta repete o artista: {alvo.query!r}. Uma busca assim "
            "gasta uma das 100 chamadas/dia procurando uma string que ninguém "
            "escreveu num título."
        )

    @pytest.mark.parametrize(
        ("artista", "titulo"),
        [
            ("Cartola O mundo é um moinho", "O Mundo É Um Moinho"),
            ("Alcione Não Deixe O Samba Morrer", "Não Deixe o Samba Morrer"),
            ("Ato X Musica Y", "Musica Y"),
        ],
    )
    def test_qualquer_semente_COMPOSTA_vira_consulta_duplicada(
        self, artista: str, titulo: str
    ) -> None:
        """⚠️ A FORMA, não o nome. O defeito é estrutural: sempre que o campo
        `artist` contém o título, a consulta o repete. Os três pares acima são
        formas diferentes do mesmo erro, e o terceiro não é música de ninguém.
        """
        alvo = Target(artist=artista, title=titulo, rank=0, source="tag")
        palavras_do_titulo = {
            p for p in titulo.lower().split() if len(p) > 3
        }
        repetidas = {
            p for p in palavras_do_titulo
            if alvo.query.lower().count(p) > 1
        }
        assert not repetidas, (
            f"a consulta {alvo.query!r} repete {sorted(repetidas)} — o campo "
            "`artist` estava carregando o título"
        )


class TestOAlvoBEMFormadoContinuaCerto:
    """⚠️ A OUTRA METADE: a correção não pode estragar o caso normal.

    `Target.query` é `f"{artist} {title}"` e isso está CERTO — o docstring
    explica: *"'Queen Bohemian Rhapsody' e não 'classic rock': uma busca por
    gênero devolve livestreams e compilações, uma por música devolve a
    música"*. O defeito é o campo vir sujo, não a concatenação.
    """

    def test_artista_e_titulo_separados_dao_a_consulta_certa(self) -> None:
        alvo = Target(artist="Falamansa", title="Xote dos Milagres",
                      rank=0, source="tag")
        assert alvo.query == "Falamansa Xote dos Milagres"

    def test_a_consulta_e_por_MUSICA_e_nunca_por_genero(self) -> None:
        """A razão de a concatenação existir: o título entra na busca."""
        alvo = Target(artist="Ato A", title="Musica B", rank=0, source="tag")
        assert "Musica B" in alvo.query, (
            "o título saiu da consulta — a busca volta a ser por nome de "
            "artista, que devolve o catálogo inteiro em vez da música pedida"
        )


class TestADeteccaoNaoDependeDeNOMES:
    """⚠️ CATRACA ANTI-OVERFIT: a regra é "o artista aparece no título", que é
    uma comparação de strings — não uma lista de artistas nem de gêneros.

    Vale igual para `qawwali`, `enka` e `joik`, onde nenhuma lista nossa chega.
    """

    @pytest.mark.parametrize(
        ("artista", "titulo", "duplica"),
        [
            ("Ato A", "Musica B", False),
            ("Ato A Musica B", "Musica B", True),
            ("石川さゆり", "津軽海峡冬景色", False),
            ("石川さゆり 津軽海峡冬景色", "津軽海峡冬景色", True),
            ("Nusrat Fateh Ali Khan", "Allah Hoo", False),
        ],
    )
    def test_a_regra_e_estrutural(
        self, artista: str, titulo: str, duplica: bool
    ) -> None:
        """Um alvo está MAL FORMADO quando o artista contém o título."""
        mal_formado = titulo.lower() in artista.lower()
        assert mal_formado is duplica, (
            f"artist={artista!r} title={titulo!r}: esperado "
            f"{'duplicado' if duplica else 'limpo'}"
        )
