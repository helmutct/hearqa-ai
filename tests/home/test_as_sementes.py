"""Quais sementes a requisição compra — o gasto mais caro do produto.

POR QUE ESTE ARQUIVO EXISTE
===========================
Cada semente vira uma busca de **100 unidades**, de um balde de ~100 CHAMADAS
por dia para o produto INTEIRO. Errar aqui não deixa a fila feia: deixa a música
parada para todo mundo até a meia-noite do Pacífico.

⚠️ E ELE EXISTE PORQUE A EXTRAÇÃO ME PEGOU. Ao mover este bloco para
`discovery/sementes.py`, um `replace` cego trocou a constante `_MAX_SEED_SET`
por um nome de parâmetro DENTRO DE OUTRA FUNÇÃO (`_index_first`), deixando um
`NameError` vivo na árvore. **A suíte ficou verde**, porque nenhum teste tocava
o módulo extraído — a cobertura que existia morreu com `test_radio_variety.py`
e eu não a repus.

O teto é keyword OBRIGATÓRIA: um default recriaria dentro de `discovery/` a
constante que `policy.py` manda ficar em `radio.py`, por ser "orçamento de COTA,
não de conteúdo".
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.discovery import sementes


class TestOTetoDeCotaEObrigatorio:
    def test_chamar_sem_o_teto_e_erro(self) -> None:
        """⚠️ Um default aqui seria a constante de cota duplicada — e é assim
        que dois números que deviam ser um divergem em silêncio."""
        import inspect

        sig = inspect.signature(sementes.build_seed_set)
        p = sig.parameters["teto_de_sementes"]
        assert p.default is inspect.Parameter.empty, (
            "o teto ganhou default: a cota voltou a ser invisível no chamador"
        )
        assert p.kind is inspect.Parameter.KEYWORD_ONLY, (
            "o teto tem de ser nomeado na chamada, para ser legível junto da "
            "decisão que o gasta"
        )

    @pytest.mark.parametrize("genre,evolve,caminho", [
        (False, None, "retorno final, sem evolução"),
        # ⚠️ TRÊS SEMENTES DE EVOLUÇÃO, E O NÚMERO NÃO É ARBITRÁRIO.
        #
        # `_EVOLVE_CAP = 3` — produção trunca `evolve` em três —, enquanto
        # `reserve = min(len(evolve_seeds), 2)` trava em DOIS. Com três, a
        # concatenação rende `(teto - 2) + 3 = teto + 1`: **uma busca a mais
        # que o orçamento**, e só `out[:teto_de_sementes]` a impede.
        #
        # Sem este caso o corte final é aritmeticamente redundante e a mutação
        # que o apaga SOBREVIVE — foi o que aconteceu duas vezes aqui.
        (False, ["cena a", "cena b", "cena c"], "retorno final, 3 evoluções"),
        (True, None, "rabo de gênero"),
    ])
    async def test_o_teto_LIMITA_o_que_e_devolvido(
        self, genre: bool, evolve: list[str] | None, caminho: str
    ) -> None:
        """A promessa que importa: pedir 2 nunca devolve 5.

        ⚠️ SÃO DOIS CORTES PELO TETO, E A PRIMEIRA VERSÃO DESTE TESTE NÃO
        TOCAVA NENHUM DOS DOIS. Ela passava `genre=True` e saía por um retorno
        ANTERIOR (o caminho do `_index_first`), então apagar
        `return out[:teto_de_sementes]` deixava os seis testes verdes — a
        mutação sobreviveu e o teste era enfeite.

        `build_seed_set` tem SEIS retornos. Todo caminho de gênero sai cedo; o
        corte final só é alcançado com `genre=False`. Por isso os dois casos:

            genre=False  -> `out[:teto_de_sementes]`          (retorno final)
            genre=True   -> `(nomeadas + win)[:teto_de_sementes]`  (rabo)

        Prender um e deixar o outro é o erro que este arquivo já cometeu três
        vezes: consertar uma saída e esquecer a irmã.
        """
        muitas = [(f"consulta {i}", (f"Artista {i}", f"Musica {i}"))
                  for i in range(12)]

        with patch.object(sementes, "_musicas_que_faltam",
                          new=AsyncMock(return_value=muitas)), \
             patch.object(sementes, "_variation_window",
                          return_value=[f"variacao {i}" for i in range(12)]), \
             patch.object(sementes, "_do_catalogo_do_ato",
                          new=AsyncMock(return_value=[])), \
             patch.object(sementes, "tag_top_artists",
                          new=AsyncMock(return_value=[])), \
             patch.object(sementes, "similar_seeds",
                          new=AsyncMock(return_value=[])), \
             patch.object(sementes, "track_listeners",
                          new=AsyncMock(return_value=500_000)), \
             patch("hearqa_ai.home.discovery.song_store.by_artist",
                   new=AsyncMock(return_value=[])):
            for teto in (1, 2, 4):
                geradas = await sementes.build_seed_set(
                    "rock classico", evolve, 0, genre=genre,
                    teto_de_sementes=teto,
                )
                assert len(geradas) <= teto, (
                    f"[{caminho}] pediu teto={teto} e recebeu {len(geradas)} "
                    "sementes — cada excedente é uma busca de 100 unidades de "
                    "um balde de ~100/dia para o produto inteiro"
                )


class TestOsUtilitariosDeTag:
    """`clean_tag`, `looks_generic` e `localise_national` são públicos porque o
    `radio.py` os chama — e três referências ficaram penduradas na extração."""

    def test_clean_tag_reduz_a_semente_a_uma_tag(self) -> None:
        assert sementes.clean_tag("rock classico") == "rock classico"
        assert sementes.clean_tag("") == ""

    def test_looks_generic_reconhece_pedido_sem_cena(self) -> None:
        """Uma semente genérica não vira âncora de artista — senão o rodízio
        procura um canal chamado "Sertanejo"."""
        assert sementes.looks_generic("musica") is True
        assert sementes.looks_generic("Cartola") is False

    def test_localise_national_e_NO_OP_sem_pais(self) -> None:
        """⚠️ A segurança inteira do degrau: uma semente que não diz "nacional"
        volta byte a byte igual."""
        for semente in ("rock", "samba", "Kash Doll", "sertanejo"):
            assert sementes.localise_national(semente, None) == semente
            assert sementes.localise_national(semente, "BR") == semente


class TestOModuloNaoConheceORadio:
    def test_nenhum_import_de_volta(self) -> None:
        """A direção é única: `radio` conhece `sementes`; `sementes` não conhece
        `radio`. Um import de volta cria ciclo cujo sintoma aparece longe da
        causa. `test_as_camadas.py` prende isso para todo o `discovery/`; aqui
        fica explícito no módulo que acabou de sair."""
        import ast
        import pathlib

        fonte = pathlib.Path(sementes.__file__).read_text(encoding="utf-8")
        arv = ast.parse(fonte)
        de_volta = [
            no.module for no in ast.walk(arv)
            if isinstance(no, ast.ImportFrom) and no.module
            and no.module.endswith("home.radio")
        ]
        assert not de_volta, f"sementes importa radio: {de_volta}"
