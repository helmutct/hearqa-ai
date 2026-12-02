"""Acima do piso a fila é curta e boa; abaixo dele degrada para poder ouvir.

⚠️ A REGRA INVERTEU, E ESTE ARQUIVO É A INVERSÃO. Até 2026-11-22 o comprimento
era inegociável e a qualidade cedia — *"as 20 músicas famosas precisam sempre
ser retornadas"* — e `test_a_fila_chega_a_20.py` existe para prender aquilo. O
fundador trocou os dois lados:

    "esse app nao vai ser mais para o mundo inteiro, primeiro tenho que fazer
     funciona para mim. em casos dificeis podemos retornar menos de 20 musicas
     (...) mas o que trazer precisa ser famoso e sem repeticao"

    "piso de 8 com trazer o que tem até 20"

⚠️ O PISO NÃO É NÚMERO-ALVO, e a diferença é o que o separa da régua rejeitada
quatro vezes. Não há meta de 8: a fila entrega o que a cena TEM. O 8 é o ponto
onde a degradação volta a ser permitida, porque abaixo dele a fila é curta
demais para ouvir.

O número saiu de medição, não de intuição — famosas E distintas nas 5 cenas
guardadas: forró 11, classic rock 8, reggae 3, maracatu 0, fado 0.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import policy
from hearqa_ai.home.fila import _com_reserva, _so_as_famosas
from hearqa_ai.home.ordenacao import _completa_repetindo
from tests.ast_helpers import envelope


def _lote(*, famosas: int, fundas: int = 0, sem: int = 0):
    """Um lote com vereditos conhecidos, na ordem famosa → sem → funda."""
    envs, vereditos = [], {}
    from hearqa_ai.home.discovery import fame

    for i in range(famosas):
        e = envelope(f"Famosa {i}", f"Ato Famoso {i}", vid=f"f{i}")
        envs.append(e)
        vereditos[fame.chave_de(e).sk] = "famosa"
    for i in range(sem):
        e = envelope(f"Nunca Julgada {i}", f"Ato Mudo {i}", vid=f"s{i}")
        envs.append(e)
        vereditos[fame.chave_de(e).sk] = None
    for i in range(fundas):
        e = envelope(f"Funda {i}", f"Ato Fundo {i}", vid=f"d{i}")
        envs.append(e)
        vereditos[fame.chave_de(e).sk] = "funda"
    return envs, vereditos


class TestAcimaDoPisoAFilaNaoAnexaMaterialPior:
    """A regra nova: qualidade é o inegociável, comprimento cede."""

    def test_com_o_piso_de_famosas_a_funda_fica_fora(self) -> None:
        envs, vereditos = _lote(famosas=policy.PISO_SERVIVEL, fundas=25)
        fila = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(fila) == policy.PISO_SERVIVEL, (
            "uma `funda` entrou para encher vaga acima do piso — é a regra "
            "que o fundador revogou"
        )

    @pytest.mark.parametrize("famosas", [11, 15, 19])
    def test_acima_do_piso_entrega_so_as_famosas(self, famosas: int) -> None:
        """11 é o forró real; 15 e 19 são acima dele e abaixo de 20."""
        envs, vereditos = _lote(famosas=famosas, fundas=25)
        fila = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(fila) == famosas

    def test_abaixo_do_piso_a_degradacao_CONTINUA(self) -> None:
        """⚠️ O OUTRO LADO DA REGRA. Uma fila de 3 é curta demais para ouvir,
        e aí completar com material pior é melhor que entregar quase nada."""
        envs, vereditos = _lote(famosas=3, fundas=25)
        fila = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(fila) > 3, (
            "abaixo do piso a fila parou de degradar — o piso virou filtro"
        )

    def test_com_limit_cheio_de_famosas_nada_muda(self) -> None:
        """O caminho antigo continua: 20 famosas servem 20."""
        envs, vereditos = _lote(famosas=25)
        assert len(_so_as_famosas(envs, vereditos, 20)) == 20

    def test_a_ABSTENCAO_continua_entrando_acima_do_piso(self) -> None:
        """⚠️ A INVARIANTE QUE O C418 CUSTOU. "Nunca perguntei" fica no MEIO,
        nunca atrás de "o juiz disse que não". É o que mantém fado, enka e
        qawwali servíveis quando o juiz nunca rodou naquela cena — e é por isso
        que só a `funda` sai, não o grupo sem veredito.
        """
        envs, vereditos = _lote(famosas=policy.PISO_SERVIVEL, sem=6, fundas=25)
        fila = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(fila) == policy.PISO_SERVIVEL + 6, (
            "a abstenção foi cortada junto com a `funda` — o estado ausente "
            "nunca pontua abaixo do pior estado conhecido"
        )


class TestAcimaDoPisoNaoSeRepete:
    """*"em 20 resultados (uma única playlist) repetição não pode acontecer"* —
    a proibição mais dura das duas, e a que o comprimento atropelava."""

    def _fila(self, n: int):
        return [envelope(f"Musica {i}", f"Ato {i}", vid=f"r{i}") for i in range(n)]

    def test_acima_do_piso_nao_repete_para_encher(self) -> None:
        tem = self._fila(policy.PISO_SERVIVEL)
        fila = _completa_repetindo(
            disponiveis=tem, ouvidas_recentes=[e.id for e in tem],
            todas=tem, limit=20,
        )
        assert len(fila) == policy.PISO_SERVIVEL
        assert len({e.id for e in fila}) == len(fila), "repetiu acima do piso"

    def test_abaixo_do_piso_repete_para_poder_ouvir(self) -> None:
        tem = self._fila(3)
        extra = self._fila(10)
        fila = _completa_repetindo(
            disponiveis=tem, ouvidas_recentes=[e.id for e in extra],
            todas=extra, limit=20,
        )
        assert len(fila) > 3, (
            "abaixo do piso parou de completar — uma fila de 3 não se ouve"
        )

    def test_a_fila_cheia_continua_intocada(self) -> None:
        tem = self._fila(20)
        fila = _completa_repetindo(
            disponiveis=tem, ouvidas_recentes=[], todas=tem, limit=20,
        )
        assert len(fila) == 20


class TestOPisoNaoEUmaRegua:
    """⚠️ O crivo que esta base aplica a todo número novo."""

    def test_o_piso_nao_e_piso_de_CONTAGEM_externa(self) -> None:
        """Não é ouvintes, views, nem posição absoluta: é quantas faixas a
        própria cena entregou com qualidade. Um piso de contagem externa vira
        filtro de idioma — Amália Rodrigues tem 30.239 ouvintes."""
        envs, vereditos = _lote(famosas=policy.PISO_SERVIVEL)
        fila = _so_as_famosas(envs, vereditos, 20)
        assert len(fila) == policy.PISO_SERVIVEL, (
            "o piso passou a depender de algo que não é a própria fila"
        )

    def test_o_piso_nao_vira_META(self) -> None:
        """Uma cena com 11 entrega 11, não 8 nem 20. O piso não é alvo."""
        envs, vereditos = _lote(famosas=11, fundas=9)
        assert len(_so_as_famosas(envs, vereditos, _com_reserva(20))) == 11

    def test_o_piso_vale_para_qualquer_cena(self) -> None:
        """Nenhuma cena é nomeada no CÓDIGO: a regra é relativa à fila.

        ⚠️ Olha o código, não o docstring: as medições citam cenas reais de
        propósito (é o antes/depois em 3 mercados que o processo exige), e um
        teste que proibisse o nome no comentário proibiria a medição.
        """
        import ast
        import inspect

        for fn in (_so_as_famosas, _completa_repetindo):
            arvore = ast.parse(inspect.getsource(fn).lstrip())
            # tira os docstrings: sobra só o que decide
            for no in ast.walk(arvore):
                if isinstance(no, ast.Expr) and isinstance(no.value, ast.Constant):
                    no.value.value = ""
            codigo = ast.unparse(arvore).lower()
            for cena in ("forró", "forro", "fado", "classic rock", "sertanejo"):
                assert cena not in codigo, (
                    f"{cena!r} apareceu no código de {fn.__name__} — é cena "
                    "de calibração"
                )
