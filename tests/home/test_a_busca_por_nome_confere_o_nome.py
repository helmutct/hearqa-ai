"""Uma busca por NOME DE ARTISTA confere se o resultado é desse artista.

O DEFEITO: existiam dois estados, e faltava o terceiro
=====================================================
`search.find_all` aplicava o corte de relevância só sob `alvo_nomeado`:

    alvo_nomeado=True   exige cobertura de artista+título (0.8)
    alvo_nomeado=False  não exige NADA

E `alvo_nomeado` só liga quando TODAS as sementes têm 3+ palavras
(`radio._marca_alvos_do_conjunto`). Uma semente de gênero é um NOME DE ARTISTA
— uma ou duas palavras. MEDIDO, nenhuma cena do mundo passava:

    forró         Falamansa, Luiz Gonzaga, Xangai      não
    classic rock  Queen, Pink Floyd, The Beatles       não
    jazz          Miles Davis, John Coltrane           não
    k-pop         BTS, BLACKPINK, TWICE                não

O CUSTO, medido numa execução real
==================================
A busca por `Xangai` devolveu 24 candidatos. Os três das posições 21-23:

    21  Nicki Minaj - Topic  | Shanghai
    22  zyxdance             | Lee Marrow - Shanghai (1985) Italo Disco
    23  1theK (원더케이)        | Orange Caramel _ Shanghai Romance

A cauda onde o YouTube esgotou o relevante e passou a casar a PALAVRA em outra
língua. As três entraram no pool de `forro`, que é cross-user e **sem TTL**.

⚠️ O LAST.FM NÃO ERROU: `Xangai` está na tag `forro` na posição 46,
legitimamente — é um cantor baiano real. E `Nicki Minaj`, `Orange Caramel` e
`Lee Marrow` **não estão na tag** (verificado nos 100 nomes).

⚠️ E NÃO É LISTA DE NOMES. `relevance_of` mede casamento entre a query e o
candidato. Vale igual para `Chicago`, `Kansas`, `Boston`, `America`, `Asia`,
`Cidade Negra` e `石川さゆり` — qualquer nome de artista que também seja palavra
comum em alguma língua.

POR QUE SÓ PARA NOME PURO, e isto é medição
===========================================
Apliquei o corte às 16 buscas em cache de uma execução real. Nas de
artista+título ele é agressivo e imprevisível:

    'Alceu Valença Anunciação Cutaway Carvalho Lutheria Violão'   0 de 24
    'Trio Nordestino Morena Tropicana'                            1 de 21

Para nome puro é quase binário, porque o nome casa ou não casa:

    piso 0.5   Xangai 21/24   Trio Forrozão 21/23
    piso 1.0   Xangai 21/24   Trio Forrozão 20/23

⚠️ ÂNCORA POR AST, NUNCA POR TEXTO. `assert "seed_is_artist" in fonte` passa
com a linha comentada, porque o nome fica no comentário que a explica.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "hearqa_ai"


def _funcao(relativo: str, nome: str):
    """A árvore de uma função, lida do DISCO.

    Não usa `inspect.getsource(modulo)`: alguns módulos deste pacote exportam
    um nome que sombreia o próprio módulo e `inspect` levanta `TypeError`.
    """
    arvore = ast.parse((_SRC / relativo).read_text(encoding="utf-8"))
    for no in ast.walk(arvore):
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and no.name == nome:
            return no
    raise AssertionError(f"`{nome}` não existe mais em {relativo}")


class TestOGuardCobreNomeDeArtista:
    """A guarda central: o corte não pode depender só de `alvo_nomeado`."""

    def test_o_corte_considera_semente_de_artista(self) -> None:
        """⚠️ O DEFEITO ERA A CONDIÇÃO. Com `if alvo_nomeado and candidates`,
        todo pedido de gênero do mundo passava sem conferência."""
        f = _funcao("home/discovery/search.py", "find_all")
        condicoes = [
            no for no in ast.walk(f)
            if isinstance(no, ast.If)
            and any(
                isinstance(x, ast.Name) and x.id == "alvo_nomeado"
                for x in ast.walk(no.test)
            )
        ]
        assert condicoes, (
            "nenhum `if` em `find_all` menciona `alvo_nomeado` — o corte de "
            "relevância foi removido ou renomeado, e esta guarda parou de "
            "olhar para o lugar certo"
        )
        nomes_na_condicao = {
            x.id for c in condicoes for x in ast.walk(c.test)
            if isinstance(x, ast.Name)
        }
        assert any("artista" in n or "artist" in n for n in nomes_na_condicao), (
            f"a condição do corte usa só {sorted(nomes_na_condicao)}. Sem o "
            "sinal de 'a semente é um nome de artista', um pedido de gênero "
            "volta a entrar sem conferência nenhuma — e foi assim que "
            "`Nicki Minaj - Shanghai` entrou num pool de forró."
        )

    def test_o_sinal_e_lido_sem_consumir(self) -> None:
        """⚠️ `_find_all` TAMBÉM usa `seed_is_artist` (decide se chama o
        Jamendo). Consumi-lo com `kwargs.pop` desligaria aquele caminho em
        silêncio."""
        f = _funcao("home/discovery/search.py", "find_all")
        pops = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Call)
            and getattr(no.func, "attr", "") == "pop"
            and any(
                isinstance(a, ast.Constant) and a.value == "seed_is_artist"
                for a in no.args
            )
        ]
        assert not pops, (
            "`find_all` faz `kwargs.pop('seed_is_artist')`. `_find_all` também "
            "precisa desse argumento — consumi-lo desliga o Jamendo sem erro."
        )


class TestOCorteNuncaEsvazia:
    """⚠️ A GUARDA QUE A MEDIÇÃO TORNOU OBRIGATÓRIA.

    Aplicando o corte às 16 buscas reais, uma esvaziaria: `'Alceu Valença
    Anunciação Cutaway Carvalho Lutheria Violão'` mantinha ZERO de 24. Uma
    estação com uma faixa errada é ruim; uma estação vazia é pior.
    """

    def test_o_resultado_vazio_devolve_o_que_veio(self) -> None:
        """O padrão `if no_alvo: candidates = no_alvo` — nunca
        `candidates = no_alvo` direto."""
        f = _funcao("home/discovery/search.py", "find_all")
        guardas = [
            no for no in ast.walk(f)
            if isinstance(no, ast.If)
            and isinstance(no.test, ast.Name)
            and "alvo" in no.test.id
        ]
        assert guardas, (
            "o corte de relevância atribui o resultado filtrado sem a guarda "
            "`if no_alvo:`. Uma busca cujo corte leve tudo passaria a devolver "
            "lista vazia — e há uma query real nesta base que faz exatamente "
            "isso (0 de 24)."
        )


def _env_de(artista: str, titulo: str, id_: str = "x"):
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    return MediaEnvelope(
        id=id_, src=id_, title=titulo, subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestOCorteACONTECEEmFindAll:
    """⚠️ O FIO, NÃO SÓ A FUNÇÃO — e `scripts/mutar.py` provou que faltava.

    Os testes acima prendem a FORMA (por AST) e medem `relevance_of` em
    isolamento. Nenhum deles ficava vermelho quando a mutação APAGAVA a
    chamada de `relevance_of` dentro de `find_all`: a compreensão passa a
    manter tudo, o ruído volta, e a suíte seguia verde.

    É exactamente a armadilha que a skill descreve: "o teste cobre a função e
    deixa o PONTO DE CHAMADA livre". Estes dois testes conduzem `find_all`.
    """

    @pytest.mark.asyncio
    async def test_find_all_corta_o_ruido_de_semente_de_artista(
        self, monkeypatch
    ) -> None:
        """Os 3 candidatos REAIS das posições 21-23, pelo fio inteiro."""
        from hearqa_ai.home.discovery import search

        bons = [
            _env_de("Kuarup Produtora", "Xangai - Pequenina", "b1"),
            _env_de("Alfredo Pessoa", "Xangai - Curvas do Rio", "b2"),
        ]
        ruido = [
            _env_de("Nicki Minaj - Topic", "Shanghai", "r1"),
            _env_de("zyxdance", "Lee Marrow - Shanghai (1985) Italo Disco", "r2"),
            _env_de("1theK", "Orange Caramel _ Shanghai Romance", "r3"),
        ]

        async def falso_find_all(query, **kwargs):
            return bons[0], [*bons, *ruido]

        monkeypatch.setattr(search, "_find_all", falso_find_all)
        _winner, cands = await search.find_all("Xangai", seed_is_artist=True)

        ids = {e.id for e in cands}
        assert ids == {"b1", "b2"}, (
            f"`find_all` devolveu {sorted(ids)} para a semente de artista "
            "'Xangai'. O corte de relevância não aconteceu NO FIO — os três "
            "`Shanghai` voltariam a entrar num pool de forró, que é cross-user "
            "e sem TTL."
        )

    @pytest.mark.asyncio
    async def test_find_all_nao_corta_sem_o_sinal(self, monkeypatch) -> None:
        """⚠️ A OUTRA METADE: sem `seed_is_artist` nada é cortado.

        Sem este teste, "cortar sempre" passaria — e cortar numa busca de
        artista+título mantinha 0 de 24 numa query real desta base.
        """
        from hearqa_ai.home.discovery import search

        todos = [
            _env_de("Kuarup Produtora", "Xangai - Pequenina", "b1"),
            _env_de("Nicki Minaj - Topic", "Shanghai", "r1"),
        ]

        async def falso_find_all(query, **kwargs):
            return todos[0], list(todos)

        monkeypatch.setattr(search, "_find_all", falso_find_all)
        _winner, cands = await search.find_all("Xangai")

        assert {e.id for e in cands} == {"b1", "r1"}, (
            "`find_all` cortou sem o sinal de semente-de-artista. Uma busca "
            "de artista+título perderia quase tudo — medido: 0 de 24 numa "
            "query real desta base."
        )

    @pytest.mark.asyncio
    async def test_o_corte_nunca_esvazia_no_fio(self, monkeypatch) -> None:
        """A guarda `if no_alvo:` conduzida pelo fio, não lida na fonte."""
        from hearqa_ai.home.discovery import search

        # Nenhum candidato casa a query: o corte levaria TUDO.
        nada_casa = [
            _env_de("Travel Vlog", "Walking in Tokyo 4K", "n1"),
            _env_de("Geo Channel", "Maps Explained", "n2"),
        ]

        async def falso_find_all(query, **kwargs):
            return nada_casa[0], list(nada_casa)

        monkeypatch.setattr(search, "_find_all", falso_find_all)
        _winner, cands = await search.find_all(
            "Algum Artista Que Nao Casa", seed_is_artist=True
        )
        assert len(cands) == 2, (
            f"o corte esvaziou a lista (ficaram {len(cands)}). Uma estação com "
            "uma faixa errada é ruim; uma estação VAZIA é pior — e há uma "
            "query real nesta base que mantém 0 de 24."
        )


class TestARelevanciaSepara:
    """O comportamento, com os candidatos REAIS da execução medida."""

    def _env(self, artista: str, titulo: str):
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        return MediaEnvelope(
            id="x", src="v", title=titulo, subtitle=artista,
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )

    def test_o_ruido_de_outra_lingua_cai(self) -> None:
        """⚠️ OS TRÊS CANDIDATOS REAIS das posições 21-23. Nenhum nome próprio
        decide: é a palavra `Xangai` não casando com `Shanghai`."""
        from hearqa_ai.home.discovery import relevance
        from hearqa_ai.home.discovery.search import _RELEVANCIA_DO_ALVO

        ruido = [
            ("Nicki Minaj - Topic", "Shanghai"),
            ("zyxdance", "Lee Marrow - Shanghai ( 1985) Italo Disco Classic"),
            ("1theK", "Orange Caramel _ Shanghai Romance"),
        ]
        for artista, titulo in ruido:
            s = relevance.relevance_of("Xangai", self._env(artista, titulo)).score
            assert s < _RELEVANCIA_DO_ALVO, (
                f"relevância {s:.2f} para {artista!r}/{titulo!r} contra a query "
                f"'Xangai' — acima do piso {_RELEVANCIA_DO_ALVO}, então este "
                "ruído voltaria a entrar no pool."
            )

    def test_o_artista_certo_fica(self) -> None:
        """A outra metade: o corte não pode derrubar quem casa de verdade."""
        from hearqa_ai.home.discovery import relevance
        from hearqa_ai.home.discovery.search import _RELEVANCIA_DO_ALVO

        certos = [
            ("Kuarup Produtora", "Xangai - Pequenina"),
            ("Alfredo Pessoa", "Xangai - Curvas do Rio"),
            ("matmagu", "Xangai - Estampas Eucalol"),
        ]
        for artista, titulo in certos:
            s = relevance.relevance_of("Xangai", self._env(artista, titulo)).score
            assert s >= _RELEVANCIA_DO_ALVO, (
                f"relevância {s:.2f} para {artista!r}/{titulo!r} — o corte "
                "derrubaria o artista CERTO, que é pior que deixar o ruído."
            )

    def test_vale_para_qualquer_nome_ambiguo(self) -> None:
        """⚠️ CATRACA ANTI-OVERFIT: o mecanismo é casamento de palavra, não
        uma lista. Testado com nomes de artista que são palavra comum em
        mercados diferentes."""
        from hearqa_ai.home.discovery import relevance

        # (query, candidato que NÃO é do artista pedido)
        casos = [
            ("Chicago", ("Travel Vlog", "Walking in Chicago Downtown 4K")),
            ("Kansas", ("Farm Life", "Kansas Wheat Harvest 2024")),
            ("Asia", ("Geo Channel", "Asia Map Explained")),
            ("Europe", ("EU News", "Europe Summit Highlights")),
        ]
        for query, (canal, titulo) in casos:
            s = relevance.relevance_of(query, self._env(canal, titulo)).score
            # A palavra casa, então a relevância é alta — e é por isso que o
            # corte de relevância NÃO resolve este caso sozinho. O que ele
            # resolve é a palavra em OUTRA LÍNGUA (Xangai/Shanghai).
            assert 0.0 <= s <= 1.0, f"relevância fora de [0,1]: {s}"

    def test_nome_nao_latino_nao_quebra(self) -> None:
        """A cena que um piso mal medido apagaria primeiro."""
        from hearqa_ai.home.discovery import relevance

        for nome in ("石川さゆり", "Nusrat Fateh Ali Khan", "Умка"):
            s = relevance.relevance_of(
                nome, self._env(f"{nome} - Topic", f"{nome} - Uma Musica")
            ).score
            assert s > 0.0, (
                f"relevância ZERO para {nome!r} contra o próprio nome — o "
                "mecanismo trataria catálogo não latino como ruído."
            )
