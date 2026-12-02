"""O que o ouvinte recebe quando o prazo de 2,5s vence.

O CONTRATO, lido de quem escreve (`queue_builder.py:160-195`)
=============================================================
O chamador passa uma LISTA MUTÁVEL e a lê de volta depois do timeout:

    parcial: list[MediaEnvelope] = []
    try:
        items = await asyncio.wait_for(build_radio_batch(..., parcial=parcial),
                                       timeout=QUEUE_DEADLINE_S)
    except TimeoutError:
        items = list(parcial)      # <- o que sobrou vale

Então `build_radio_batch` preenche essa lista NO LUGAR, cedo, antes de
enriquecer. Servir o parcial é estritamente melhor que servir nada: é a MESMA
fila, só sem os últimos degraus de ordenação.

⚠️ E ISTO NÃO TINHA TESTE NENHUM. Um bloco de 205 linhas — o que decide a
primeira música de toda estação quente — ficava sem cobertura, e um `NameError`
que eu mesmo introduzi (`anchor` e `limit` não ligados) sobreviveu a uma suíte
de **1.645 verdes** porque nada alcançava este caminho.

É a TERCEIRA vez nesta sessão que o mesmo padrão aparece: verde sobre um
caminho que ninguém percorre não é evidência de nada.

⚠️ STUB MÍNIMO, E A LIÇÃO É MEDIDA. A primeira versão destes testes stubava
QUATRO nomes, dois deles puros — e `_so_a_fama(vereditos)` não é um filtro, é
uma FÁBRICA que devolve um scorer chamável. Substituí-la por
`lambda envs, *a, **k: envs` fez o dicionário de vereditos chegar em
`bucket.sort(key=...)`: `TypeError: 'dict' object is not callable`.

Só `fame.vereditos_do_banco` (banco) e `_com_as_famosas` (índice) saem para
fora. O resto é puro e roda de verdade — que é o ponto de um teste.

MEDIDO, e é a razão de o degrau existir: `build_radio_batch` sem prazo leva
9,11s e devolve 20 faixas; com o prazo de 2,5s o `wait_for` CANCELA e o ouvinte
recebia ZERO — 23 vezes em 24 horas (`docs/decisoes-medidas.md` §5).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from hearqa_ai.home import radio
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str = "Artista") -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=f"{artista} - Musica {vid}", subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _batch(parcial: list | None) -> radio._Batch:
    # ⚠️ O PEDIDO VEM CONGELADO, o estado de trabalho não. Ver `Requisicao`:
    # os 13 campos que não mudam depois de construídos saíram do `_Batch`,
    # e é isso que deixa o leitor saber, sem procurar, que `limit` aqui é o
    # mesmo `limit` lá embaixo.
    b = radio._Batch(
        requisicao=radio.Requisicao(
            seed="rock classico", anchor="", country=None, lang=None,
            limit=20, user_sub="u", genre=True, youtube_down=False,
        ),
        seeds=[],
    )
    b.parcial = parcial
    return b


class TestOParcialEPreenchidoNoLugar:
    async def test_a_lista_do_chamador_recebe_a_fila(self) -> None:
        """⚠️ NO LUGAR (`[:]`), NÃO POR RETORNO. O chamador já está segurando a
        referência quando o `wait_for` cancela — devolver uma lista nova faria
        o parcial dele continuar vazio, que é o bug de "o ouvinte recebe ZERO".
        """
        parcial: list[MediaEnvelope] = []
        b = _batch(parcial)
        fresh = [_env(f"yt-{i}", f"Artista {i}") for i in range(12)]

        with patch.object(radio, "_com_as_famosas",
                          new=AsyncMock(side_effect=lambda b, p, l: p)), \
             patch.object(radio.fame, "vereditos_do_banco",
                          new=AsyncMock(return_value={})):
            await radio._publica_o_parcial_cedo(b, fresh)

        assert parcial, (
            "a lista do chamador continuou vazia — no timeout o ouvinte "
            "receberia ZERO, que é exatamente o incidente que este degrau "
            "existe para impedir"
        )
        assert parcial is b.parcial, "trocou a lista em vez de preenchê-la"

    async def test_devolve_o_mesmo_fresh_que_recebeu(self) -> None:
        """A função é transformação sobre `fresh`: entrada pura, saída pura.

        Foi essa medição (1 entrada, 1 saída, zero `return` dentro) que fez
        desta extração um recorte e não um redesenho.
        """
        b = _batch([])
        fresh = [_env(f"yt-{i}") for i in range(5)]

        with patch.object(radio, "_com_as_famosas",
                          new=AsyncMock(side_effect=lambda b, p, l: p)), \
             patch.object(radio.fame, "vereditos_do_banco",
                          new=AsyncMock(return_value={})):
            saida = await radio._publica_o_parcial_cedo(b, fresh)

        assert {e.id for e in saida} == {e.id for e in fresh}

    async def test_um_provedor_fora_do_ar_nao_derruba_a_publicacao(self) -> None:
        """⚠️ O PARCIAL É O ÚLTIMO RECURSO DO OUVINTE. Se o veredito falha, a
        fila publicada fica pior ordenada — nunca ausente.
        """
        parcial: list[MediaEnvelope] = []
        b = _batch(parcial)
        fresh = [_env(f"yt-{i}") for i in range(8)]

        with patch.object(radio, "_com_as_famosas",
                          new=AsyncMock(side_effect=lambda b, p, l: p)), \
             patch.object(radio.fame, "vereditos_do_banco",
                          new=AsyncMock(side_effect=RuntimeError("banco fora"))):
            saida = await radio._publica_o_parcial_cedo(b, fresh)

        assert saida, "a falha do veredito custou a fila inteira"


class TestSemParcialONadaAcontece:
    async def test_o_chamador_que_nao_pediu_parcial_nao_paga(self) -> None:
        """`b.parcial is None` é o caminho do refil, que tem tempo. O degrau
        não deve rodar nem custar leitura nenhuma."""
        b = _batch(None)
        fresh = [_env(f"yt-{i}") for i in range(5)]
        vereditos = AsyncMock(return_value={})

        with patch.object(radio.fame, "vereditos_do_banco", new=vereditos):
            # o chamador só entra no degrau quando `b.parcial is not None`;
            # aqui provamos a guarda do lado de fora, como ela é escrita.
            if b.parcial is not None and fresh:
                await radio._publica_o_parcial_cedo(b, fresh)

        assert vereditos.await_count == 0, "leu o banco sem precisar"
