"""A fila degrada pela SIMILARIDADE e pelo TAMANHO — nunca pela qualidade.

A REGRA, nas palavras do fundador
=================================
Até 2026-11-22 o tamanho era o inegociável:

    "as 20 musicas famosas precisam sempre ser retornadas, o mais similar
     possivel."

⚠️ E ELE INVERTEU OS DOIS LADOS:

    "esse app nao vai ser mais para o mundo inteiro, primeiro tenho que fazer
     funciona para mim. em casos dificeis podemos retornar menos de 20 musicas
     (...) mas o que trazer precisa ser famoso e sem repeticao"

    "piso de 8 com trazer o que tem até 20"

Então o app pode ceder DUAS coisas — quão parecida é a música, e o tamanho da
fila — e **nenhuma das duas é a qualidade**. Acima de `policy.PISO_SERVIVEL` a
fila entrega o que tem e para; abaixo dele a degradação continua, porque uma
fila de 3 é curta demais para ouvir. O piso está preso em
`test_o_piso_servivel.py`; este arquivo prende o que NÃO mudou: a fila nunca
passa do limite, nunca repete, e a cena vizinha é declarada ao cliente.

O QUE ISTO CONSERTA
===================
`build_radio_batch` encerrava em `if lote: return lote`. QUALQUER fila
não-vazia era resposta final, então uma fila de 11 era entregue e o degrau da
cena vizinha — que existe justamente para achar o mais parecido — nunca rodava.
Ele só era alcançado com a fila VAZIA.

⚠️ E O PISO DE CREDIBILIDADE VALE PARA UMA PERGUNTA SÓ:

    substituir  fila VAZIA     -> `_VIZINHA_QUE_RESPONDE` vale (10 faixas)
    completar   fila em 19/20  -> não vale

Substituir é responder outra coisa, e uma faixa solta viraria "estamos tocando
algo parecido" com base em nada — MEDIDO, `joik` casou com reggae jamaicano por
UMA faixa. Completar é diferente: a fila já é do que foi pedido, e exigir 10
faixas para preencher 1 vaga deixaria a fila curta para proteger um critério
que existe para o caso oposto.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home import radio
from hearqa_ai.home.discovery import similaridade
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, titulo: str = "t") -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=titulo, durationSeconds=200,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestACenaVizinhaCOMPLETAaFilaCurta:
    async def test_uma_fila_de_19_chega_a_20(self) -> None:
        """O caso que o `if lote:` engolia."""
        servidas = [_env(f"yt-{i}") for i in range(19)]
        aviso: dict[str, str] = {}

        with patch.object(similaridade, "_VIZINHA_QUE_RESPONDE", 10), \
             patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(return_value=["italian folk"])), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env("yt-nova")])):
            fila = await similaridade.completa_a_fila(
                pedido="canzone napoletana", limit=20,
                aviso=aviso, ja_servidas=servidas,
            )

        assert len(fila) == 20, f"a fila parou em {len(fila)}"
        assert fila[:19] == servidas, "o que já estava servido mudou de lugar"
        assert aviso.get("similar_to") == "italian folk"
        assert aviso.get("similar_parcial") == "1", (
            "completar em silêncio é o que faz o ouvinte achar que o app errou"
        )

    async def test_UMA_faixa_basta_para_completar_mas_nao_para_substituir(
        self,
    ) -> None:
        """A distinção inteira, nos dois sentidos, no mesmo teste.

        Se um dia alguém aplicar o piso ao complemento (ou removê-lo da
        substituição), um dos dois lados fica vermelho.
        """
        uma = AsyncMock(return_value=[_env("yt-unica")])

        with patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(return_value=["indigenous music"])), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=uma):
            completou = await similaridade.completa_a_fila(
                pedido="joik", limit=20, aviso={},
                ja_servidas=[_env(f"yt-{i}") for i in range(19)],
            )
            substituiu = await similaridade.completa_a_fila(
                pedido="joik", limit=20, aviso={}, ja_servidas=[],
            )

        assert len(completou) == 20, "o piso bloqueou um COMPLEMENTO legítimo"
        assert substituiu == [], (
            "uma faixa solta virou substituição — é o caso `joik`/reggae"
        )

    async def test_nao_repete_o_que_a_fila_ja_tem(self) -> None:
        """A proibição é absoluta: "em 20 resultados repetição não pode
        acontecer". A mesma linha vinda de duas listas são objetos distintos."""
        servidas = [_env("yt-AAA"), _env("yt-BBB")]

        with patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(return_value=["vizinha"])), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env("yt-AAA"), _env("yt-CCC")])):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=4, aviso={}, ja_servidas=servidas,
            )

        ids = [e.id for e in fila]
        assert len(ids) == len(set(ids)), f"repetiu: {ids}"
        assert "yt-CCC" in ids, "a faixa nova não entrou"

    async def test_a_fila_ja_cheia_nao_paga_nada(self) -> None:
        """20 de 20: nem o modelo, nem o Last.fm, nem uma leitura do índice."""
        cenas = AsyncMock(return_value=["x"])
        banco = AsyncMock(return_value=[_env("yt-nova")])

        with patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=cenas), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=banco):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=20, aviso={},
                ja_servidas=[_env(f"yt-{i}") for i in range(20)],
            )

        assert len(fila) == 20
        assert cenas.await_count == 0, "perguntou ao modelo sem precisar"
        assert banco.await_count == 0, "leu o índice sem precisar"

    async def test_o_degrau_falhando_devolve_o_que_ja_havia(self) -> None:
        """O degrau falha, o pedido não — e a fila curta é melhor que nenhuma."""
        servidas = [_env(f"yt-{i}") for i in range(11)]

        with patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(side_effect=RuntimeError("modelo fora"))):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=20, aviso={}, ja_servidas=servidas,
            )

        assert fila == servidas, "perdeu a fila que já tinha por causa da falha"


class TestOChamadorSoEncerraComAFilaCheia:
    async def test_build_radio_batch_nao_encerra_com_fila_curta(self) -> None:
        """⚠️ TODO `return lote` TEM DE ESTAR SOB UMA CONFERÊNCIA DE COMPRIMENTO.

        A primeira versão desta guarda só procurava o literal `if lote:`, e uma
        MUTAÇÃO SOBREVIVEU: apagando o preenchimento inteiro do retorno QUENTE
        (`return lote` puro, sem condição nenhuma) os seis testes continuavam
        verdes. O ramo que atende quase toda requisição ficava consertado e
        desguardado.

        A pergunta certa não é "o padrão errado voltou?" e sim "toda saída
        confere o tamanho?".
        """
        servidas = await self._fila_de(11, pedido="canzone napoletana")
        assert len(servidas) == 20, (
            f"o caminho FRIO encerrou com {len(servidas)} faixas — uma fila de "
            "11 virou resposta final e a cena vizinha nunca completou"
        )

    async def test_o_caminho_QUENTE_tambem_completa(self) -> None:
        """⚠️ AS DUAS SAÍDAS, e corrigir só uma é a armadilha mais cara deste
        arquivo — `_drop_unheard` nasceu só no retorno final e nunca rodava no
        caminho comum.

        MEDIDO: `_do_pool_guardado` tem um único `return lote` e NENHUMA
        conferência de comprimento, então o ramo que atende quase toda
        requisição entregava fila curta.
        """
        servidas = await self._fila_de(11, pedido="samba", quente=True)
        assert len(servidas) == 20, (
            f"o caminho QUENTE encerrou com {len(servidas)} faixas"
        )

    async def _fila_de(
        self, quantas: int, *, pedido: str, quente: bool = False
    ) -> list:
        """Roda `build_radio_batch` com o ramo escolhido devolvendo `quantas`.

        ⚠️ COMPORTAMENTAL, NÃO POR FONTE. Uma versão anterior destas duas
        guardas lia `inspect.getsource(build_radio_batch)` — e isso é a
        armadilha que fez 30 arquivos da suíte antiga ficarem vermelhos com
        comportamento IDÊNTICO sempre que alguém extraía um bloco. Eu a
        recriei horas depois de apagá-los. Aqui a pergunta é a do ouvinte:
        a fila chegou a 20?
        """
        from unittest.mock import AsyncMock, patch

        curta = [_env(f"yt-{i}") for i in range(quantas)]
        resto = [_env(f"yt-extra-{i}") for i in range(30)]

        alvo = "_do_pool_guardado" if quente else "_ordered"
        retorno = (curta, []) if quente else curta

        with patch.object(radio, alvo, new=AsyncMock(return_value=retorno)), \
             patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(return_value=["vizinha"])), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=resto)):
            return await radio.build_radio_batch(
                "u", pedido, limit=20, aviso={},
            )
