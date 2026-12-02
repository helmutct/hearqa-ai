"""A capa do vídeo vem do YouTube sem custar nada — e nada mais vem.

O PEDIDO, do fundador: *"dá pra trazer algo bom do youtube? thumbnail do vídeo
etc? (coisas piores, como nomes complexos ou descricoes que poluem nao precisa),
nem interacoes como curtir de lá etc"*.

O ESTADO ANTES. `enrich_videos` já pedia `part=snippet` para saber a duração, e
o `snippet` traz as miniaturas na mesma resposta — nós as descartávamos. O app
desenhava um quadrado de cor gerado do id enquanto o YouTube oferecia 1280x720
de graça, e cinco componentes do cliente já esperavam `envelope.artwork`.

⚠️ CUSTO ZERO DE COTA: nenhuma chamada nova, nenhuma `part` nova. É só parar de
deitar fora o que já estava pago.
"""

from __future__ import annotations

from hearqa_ai.home.providers.youtube import _melhor_miniatura


class TestAEscolhaDaMiniatura:
    def test_pega_a_MAIOR_que_existir(self) -> None:
        escolhida = _melhor_miniatura({
            "default": {"url": "d.jpg", "width": 120, "height": 90},
            "medium": {"url": "m.jpg", "width": 320, "height": 180},
            "maxres": {"url": "x.jpg", "width": 1280, "height": 720},
            "high": {"url": "h.jpg", "width": 480, "height": 360},
        })
        assert escolhida == "x.jpg"

    def test_POR_TAMANHO_e_nao_por_nome(self) -> None:
        """⚠️ NEM TODO VÍDEO TEM `maxres` — os antigos e os de canal pequeno
        param em `high`. Pedir um nome fixo devolveria vazio num caso que tinha
        imagem perfeitamente boa."""
        assert _melhor_miniatura({
            "default": {"url": "d.jpg", "width": 120, "height": 90},
            "high": {"url": "h.jpg", "width": 480, "height": 360},
        }) == "h.jpg"

    def test_sem_miniatura_devolve_vazio_em_vez_de_inventar(self) -> None:
        """⚠️ E NÃO SE MONTA A URL À MÃO. `i.ytimg.com/vi/<id>/maxresdefault.jpg`
        é um padrão conhecido, mas quando o tamanho não existe o Google devolve
        uma imagem CINZA de 120x90 em vez de 404 — o app mostraria um retângulo
        vazio achando que tinha arte."""
        assert _melhor_miniatura({}) == ""
        assert _melhor_miniatura(None) == ""
        assert _melhor_miniatura("nao e um dicionario") == ""

    def test_uma_entrada_corrompida_nao_derruba_as_outras(self) -> None:
        assert _melhor_miniatura({
            "quebrada": {"url": "", "width": 9999},
            "semLargura": {"url": "s.jpg"},
            "boa": {"url": "b.jpg", "width": 480, "height": 360},
        }) == "b.jpg"


class TestOQueNaoVem:
    def test_A_FILA_NAO_CARREGA_RUIDO_DO_VIDEO(self) -> None:
        """A outra metade do pedido: *"coisas piores, como nomes complexos ou
        descricoes que poluem nao precisa, nem interacoes como curtir de lá"*.

        A descrição, as tags e as contagens são fatos do VÍDEO, não da música —
        e `viewCount` já tem um aviso próprio no provider explicando que medir
        fama por ele é errado. Esta asserção impede que alguém os acrescente à
        fila "porque já vêm na resposta", que é exatamente o argumento que
        trouxe a capa.
        """
        from hearqa_ai.music.router import Faixa

        campos = set(Faixa.model_fields)
        assert campos == {
            "videoId", "title", "channelTitle", "durationSeconds", "artwork",
        }, f"a fila ganhou campos novos: {campos}"

        for proibido in ("description", "tags", "viewCount", "likeCount", "statistics"):
            assert proibido not in campos, (
                f"`{proibido}` entrou na fila — é ruído do vídeo, não fato da "
                "música, e o fundador pediu explicitamente para não trazer"
            )
