"""O teto por artista corre na SEQUÊNCIA, não só no caminho do pool.

A QUINTA OCORRÊNCIA DA MESMA ARMADILHA
======================================
`test_o_teto_vale_nos_dois_retornos.py` documenta as quatro primeiras e cita o
que `radio.py` escreve: *"toda regra que decide o CONTEÚDO da fila precisa
correr nos dois retornos"*. O teto por artista passou a correr em
`_do_pool_guardado` — e `ordena_a_fila`, a sequência que os caminhos de
COMPLETAR usam, continuava sem ele.

⚠️ E `_spaced` NÃO É UM TETO. O docstring dele diz "rodízio por artista: um
artista não pode dominar o lote", e isso é verdade enquanto há outros artistas:
`round_robin_by_key` cicla pelos grupos até atingir `limit`, e quando os outros
grupos se esgotam a rotação **volta ao mesmo artista** e preenche o resto com
ele. Rodízio espaça; ele não limita.

MEDIDO em forró, na fila realmente servida:

    das 23 faixas FAMOSAS do pool, 6 são de um artista só (um DVD ao vivo)
    a fila abriu com 6 dele nas 8 primeiras vagas

E com o teto que JÁ EXISTE, a mesma cena dá 21 famosas de 14 artistas, no
máximo 4 por artista.

⚠️ NENHUM NÚMERO NOVO, e isto é o que separa este conserto de uma régua.
`per_artist_cap` é calculado em `build_radio_batch` como `limit // 6` e já
governa o caminho do pool. Medido nos 5 pools do banco, aplicá-lo aqui não
derruba nenhuma cena abaixo do piso: forró perde 3 faixas de 39, e as outras
quatro perdem ZERO.
"""

from __future__ import annotations

from collections import Counter

import pytest

from hearqa_ai.home import ordenacao
from hearqa_ai.home.discovery import identity
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str, titulo: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=f"{artista} - {titulo}",
        subtitle=artista, durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class _BatchFalso:
    """O mínimo que `ordena_a_fila` lê — nada de rede."""

    def __init__(self, teto: int) -> None:
        self.per_artist_cap = teto
        self.seeds: list[str] = []
        self.genre = True
        self.anchor = ""
        self.funil = None


def _dominado_por_um(quantas: int, outros: int) -> list[MediaEnvelope]:
    """`quantas` faixas de um artista, mais uma de cada um de `outros`."""
    pool = [
        _env(f"d{i}", "Calcinha Preta", f"Musica Dele {i}")
        for i in range(quantas)
    ]
    pool += [
        _env(f"o{i}", f"Artista {i}", f"Musica {i}") for i in range(outros)
    ]
    return pool


@pytest.mark.asyncio
async def test_um_artista_nao_passa_do_teto_mesmo_sem_outros_para_alternar():
    """O caso que o rodízio não pega: os outros artistas se esgotam."""
    b = _BatchFalso(teto=4)
    pool = _dominado_por_um(8, 4)

    fila = await ordenacao.ordena_a_fila(b, pool, limit=20, anchor="")

    por_artista = Counter(
        identity.artist_key(identity.artist_of(e)) for e in fila
    )
    assert por_artista["calcinha preta"] <= 4, (
        f"um artista ficou com {por_artista['calcinha preta']} vagas e o teto "
        "é 4 — o rodízio voltou a ele quando os outros acabaram"
    )


@pytest.mark.asyncio
async def test_o_teto_nao_derruba_quem_estava_abaixo_dele():
    """Pool variado: o teto não pode tirar nada."""
    b = _BatchFalso(teto=4)
    pool = [_env(f"v{i}", f"Artista {i}", f"Musica {i}") for i in range(12)]

    fila = await ordenacao.ordena_a_fila(b, pool, limit=20, anchor="")

    assert len(fila) == 12, (
        "nenhum artista repete neste pool, então o teto não tem o que cortar"
    )


@pytest.mark.asyncio
async def test_a_estacao_de_artista_nao_e_limitada():
    """⚠️ RESERVA, NUNCA TETO. Numa estação DE um artista, ele é o pedido —
    `_spaced` já reserva uma fatia para ele, e limitá-lo aqui serviria uma
    estação de Queen sem Queen."""
    b = _BatchFalso(teto=4)
    pool = _dominado_por_um(8, 2)

    fila = await ordenacao.ordena_a_fila(
        b, pool, limit=20, anchor="Calcinha Preta"
    )

    por_artista = Counter(
        identity.artist_key(identity.artist_of(e)) for e in fila
    )
    assert por_artista["calcinha preta"] > 4, (
        "numa estação DE artista o âncora não leva teto — ele é o pedido"
    )


@pytest.mark.asyncio
async def test_sem_teto_declarado_nada_e_cortado():
    """`per_artist_cap` ausente ou zero é abstenção, não 'corte tudo'."""
    b = _BatchFalso(teto=0)
    pool = _dominado_por_um(8, 2)

    fila = await ordenacao.ordena_a_fila(b, pool, limit=20, anchor="")

    assert len(fila) == 10, (
        "sem teto declarado a sequência não inventa um — o estado ausente "
        "nunca pontua abaixo do pior estado conhecido"
    )


class TestACatraca:
    def test_a_sequencia_aplica_o_teto(self):
        """Por AST: se a chamada sair, o rodízio volta a parecer suficiente —
        e ele não é, porque espaçar não é limitar."""
        import sys

        sys.path.insert(0, "tests")
        from ast_helpers import chama

        assert chama(ordenacao.ordena_a_fila, "_cap_por_artista"), (
            "`ordena_a_fila` não aplica o teto por artista: `_spaced` só "
            "espaça, e quando os outros artistas se esgotam a rotação volta "
            "ao mesmo"
        )
