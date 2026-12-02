"""O app media qual feed funciona, guardava, e nunca devolvia à reprodução.

O DEFEITO
=========
`quality_store` acumula, POR CANAL e COMPARTILHADO entre todos os usuários da
mesma fonte (a chave é `source_id`, um fingerprint da URL), exatamente a lição
que faltava: `usedProxy`, `plays`, `fails`, `errorClass`. O docstring do módulo
já dizia *"the more a source is watched, the sharper the picture"*.

E só o cartão de saúde do painel lia. **Nada voltava para a decisão de
reprodução.**

Sem isso, cada TV re-descobre sozinha, canal a canal, qual feed de
`[direto, alt, proxy]` funciona — pagando `probeTimeoutMs` (2 s) +
`prepareTimeoutMs` (até 13 s) por hop morto, em TODA sintonia, até acertar. O
aprendizado local (`streamPref.ts`) conserta a repetição, mas nasce vazio: uma
TV nova, ou uma que limpou o cache, recomeça do zero.

⚠️ E O CUSTO DE LER ISSO É NEGATIVO, medido contra produção. As leituras da
rota eram sequenciais; em paralelo com a de qualidade ficam mais baratas:

    sequencial (touch + creds)              412 ms
    em paralelo (touch + creds + qualidade) 210 ms

⚠️ E SEM O CARIMBO O PASSO SERIA INERTE. O cliente cacheia a lista de canais no
IndexedDB por carimbo. Se a ordem muda e o carimbo não, a TV serve a ordem
antiga — possivelmente para sempre, já que uma fonte estável não refresca.
"""

from __future__ import annotations

import inspect

import pytest

from hearqa_ai.iptv import quality_store, router as iptv_router


class TestOQueTocouVemPrimeiro:
    @pytest.mark.asyncio
    async def test_so_conta_um_canal_que_PROVADAMENTE_tocou(self, monkeypatch) -> None:
        """⚠️ UMA FALHA ISOLADA NÃO É VEREDITO. Pode ser a origem em manutenção
        ou a rede do outro usuário — e mandar todo mundo pelo relay (que é PAGO)
        por causa disso seria caro e errado."""
        async def _rows(*_a, **_k):
            return [
                {"channelKey": "s1:tocou", "plays": 3, "usedProxy": True},
                {"channelKey": "s1:so_falhou", "plays": 0, "fails": 5, "usedProxy": True},
            ]

        monkeypatch.setattr(quality_store, "query_by_pk_with_sk_prefix", _rows)
        provados = await quality_store.proven_feeds("s1")

        assert provados == {"s1:tocou": True}, (
            "um canal que só FALHOU entrou na evidência — uma falha isolada "
            "viraria veredito e mandaria todos pelo relay pago"
        )

    @pytest.mark.asyncio
    async def test_linha_sem_usedProxy_nao_muda_nada(self, monkeypatch) -> None:
        """Uma linha antiga não sabe qual feed foi usado. Tratá-la como 'direto'
        mantém a ordem que o servidor já entrega — nada muda, que é o certo."""
        async def _rows(*_a, **_k):
            return [{"channelKey": "s1:velho", "plays": 9}]

        monkeypatch.setattr(quality_store, "query_by_pk_with_sk_prefix", _rows)
        assert await quality_store.proven_feeds("s1") == {"s1:velho": False}

    @pytest.mark.asyncio
    async def test_falha_de_leitura_degrada_para_a_ordem_de_sempre(
        self, monkeypatch
    ) -> None:
        """⚠️ Telemetria NUNCA pode quebrar reprodução. Um DynamoDB fora do ar
        tem de deixar a rota exatamente como era antes deste trabalho."""
        async def _explode(*_a, **_k):
            raise RuntimeError("DynamoDB fora")

        monkeypatch.setattr(quality_store, "query_by_pk_with_sk_prefix", _explode)
        assert await quality_store.proven_feeds("s1") == {}

    @pytest.mark.asyncio
    async def test_source_id_vazio_nao_le_nada(self, monkeypatch) -> None:
        chamou = {"v": False}

        async def _rows(*_a, **_k):
            chamou["v"] = True
            return []

        monkeypatch.setattr(quality_store, "query_by_pk_with_sk_prefix", _rows)
        assert await quality_store.proven_feeds("") == {}
        assert chamou["v"] is False


class TestOCarimboFazAListaChegar:
    def test_a_epoca_de_qualidade_entra_no_carimbo(self) -> None:
        """⚠️ SEM ISTO O PASSO INTEIRO É INERTE. O cliente cacheia a lista por
        carimbo; ordem nova + carimbo velho = a TV serve o cache antigo."""
        antes = iptv_router._stamp_with_profile({"bodyHash": "abc"})
        depois = iptv_router._stamp_with_profile({"bodyHash": "abc", "qualityEpoch": 123})

        assert antes != depois, (
            "um veredito novo não mudou o carimbo — a lista reordenada nunca "
            "chega à TV, que continua servindo a ordem antiga do IndexedDB"
        )
        assert depois and depois.startswith("abc")

    def test_sem_epoca_o_carimbo_e_o_de_sempre(self) -> None:
        """A fonte que ninguém assistiu ainda não pode ter o cache invalidado."""
        assert iptv_router._stamp_with_profile({"bodyHash": "abc"}) == "abc"

    def test_a_epoca_convive_com_a_sondagem(self) -> None:
        """As duas mudam COMO a fonte é servida sem mudar o conteúdo — as duas
        precisam estar no carimbo, e uma não pode apagar a outra."""
        s = iptv_router._stamp_with_profile({
            "bodyHash": "abc",
            "playbackProfile": {"probedAt": 111},
            "qualityEpoch": 222,
        })
        assert s is not None and ".p111" in s and ".q222" in s


class TestOQueNAOPodeQUEBRAR:
    def test_a_ordenacao_REORDENA_e_nunca_REMOVE(self) -> None:
        """⚠️ O INVARIANTE. Um veredito errado pode custar alguns segundos —
        jamais um canal inatingível. O feed que era primário tem de continuar na
        cadeia, como primeiro alternativo.

        A asserção é sobre o CÓDIGO porque o alvo é uma propriedade estrutural:
        a linha que promove o proxy tem de ser acompanhada da que preserva o
        antigo, e as duas juntas são o invariante.
        """
        fonte = inspect.getsource(iptv_router.list_channels)
        # ⚠️ SEM COMENTÁRIOS: o comentário que EXPLICA a regra cita as duas
        # coisas, e procurá-las no texto inteiro daria um falso positivo com o
        # código removido. Armadilha registrada em vários arquivos deste repo.
        codigo = "\n".join(
            l for l in fonte.split("\n") if not l.strip().startswith("#")
        )
        assert "alt_urls.insert(0, display_url)" in codigo, (
            "a promoção do proxy deixou de preservar o feed anterior na cadeia — "
            "um veredito errado passa a tornar o canal inatingível, quebrando o "
            "invariante que o próprio `cacheRegistry` do cliente declara"
        )

    def test_a_leitura_de_qualidade_e_PARALELA(self) -> None:
        """⚠️ Sequencial isto seria um imposto de ~200 ms em toda listagem — a
        mesma rota que acabou de ser levada de 1.947 ms para 807 ms."""
        # ⚠️ SEM COMENTÁRIOS, E ANCORADO NO CÓDIGO. Uma janela de N caracteres
        # antes de `proven_feeds` já falhou aqui: o comentário que EXPLICA o
        # paralelismo tem 400+ caracteres e engolia a janela inteira. Este repo
        # registra a mesma armadilha em vários arquivos — medir a prosa em vez
        # do código.
        codigo = "\n".join(
            l for l in inspect.getsource(iptv_router.list_channels).split("\n")
            if not l.strip().startswith("#")
        )
        i = codigo.index("proven_feeds")
        janela = codigo[max(0, i - 200):i]
        assert "asyncio.gather" in janela, (
            "`proven_feeds` saiu do `gather` — a leitura virou sequencial e a "
            "listagem paga ~200 ms a mais por uma evidência que viajava de graça"
        )
