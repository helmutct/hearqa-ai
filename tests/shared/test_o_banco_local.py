"""O banco local responde o MESMO contrato que o DynamoDB respondia.

⚠️ POR QUE ESTES TESTES EXISTEM. A AWS foi cancelada e o algoritmo passou a
rodar sobre SQLite. O risco não é "não funciona" — isso aparece na primeira
execução. O risco é **divergir em silêncio**: um número que volta `float` em vez
de `Decimal`, um cache que nunca expira, um `ADD` que perde um incremento. Todos
passariam o smoke test e mentiriam por meses.

⚠️ E O CONTRATO É O DO BOTO3, NÃO UM NOSSO. Estes testes chamam as funções de
`shared/dynamodb.py` — as mesmas que os 34 módulos de `home/` chamam — e não a
`LocalTable` direto. Testar a classe isolada provaria que a classe funciona;
provar que o PRODUTO funciona exige entrar pela porta que o produto usa.
"""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from hearqa_ai.shared import dynamodb as d
from hearqa_ai.shared.local_store import LocalStoreUnsupported


@pytest.fixture
def banco(tmp_path, monkeypatch):
    """Um arquivo novo por teste, e o cache do recurso limpo.

    ⚠️ O `lru_cache` de `_recurso_local` TEM de ser limpo entre testes, senão o
    segundo teste recebe o banco do primeiro e as asserções passam a depender
    da ordem — o modo clássico de uma suíte virar decorativa.
    """
    caminho = tmp_path / "local.db"
    monkeypatch.setenv("HEARQA_LOCAL_STORE", str(caminho))
    d._recurso_local.cache_clear()
    yield caminho
    d._recurso_local.cache_clear()


class TestOContratoDeLeituraEEscrita:
    async def test_grava_e_le_a_mesma_linha(self, banco) -> None:
        await d.put_item("HOME#STATION", "s1|samba||", {"candidates": ["a", "b"]})
        linha = await d.get_item("HOME#STATION", "s1|samba||")
        assert linha is not None
        assert linha["candidates"] == ["a", "b"]
        assert linha["PK"] == "HOME#STATION" and linha["SK"] == "s1|samba||"

    async def test_linha_ausente_devolve_none(self, banco) -> None:
        """`None`, nunca `{}`: os chamadores fazem `if linha is None`."""
        assert await d.get_item("HOME#STATION", "nao-existe") is None

    async def test_numero_volta_como_decimal(self, banco) -> None:
        """⚠️ `Decimal`, NÃO `float`, porque é o que o boto3 devolve.

        Com `float`, `json.dumps` passaria a funcionar onde produção levanta, e
        um epoch grande perderia precisão na ponta. O código de produção foi
        escrito contra `Decimal`.
        """
        await d.put_item("X", "y", {"refreshedAt": 1762000000, "n": 3})
        linha = await d.get_item("X", "y")
        assert isinstance(linha["refreshedAt"], Decimal)
        assert linha["refreshedAt"] == 1762000000
        assert linha["n"] == 3

    async def test_apaga(self, banco) -> None:
        await d.put_item("X", "y", {"a": 1})
        await d.delete_item("X", "y")
        assert await d.get_item("X", "y") is None


class TestAConsultaPorPrefixo:
    async def test_le_a_particao_na_ordem_da_chave(self, banco) -> None:
        for i in range(5):
            await d.put_item("SONG#cartola", f"TRACK#{i}", {"n": i})
        subindo = await d.query_by_pk_with_sk_prefix("SONG#cartola", "TRACK#")
        assert [r["SK"] for r in subindo] == [f"TRACK#{i}" for i in range(5)]
        descendo = await d.query_by_pk_with_sk_prefix(
            "SONG#cartola", "TRACK#", scan_forward=False
        )
        assert [r["SK"] for r in descendo] == [f"TRACK#{i}" for i in reversed(range(5))]

    async def test_o_prefixo_separa_tipos_de_linha_na_mesma_particao(
        self, banco
    ) -> None:
        """O padrão de chave única: tipos diferentes dividem a partição."""
        await d.put_item("U#1", "TRACK#a", {"t": 1})
        await d.put_item("U#1", "PLAY#a", {"p": 1})
        assert len(await d.query_by_pk_with_sk_prefix("U#1", "TRACK#")) == 1
        assert len(await d.query_by_pk_with_sk_prefix("U#1", "")) == 2

    async def test_prefixo_vazio_e_a_particao_inteira(self, banco) -> None:
        """⚠️ O caso que o DynamoDB REJEITA e o `shared/dynamodb` contorna
        omitindo a condição. Registrado lá com um bug real: `purge_old_versions`
        passava `""`, sete testes passavam, e contra a tabela real levantava
        dentro de um `except` que devolvia 0."""
        await d.put_item("P", "a", {"n": 1})
        await d.put_item("P", "b", {"n": 2})
        assert len(await d.query_by_pk_with_sk_prefix("P", "")) == 2

    async def test_o_limite_corta_o_total(self, banco) -> None:
        for i in range(10):
            await d.put_item("P", f"{i:02d}", {"n": i})
        assert len(await d.query_by_pk_with_sk_prefix("P", "", limit=3)) == 3

    async def test_a_paginacao_termina(self, banco) -> None:
        """⚠️ O LAÇO TEM DE FECHAR. `query_by_pk_with_sk_prefix` lê
        `LastEvaluatedKey` em laço; um backend que o devolvesse para sempre
        penduraria o pipeline em vez de errar."""
        for i in range(25):
            await d.put_item("BIG", f"{i:03d}", {"n": i})
        linhas = await d.query_by_pk_with_sk_prefix("BIG", "")
        assert len(linhas) == 25
        assert len({r["SK"] for r in linhas}) == 25

    async def test_a_projecao_devolve_so_os_campos_pedidos(self, banco) -> None:
        """A projeção existe por CUSTO em produção; aqui ela é contrato: quem
        pede `envId` e recebe a linha inteira passa a ler campos que produção
        não traria."""
        await d.put_item("P", "a", {"envId": "e1", "gordo": "x" * 50})
        linha = (
            await d.query_by_pk_with_sk_prefix("P", "", attributes=["envId"])
        )[0]
        assert linha == {"envId": "e1"}

    async def test_o_prefixo_com_curinga_nao_vira_curinga(self, banco) -> None:
        """⚠️ POR QUE `GLOB` E NÃO `LIKE`. Em `LIKE`, `_` casa qualquer caractere
        e `%` casa tudo — e as chaves aqui têm `_` e `|` de verdade. Um
        prefixo `A_` passaria a casar `AX`, e o pool de uma estação leria o da
        outra."""
        await d.put_item("P", "A_1", {"n": 1})
        await d.put_item("P", "AX1", {"n": 2})
        achadas = await d.query_by_pk_with_sk_prefix("P", "A_")
        assert [r["SK"] for r in achadas] == ["A_1"]


class TestAAtualizacaoParcial:
    async def test_set_escreve_so_os_campos_nomeados(self, banco) -> None:
        """A razão de `update_item` existir: não pisar no que não é seu."""
        await d.put_item("X", "y", {"a": 1, "b": 2})
        await d.update_item(
            "X", "y",
            update_expression="SET a = :novo",
            expression_attribute_values={":novo": 9},
        )
        linha = await d.get_item("X", "y")
        assert linha["a"] == 9 and linha["b"] == 2

    async def test_add_soma_e_cria_o_campo(self, banco) -> None:
        """⚠️ O CONTADOR DE COTA DO YOUTUBE. `ADD` tem de CRIAR o campo no
        primeiro uso (o primeiro pedido do dia não inicializa nada) e somar nos
        seguintes. Um backend que sobrescrevesse em vez de somar deixaria o
        contador em 1 para sempre — e o contador que erra para baixo é o que
        estoura a cota de 100 buscas/dia de todo o produto."""
        for _ in range(3):
            r = await d.update_item(
                "HOME#QUOTA", "2026-11-01",
                update_expression="ADD #u :n",
                expression_attribute_names={"#u": "usados"},
                expression_attribute_values={":n": 1},
            )
        assert r is not None and r["usados"] == 3

    async def test_add_com_set_na_mesma_expressao(self, banco) -> None:
        """A forma exata que o orçamento usa: somar e estampar o ttl de uma vez."""
        r = await d.update_item(
            "Q", "d",
            update_expression="ADD #u :n SET #t = :ttl",
            expression_attribute_names={"#u": "usados", "#t": "ttl"},
            expression_attribute_values={":n": 2, ":ttl": int(time.time()) + 600},
        )
        assert r is not None and r["usados"] == 2 and r["ttl"]

    async def test_update_cria_a_linha_quando_ela_nao_existe(self, banco) -> None:
        """Upsert é o contrato do DynamoDB, e vários caches dependem disso."""
        r = await d.update_item(
            "NOVA", "linha",
            update_expression="SET harvestedAt = :now",
            expression_attribute_values={":now": 7},
        )
        assert r is not None and r["harvestedAt"] == 7

    async def test_a_condicao_reprovada_devolve_none(self, banco) -> None:
        """⚠️ `None`, E NÃO EXCEÇÃO — é o contrato que os chamadores conhecem.

        `shared/dynamodb.update_item` captura `ClientError` e devolve `None`
        quando o código é `ConditionalCheckFailedException`. Se o backend local
        levantasse outra exceção, ela escaparia do `except` e viraria erro duro,
        invertendo o comportamento que a condição existe para dar.
        """
        assert (
            await d.update_item(
                "SO", "existe",
                update_expression="SET a = :a",
                expression_attribute_values={":a": 1},
                condition_expression="attribute_exists(PK)",
            )
            is None
        )

    async def test_attribute_not_exists_e_a_trava(self, banco) -> None:
        """O padrão de lock do `harvest`/`refresh_sweep`: o primeiro passa, o
        segundo é recusado."""
        exp = dict(
            update_expression="SET lockUntil = :u",
            expression_attribute_values={":u": 1},
            condition_expression="attribute_not_exists(lockUntil)",
        )
        assert await d.update_item("L", "k", **exp) is not None
        assert await d.update_item("L", "k", **exp) is None

    async def test_a_condicao_com_or_do_song_store(self, banco) -> None:
        """⚠️ O `OR` NÃO É ENFEITE. `song_store` escreve com
        `attribute_not_exists(updatedAt) OR updatedAt = :prev` — o controle de
        concorrência do índice de músicas. Sem `OR`, ou nunca passa, ou passa
        sempre; os dois são o defeito que a condição impede."""
        cond = "attribute_not_exists(updatedAt) OR updatedAt = :prev"
        # 1) linha nova: o ramo `attribute_not_exists` passa
        r = await d.update_item(
            "SONG#k", "v",
            update_expression="SET songs = :s, updatedAt = :now",
            expression_attribute_values={":s": ["a"], ":now": 5, ":prev": 0},
            condition_expression=cond,
        )
        assert r is not None
        # 2) com o `updatedAt` que esperávamos: o ramo da igualdade passa
        r = await d.update_item(
            "SONG#k", "v",
            update_expression="SET songs = :s, updatedAt = :now",
            expression_attribute_values={":s": ["b"], ":now": 6, ":prev": 5},
            condition_expression=cond,
        )
        assert r is not None and r["songs"] == ["b"]
        # 3) alguém escreveu no meio: recusa, que é o ponto
        r = await d.update_item(
            "SONG#k", "v",
            update_expression="SET songs = :s, updatedAt = :now",
            expression_attribute_values={":s": ["c"], ":now": 7, ":prev": 999},
            condition_expression=cond,
        )
        assert r is None


class TestOTtlEvicta:
    async def test_a_linha_vencida_nao_e_lida(self, banco) -> None:
        """⚠️ O BUG QUE EU QUASE ENTREGUEI, e é o mais importante aqui.

        Medido: NENHUM leitor de `home/` confere `ttl` — zero ocorrências de
        `get("ttl")`. Todos confiam na evicção do DynamoDB. Num SQLite ingênuo
        nada expira, então o cache do Last.fm, o do oEmbed e o do pool
        responderiam com dado velho PARA SEMPRE — e os caminhos que economizam
        cota se comportariam diferente de produção. O sintoma seria "a estação
        nunca atualiza", meses depois, a 20 passos da causa.
        """
        await d.put_item("T", "vencida", {**d.ttl_attrs(time.time() - 10), "x": 1})
        await d.put_item("T", "viva", {**d.ttl_attrs(time.time() + 600), "x": 2})
        assert await d.get_item("T", "vencida") is None
        assert await d.get_item("T", "viva") is not None
        assert [r["SK"] for r in await d.query_by_pk_with_sk_prefix("T", "")] == [
            "viva"
        ]

    async def test_a_linha_sem_ttl_nunca_expira(self, banco) -> None:
        """O índice de músicas OMITE o ttl de propósito: uma música resolvida é
        um fato, invalidado por falha de playback e não pela passagem do tempo."""
        await d.put_item("T", "eterna", {"x": 1})
        assert await d.get_item("T", "eterna") is not None


class TestOLoteEOBatch:
    async def test_put_items_grava_todas(self, banco) -> None:
        await d.put_items([{"PK": "B", "SK": str(i), "v": i} for i in range(30)])
        assert len(await d.query_by_pk_with_sk_prefix("B", "")) == 30

    async def test_get_items_devolve_so_as_que_existem(self, banco) -> None:
        """⚠️ ESTE É O SEGUNDO PONTO DE ENXERTO, e eu quase não o vi.

        `get_items` usa `batch_get_item` DIRETO no recurso, sem passar por
        `_table()`. Remendar só a tabela deixaria esta função falando com uma
        AWS que não existe — e como seus chamadores (caches de veredito) falham
        abertos, o sintoma seria lentidão e cache frio, nunca um erro.
        """
        await d.put_items([{"PK": "B", "SK": str(i), "v": i} for i in range(3)])
        achadas = await d.get_items([("B", "0"), ("B", "2"), ("B", "ausente")])
        assert sorted(sk for _, sk in achadas) == ["0", "2"]
        assert achadas[("B", "0")]["v"] == 0


class TestOQueNaoEntendeLEVANTA:
    async def test_expressao_fora_da_gramatica_levanta(self, banco) -> None:
        """⚠️ ALTO, NUNCA SILENCIOSO. Um backend que ignorasse o que não entende
        faria a escrita DESAPARECER sem erro, e o sintoma seria "a estação está
        ruim" — a 20 passos da causa. `list_append` não aparece hoje no caminho
        de música; se passar a aparecer, isto fica vermelho e se implementa.
        """
        with pytest.raises(LocalStoreUnsupported):
            await d.update_item(
                "X", "y",
                update_expression="SET a = list_append(a, :v)",
                expression_attribute_values={":v": [1]},
            )

    async def test_alias_nao_declarado_levanta(self, banco) -> None:
        """O DynamoDB também rejeita — melhor falhar igual."""
        with pytest.raises(LocalStoreUnsupported):
            await d.update_item(
                "X", "y",
                update_expression="SET #naoDeclarado = :v",
                expression_attribute_values={":v": 1},
            )


class TestADesligaELigaPeloAmbiente:
    """⚠️ A CATRACA FOI INVERTIDA EM 2026-12, e a direção é o assunto.

    Era: sem a variável, o store falava com o DynamoDB — para que um deploy
    não gravasse num SQLite do contêiner, que morre com ele.

    Essa guarda protegia um cenário extinto (a conta da AWS foi cancelada em
    2026-11-01; não há deploy) e, na prática, produzia o oposto do que
    prometia: qualquer rota com persistência devolvia 500 de credencial
    inválida até alguém exportar a variável à mão.

    É agora: sem nada configurado, o banco é LOCAL. Pedir a nuvem é explícito
    (`HEARQA_STORE_BACKEND=aws`) — o que é mais forte, não mais frouxo: antes
    a nuvem era alcançável por OMISSÃO.
    """

    async def test_sem_nada_configurado_o_banco_e_LOCAL(self, monkeypatch) -> None:
        """O padrão não pode ser a nuvem: ela não existe, e cair nela é o 500
        que este conserto removeu."""
        from hearqa_ai.shared.local_store import local_store_path, usando_banco_local

        monkeypatch.delenv("HEARQA_LOCAL_STORE", raising=False)
        monkeypatch.delenv("HEARQA_STORE_BACKEND", raising=False)
        assert usando_banco_local() is True
        caminho = local_store_path()
        assert caminho is not None and caminho.suffix == ".db"

    async def test_a_variavel_vazia_cai_no_padrao_nao_na_nuvem(self, monkeypatch) -> None:
        """`HEARQA_LOCAL_STORE=""` é o que um shell deixa ao desexportar mal.
        Antes isso significava AWS; agora significa "o padrão" — o caminho que
        funciona, em vez de um 500."""
        from hearqa_ai.shared.local_store import usando_banco_local

        monkeypatch.delenv("HEARQA_STORE_BACKEND", raising=False)
        monkeypatch.setenv("HEARQA_LOCAL_STORE", "   ")
        assert usando_banco_local() is True

    async def test_a_nuvem_SO_com_pedido_explicito(self, monkeypatch) -> None:
        """A saída de emergência, e a única forma de alcançar o DynamoDB: um
        pedido escrito. Existe para a inversão ser reversível sem editar
        código — não porque haja conta para falar com."""
        from hearqa_ai.shared.local_store import local_store_path, usando_banco_local

        monkeypatch.setenv("HEARQA_STORE_BACKEND", "aws")
        assert local_store_path() is None
        assert usando_banco_local() is False
