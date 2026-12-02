"""Quando o artista pedido não tem famosa, tocam famosas DO ESTILO dele.

O CASO, nas palavras do fundador
================================
    "eu nunca ouvi falar de Kash Doll, não quer dizer que ela não tenha uma
     famosa, mas pode não ter, nesse caso o app deveria trazer a música
     específica do usuário e enfileirar famosas NO ESTILO (não dela)."

O BURACO ERA ESTRUTURAL: nenhum caminho derivava a CENA de um artista. As cenas
vizinhas (`cena_vizinha.cenas_parecidas`) partem do PEDIDO, e para um nome
próprio pouco catalogado elas devolvem outros nomes igualmente desconhecidos.
MEDIDO no pool dela: 69 faixas / 12 artistas — 21 dela, 20 LightSkinKeisha, 19
Lakeyah, todas vizinhas por `similar_seeds` e nenhuma famosa.

`artist_top_tag` responde a pergunta que faltava. MEDIDO no banco vivo, sem
gastar uma unidade de YouTube:

    Kash Doll         -> rap           13 famosas no banco
    LightSkinKeisha   -> Hip-Hop       16
    Cartola           -> samba         60
    Saxon             -> heavy metal   50

⚠️ DEGRADA PELA SIMILARIDADE, NUNCA PELO COMPRIMENTO. É a regra inteira: "as 20
músicas famosas precisam sempre ser retornadas, o mais similar possível".
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home import radio
from hearqa_ai.home.discovery import similaridade
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=vid, durationSeconds=200,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestACenaDoArtistaCompletaAFila:
    async def test_o_caso_kash_doll(self) -> None:
        """A fila tem a música dela e completa com famosas do ESTILO."""
        dela = [_env("yt-kash-1")]
        do_estilo = [_env(f"yt-rap-{i}") for i in range(30)]
        aviso: dict[str, str] = {}

        with patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
                   new=AsyncMock(return_value="rap")), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=do_estilo)):
            fila = await similaridade._do_estilo_do_artista(
                pedido="Kash Doll", faltam=19, vistos={"yt-kash-1"},
                servidas=dela, aviso=aviso,
            )

        assert len(fila) == 20, f"a fila parou em {len(fila)}"
        assert fila[0].id == "yt-kash-1", "perdeu a música que ele pediu"
        assert aviso.get("similar_to") == "rap", (
            "completou em silêncio — o ouvinte não sabe de onde vieram as vagas"
        )
        assert aviso.get("similar_parcial") == "1"

    async def test_nao_repete_o_que_a_fila_ja_tem(self) -> None:
        ja = [_env("yt-A"), _env("yt-B")]
        with patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
                   new=AsyncMock(return_value="rap")), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=[_env("yt-A"), _env("yt-C")])):
            fila = await similaridade._do_estilo_do_artista(
                pedido="Kash Doll", faltam=18, vistos={"yt-A", "yt-B"},
                servidas=ja, aviso={},
            )

        ids = [e.id for e in fila]
        assert len(ids) == len(set(ids)), f"repetiu: {ids}"
        assert "yt-C" in ids

    async def test_sem_cena_nao_PERDE_o_que_havia(self) -> None:
        """Um pedido que não é artista (`musica pra dormir`) não tem top tag.

        ⚠️ O QUE SE PRENDE É NÃO PERDER, NÃO "não acrescentar". Este degrau se
        abstém de inventar uma cena — servir o que ninguém reconhece é pior
        que fila curta —, mas a escada CONTINUA: `_do_que_o_mercado_conhece`
        é o último degrau, e existe porque sem ele a fila voltava com 11 de 20
        (ver o docstring dele). Degrada pela SIMILARIDADE, nunca pelo
        comprimento.

        Este teste afirmava `fila == ja`, e passava por um motivo errado: sem
        banco local a leitura do último degrau falhava e ele não rendia nada.
        Com o banco local virando o padrão (2026-12) o degrau passou a rodar —
        o produto estava certo, a asserção não.
        """
        ja = [_env("yt-A")]
        with patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
                   new=AsyncMock(return_value=None)):
            fila = await similaridade._do_estilo_do_artista(
                pedido="musica pra dormir", faltam=19, vistos={"yt-A"},
                servidas=ja, aviso={},
            )
        assert fila[: len(ja)] == ja, "o degrau perdeu o que já estava servido"

    async def test_o_provedor_fora_do_ar_nao_derruba_o_pedido(self) -> None:
        """Mesma regra do teste acima: a falha de um degrau não pode CUSTAR o
        que já estava servido. O que vem depois dele é a escada seguindo."""
        ja = [_env("yt-A")]
        with patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
                   new=AsyncMock(side_effect=RuntimeError("lastfm fora"))):
            fila = await similaridade._do_estilo_do_artista(
                pedido="Kash Doll", faltam=19, vistos={"yt-A"},
                servidas=ja, aviso={},
            )
        assert fila[: len(ja)] == ja, "uma falha do degrau custou a fila que já existia"

    async def test_a_fila_cheia_nao_paga_nada(self) -> None:
        tag = AsyncMock(return_value="rap")
        with patch("hearqa_ai.home.discovery.similaridade.artist_top_tag", new=tag):
            fila = await similaridade._do_estilo_do_artista(
                pedido="Kash Doll", faltam=0, vistos=set(),
                servidas=[_env("yt-A")], aviso={},
            )
        assert len(fila) == 1
        assert tag.await_count == 0, "perguntou a cena sem precisar"


class TestAEscadaChegaAoDegrauNovo:
    async def test_a_cena_vizinha_vazia_cai_no_estilo_do_artista(self) -> None:
        """⚠️ O DEGRAU TEM DE SER ALCANÇÁVEL. Antes, `_da_cena_vizinha`
        devolvia a fila curta quando as vizinhas não respondiam — e a escada
        terminava ali, degradando pelo COMPRIMENTO."""
        ja = [_env(f"yt-{i}") for i in range(11)]
        do_estilo = [_env(f"yt-rap-{i}") for i in range(30)]

        with patch("hearqa_ai.home.discovery.similaridade.cena_vizinha.cenas_parecidas",
                   new=AsyncMock(return_value=[])), \
             patch("hearqa_ai.home.discovery.similaridade.artist_top_tag",
                   new=AsyncMock(return_value="rap")), \
             patch("hearqa_ai.home.discovery.similaridade.musicas_do_pedido.do_banco",
                   new=AsyncMock(return_value=do_estilo)):
            fila = await similaridade.completa_a_fila(
                pedido="Kash Doll", limit=20, aviso={},
                ja_servidas=ja,
            )

        assert len(fila) == 20, (
            f"a escada parou em {len(fila)} — o degrau do estilo não foi "
            "alcançado quando as vizinhas falharam"
        )


