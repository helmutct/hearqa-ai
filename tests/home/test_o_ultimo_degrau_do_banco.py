"""A fila NUNCA sai curta — o último degrau aceita distância em troca de fama.

A REGRA, nas palavras do fundador
=================================
    "as 20 músicas famosas precisam sempre ser retornadas, o mais similar
     possível"

São duas coisas que o app pode ceder — QUÃO PARECIDA é a música e o TAMANHO da
fila — e só a primeira é negociável.

⚠️ O QUE ISTO CONSERTA, medido offline nas TRÊS formas de esgotamento:

    sem cena vizinha, sem cena do artista   pediu 20 -> 11
    cena existe mas o banco não a tem       pediu 20 -> 11
    vizinha existe mas o banco não a tem    pediu 20 -> 11

A escada terminava em `return servidas`. O terceiro degrau prometido no plano —
"qualquer famosa do banco, aceitando distância maior em troca de fama" — nunca
tinha sido construído.

⚠️ E "SIMILAR" QUANDO NÃO SE SABE NADA É O MERCADO DO OUVINTE. A ordem vem
pronta de `stations_for(country)`: REGIONAIS primeiro, universais depois — a
definição publicada do app para o que é próximo num mercado. Zero cota, zero
modelo: o catálogo é uma lista curada no código e as faixas saem do índice.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.discovery import similaridade
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=vid, durationSeconds=200,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _esgotado():
    """Nem cena vizinha, nem cena do artista respondem."""
    return (
        patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
              new=AsyncMock(return_value=[])),
        patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
              new=AsyncMock(return_value=None)),
    )


class TestAFilaChegaA20MesmoSemCenaNenhuma:
    async def test_o_mercado_completa_o_que_faltava(self) -> None:
        """O caso que devolvia 11 de 20."""
        servidas = [_env(f"yt-{i}") for i in range(11)]
        do_mercado = [_env(f"yt-br-{i}") for i in range(30)]
        aviso: dict[str, str] = {}
        cenas, tag = _esgotado()

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=do_mercado)):
            fila = await similaridade.completa_a_fila(
                pedido="Kash Doll", limit=20, aviso=aviso,
                ja_servidas=servidas, country="BR",
            )

        assert len(fila) == 20, f"a fila parou em {len(fila)}"
        assert fila[:11] == servidas, "perdeu o que já estava servido"
        assert aviso.get("similar_to"), "completou em silêncio"

    async def test_sem_country_ainda_completa(self) -> None:
        """⚠️ `stations_for(None)` devolve a prateleira UNIVERSAL — nenhum
        pedido sai curto por falta de mercado conhecido."""
        servidas = [_env(f"yt-{i}") for i in range(15)]
        cenas, tag = _esgotado()

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env(f"yt-u-{i}") for i in range(30)])):
            fila = await similaridade.completa_a_fila(
                pedido="artista obscuro", limit=20, aviso={},
                ja_servidas=servidas, country=None,
            )

        assert len(fila) == 20

    async def test_nao_repete_o_que_a_fila_ja_tem(self) -> None:
        servidas = [_env("yt-A"), _env("yt-B")]
        cenas, tag = _esgotado()

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env("yt-A"), _env("yt-C")])):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=4, aviso={}, ja_servidas=servidas, country="BR",
            )

        ids = [e.id for e in fila]
        assert len(ids) == len(set(ids)), f"repetiu: {ids}"

    async def test_o_indice_vazio_devolve_o_que_havia(self) -> None:
        """⚠️ VAZIO AQUI É HONESTO: se o índice não tem NENHUMA famosa deste
        mercado, a fila curta é o que sobra e a colheita conserta na próxima
        visita. Inventar faixa seria servir o que ninguém conhece."""
        servidas = [_env(f"yt-{i}") for i in range(11)]
        cenas, tag = _esgotado()

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[])):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=20, aviso={}, ja_servidas=servidas, country="BR",
            )

        assert fila == servidas

    async def test_uma_cena_ruim_nao_para_a_escada(self) -> None:
        """Uma estação cujo `do_banco` levanta não pode custar as outras."""
        servidas = [_env(f"yt-{i}") for i in range(18)]
        chamadas = {"n": 0}

        async def _as_vezes_explode(seed, **kw):
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                raise RuntimeError("cena ruim")
            return [_env(f"yt-ok-{chamadas['n']}")]

        cenas, tag = _esgotado()
        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(side_effect=_as_vezes_explode)):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=20, aviso={}, ja_servidas=servidas, country="BR",
            )

        assert len(fila) == 20, "a primeira cena ruim matou a escada"


class TestCompletaNuncaSubstitui:
    """⚠️ A GUARDA QUE EU MESMO QUEBREI AO ESCREVER ESTE DEGRAU.

    A primeira versão disparava incondicionalmente no fim da escada, e com a
    fila VAZIA enchia-a da prateleira do mercado — passando por cima do
    veredito do piso `_VIZINHA_QUE_RESPONDE`. O teste `joik` acusou: uma faixa
    solta virava "estamos tocando algo parecido" com base em nada, e o ouvinte
    pediu música sami para receber a prateleira do país dele.

    "As 20 sempre" governa DEGRADAR UMA FILA QUE EXISTE, não inventar uma do
    nada. Sem nada do pedido, vazio é a resposta honesta — e a colheita da
    próxima visita é quem conserta.
    """

    async def test_fila_VAZIA_nao_e_preenchida_pelo_mercado(self) -> None:
        cenas, tag = _esgotado()
        banco = AsyncMock(return_value=[_env(f"yt-br-{i}") for i in range(30)])

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=banco):
            fila = await similaridade.completa_a_fila(
                pedido="joik", limit=20, aviso={}, ja_servidas=[], country="BR",
            )

        assert fila == [], (
            "a fila vazia foi preenchida com o mercado — é o caso joik/reggae, "
            "e o ouvinte não tem como saber que foi acidente"
        )

    async def test_fila_com_UMA_faixa_do_pedido_e_completada(self) -> None:
        """O outro lado da distinção: havendo algo DO PEDIDO, completar é
        exatamente o que a regra manda."""
        cenas, tag = _esgotado()
        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env(f"yt-br-{i}") for i in range(30)])):
            fila = await similaridade.completa_a_fila(
                pedido="Kash Doll", limit=20, aviso={},
                ja_servidas=[_env("yt-dela")], country="BR",
            )

        assert len(fila) == 20, f"a fila parou em {len(fila)}"
        assert fila[0].id == "yt-dela", "perdeu a música que ele pediu"


class TestAFilaCheiaNaoPagaNada:
    async def test_20_de_20_nao_consulta_o_mercado(self) -> None:
        banco = AsyncMock(return_value=[_env("yt-novo")])
        cenas, tag = _esgotado()

        with cenas, tag, \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=banco):
            fila = await similaridade.completa_a_fila(
                pedido="x", limit=20, aviso={},
                ja_servidas=[_env(f"yt-{i}") for i in range(20)], country="BR",
            )

        assert len(fila) == 20
        assert banco.await_count == 0, "leu o índice sem precisar"
