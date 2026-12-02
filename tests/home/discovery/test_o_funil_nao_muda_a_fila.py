"""O rastro é um instrumento: com ele ou sem ele, a fila sai IDÊNTICA.

Cada `passo(...)` no caminho da estação lê listas já computadas e nunca devolve
nada. Este arquivo prova isso pelo FIO, não pela função: roda o mesmo degrau
duas vezes — `funil=None` (produção) e `funil=Funil()` (o rastro) — e exige a
mesma saída, id por id, na mesma ordem.

E prova a outra metade: com o funil ligado, cada caixa que o CSV promete
(`rastro=sim`) deixa um degrau com o id certo, e toda faixa servida aparece
no rastro.

Os cenários são os que rodam SEM rede e sem sorteio solto:

    parcial    `_publica_o_parcial_cedo`  → B4, O1, O2   (a 1ª visita)
    admissão   `_Batch.admit`             → B1, F1b, O1  (toda fonte passa aqui)
    saída      `queue_for`                → F1a, Z       (o corte e o exclude)
"""

from __future__ import annotations

import csv
import pathlib
import random
from unittest.mock import AsyncMock, patch

from hearqa_ai.home import queue_builder, radio
from hearqa_ai.home.discovery.funil import Funil
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.shared import sequencing

_CSV = pathlib.Path(__file__).resolve().parents[3] / "docs" / "mapa" / "caixas.csv"
# A classe REAL, capturada antes de qualquer patch: dentro do `with` que troca
# `random.Random`, chamar `random.Random(7)` chamaria o próprio substituto.
_Random = random.Random


def _ids_do_mapa() -> set[str]:
    with _CSV.open(encoding="utf-8", newline="") as f:
        return {linha["id"] for linha in csv.DictReader(f)}


def _env(vid: str, artista: str = "Artista", titulo: str | None = None) -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=titulo or f"{artista} - Musica {vid}", subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _batch(
    funil: Funil | None, parcial: list | None = None, *, per_artist_cap: int = 4,
) -> radio._Batch:
    b = radio._Batch(
        requisicao=radio.Requisicao(
            seed="rock classico", anchor="", country=None, lang=None,
            limit=20, user_sub="u", genre=True, youtube_down=False,
            per_artist_cap=per_artist_cap, funil=funil,
        ),
        seeds=[],
    )
    b.parcial = parcial
    return b


def _ids(envs: list[MediaEnvelope]) -> list[str]:
    return [e.id for e in envs]


class TestAPublicacaoDoParcial:
    """`_publica_o_parcial_cedo` — o que o ouvinte recebe aos 2,5s."""

    async def _publica(self, funil: Funil | None) -> list[str]:
        parcial: list[MediaEnvelope] = []
        b = _batch(funil, parcial)
        fresh = [_env(f"yt-{i}", f"Artista {i % 8}") for i in range(30)]
        # ⚠️ O SORTEIO É REAL E SEM SEMENTE, e MEDI onde ele nasce: `_spaced`
        # sem `rng` chega a `round_robin_by_key`, que faz `random.Random()` —
        # uma instância nova por chamada, semeada pelo sistema. `random.seed`
        # global não a alcança (duas rodadas sem funil, ambas semeadas, deram
        # filas diferentes). Fixar o CONSTRUTOR é o que faz a comparação medir
        # o FUNIL, e não o acaso.
        with patch.object(sequencing.random, "Random",
                          new=lambda *a, **k: _Random(7)), \
             patch.object(radio, "_com_as_famosas",
                          new=AsyncMock(side_effect=lambda b, p, lim: p)), \
             patch.object(radio.fame, "vereditos_do_banco",
                          new=AsyncMock(return_value={})):
            await radio._publica_o_parcial_cedo(b, fresh)
        return _ids(parcial)

    async def test_a_fila_e_identica_com_e_sem_funil(self) -> None:
        sem = await self._publica(None)
        com = await self._publica(Funil(pedido="rock classico"))
        assert sem == com, (
            "o rastro mudou a fila publicada — um instrumento que altera o que "
            "mede é pior que nenhum"
        )
        assert sem, "o cenário não publicou nada; o teste não mede o fio"

    async def test_as_caixas_prometidas_deixam_degrau(self) -> None:
        funil = Funil(pedido="rock classico")
        servidas = await self._publica(funil)
        nomes = [d.nome for d in funil.degraus]
        assert set(nomes) <= _ids_do_mapa(), (
            f"degrau com id que o mapa não conhece: {set(nomes) - _ids_do_mapa()}"
        )
        for caixa in ("B4", "O1", "O2"):
            assert caixa in nomes, f"a 1ª visita passou por {caixa} e não deixou rastro"
        o2 = next(d for d in reversed(funil.degraus) if d.nome == "O2")
        faltam = [i for i in servidas if i not in o2.faixas]
        assert not faltam, f"faixas servidas sem rastro na O2: {faltam}"
        b4 = next(d for d in funil.degraus if d.nome == "B4")
        assert set(b4.faixas.values()) == {"sem veredito"}, (
            "sem veredito no banco, B4 tem de marcar 'sem veredito' — "
            f"marcou {set(b4.faixas.values())}"
        )


class TestAAdmissaoNoLote:
    """`_Batch.admit` — o único `pool.append` do módulo."""

    def _admite(self, funil: Funil | None) -> list[str]:
        b = _batch(funil, per_artist_cap=2)
        fila = [
            _env("a1", "Ato A"), _env("a2", "Ato A"), _env("a3", "Ato A"),  # 3º estoura o teto
            _env("b1", "Ato B"), _env("b1", "Ato B"),                       # duplicata
            _env("c1", "Ato C"),
        ]
        for e in fila:
            b.admit(e)
        return _ids(b.pool)

    def test_o_pool_e_identico_com_e_sem_funil(self) -> None:
        assert self._admite(None) == self._admite(Funil())

    def test_cada_recusa_vira_motivo_na_caixa_certa(self) -> None:
        funil = Funil()
        pool = self._admite(funil)
        por_caixa = {d.nome: d for d in funil.degraus}
        assert set(por_caixa) <= _ids_do_mapa()
        assert por_caixa["B1"].faixas.get("a1") == "admitida"
        assert por_caixa["F1b"].motivos == {"duplicata": 1}
        assert por_caixa["O1"].motivos == {"teto_artista": 1}
        assert "a3" not in pool and por_caixa["O1"].faixas["a3"] == "teto_artista"


class TestASaidaDaFila:
    """`queue_for` — o exclude e o corte, a última caixa antes do ouvinte."""

    async def _saida(self, funil: Funil | None) -> list[str]:
        lote = [_env(f"yt-{i}", f"Artista {i}") for i in range(25)]
        # `queue_for` importa `build_radio_batch` DENTRO da função, então o
        # nome a trocar é o do módulo de origem.
        with patch.object(radio, "build_radio_batch",
                          new=AsyncMock(return_value=lote)):
            itens = await queue_builder.queue_for(
                "u", seed="rock classico", genre=True,
                exclude=["yt-0", "yt-7"], limit=20, funil=funil,
            )
        return _ids(itens)

    async def test_a_saida_e_identica_com_e_sem_funil(self) -> None:
        sem = await self._saida(None)
        com = await self._saida(Funil())
        assert sem == com and len(sem) == 20

    async def test_exclude_e_corte_deixam_rastro(self) -> None:
        funil = Funil()
        servidas = await self._saida(funil)
        por_caixa = {d.nome: d for d in funil.degraus}
        assert set(por_caixa) <= _ids_do_mapa()
        assert por_caixa["F1a"].motivos == {"ja_tocou": 2}
        assert por_caixa["F1a"].faixas["yt-0"] == "ja_tocou"
        assert por_caixa["Z"].motivos == {"corte": 3}, (
            "25 entraram, 2 já tocaram, 20 saem: o corte tira 3"
        )
        assert all(por_caixa["Z"].faixas[i] == "admitida" for i in servidas)
