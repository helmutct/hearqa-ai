"""A conta do que falta não mistura duas escalas no mesmo campo.

`Target.rank` carrega DOIS significados e o campo `source` diz qual:

    source="tag"     o rank é a posição no catálogo do PRÓPRIO artista
    source="cena"    o rank é a posição na lista DA CENA
    source="pedido"  o rank é a posição na lista que o modelo devolveu

A conta de "quantos famosos faltam" comparava `rank < 10` nos três, então uma
cena de 100 músicas declarava faltar 10 — as outras 90 sumiam da conta, e a
conta é o PISO de quantas buscas o plano compra.

⚠️ ISTO NÃO É RÉGUA. O conserto REMOVE uma comparação de posições entre
escalas diferentes, que é o piso absoluto disfarçado que `target.py` proíbe.
Nenhum número novo entra.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest
from tests.ast_helpers import chama

from hearqa_ai.home.discovery import coverage as cov_mod
from hearqa_ai.home.discovery.coverage import Coverage
from hearqa_ai.home.discovery.target import Target


def _alvo(n: int, source: str) -> Target:
    return Target(artist=f"artista {n}", title=f"musica {n}", rank=n, source=source)


class TestOAlvoDaCenaNaoEDescartadoPelaPosicao:
    """Uma cena pede 100 músicas; a conta tem de dizer 100, não 10."""

    def test_cem_alvos_de_cena_faltando_contam_cem(self):
        c = Coverage(hits=[], missing=[_alvo(i, "cena") for i in range(100)])

        assert c.faltam_famosos == 100, (
            "a lista da cena tem 100 músicas que o banco não tem; a conta "
            "antiga dizia 10 porque comparava a posição NA CENA com um teto "
            "feito para posição NO ARTISTA"
        )

    def test_cem_alvos_de_cena_guardados_contam_cem(self):
        """A propriedade irmã tem a mesma condição, e o mesmo defeito."""
        c = Coverage(hits=[_alvo(i, "cena") for i in range(100)], missing=[])

        assert c.hits_famosos == 100

    def test_o_pedido_do_modelo_tambem_e_posicao_na_lista(self):
        c = Coverage(hits=[], missing=[_alvo(i, "pedido") for i in range(30)])

        assert c.faltam_famosos == 30


class TestATagContinuaIntraArtista:
    """Onde o rank É do artista, o teto continua valendo — e tem de valer."""

    def test_o_fundo_do_catalogo_do_artista_nao_conta_como_famoso(self):
        fundos = [_alvo(i, "tag") for i in range(Coverage.HITS_ATE, 40)]
        c = Coverage(hits=[], missing=fundos)

        assert c.faltam_famosos == 0, (
            "a 30ª música de um artista não é famosa, e a conta não deve "
            "comprar busca para ela"
        )

    def test_o_topo_do_catalogo_do_artista_conta(self):
        topo = [_alvo(i, "tag") for i in range(Coverage.HITS_ATE)]
        c = Coverage(hits=[], missing=topo)

        assert c.faltam_famosos == Coverage.HITS_ATE

    def test_as_duas_escalas_juntas_somam_cada_uma_pela_sua(self):
        """O caso real: a cena traz os dois tipos no mesmo pedido."""
        c = Coverage(
            hits=[],
            missing=[_alvo(i, "cena") for i in range(50)]
            + [_alvo(i, "tag") for i in range(40)],
        )

        assert c.faltam_famosos == 50 + Coverage.HITS_ATE


class TestNenhumAlvoNaoDerruba:
    def test_lista_vazia_conta_zero(self):
        assert Coverage().faltam_famosos == 0
        assert Coverage().hits_famosos == 0


class TestACondicaoLeSource:
    """A catraca: se a condição parar de ler `source`, as duas escalas voltam
    a ser comparadas como uma. Um teste de valor não pega isso — um defeito
    que descarta exatamente os alvos de `tag` passaria nas asserções acima."""

    def test_a_decisao_depende_do_campo_source(self):
        arv = ast.parse(textwrap.dedent(inspect.getsource(cov_mod._e_famoso)))
        campos = {n.attr for n in ast.walk(arv) if isinstance(n, ast.Attribute)}

        assert "source" in campos, (
            "`_e_famoso` decide sem olhar `source`, então está comparando "
            "posição na cena com posição no artista outra vez"
        )

    @pytest.mark.parametrize("prop", ["faltam_famosos", "hits_famosos"])
    def test_as_duas_propriedades_usam_o_mesmo_juiz(self, prop: str):
        """As duas tiveram a mesma condição defeituosa; separá-las de novo
        reabriria o defeito em uma delas só."""
        assert chama(getattr(Coverage, prop).fget, "_e_famoso"), (
            f"`{prop}` decide por conta própria; as duas respondem a mesma "
            "pergunta e precisam do mesmo juiz"
        )
