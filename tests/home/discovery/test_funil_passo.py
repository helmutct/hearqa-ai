"""`passo` e `passo_de_uma`: o rastro por faixa é inerte, limitado e invisível no log.

O `Funil` existia com a estrutura certa e dois call sites. Estas duas funções
são o que o liga às caixas do mapa — e um instrumento só pode existir se for
provado que NÃO muda o que mede. Três propriedades, cada uma com o seu teste:

    inerte     `funil=None` devolve na 1ª linha; listas nunca são alteradas
    limitado   `_MAX_FAIXAS` vira `truncado["faixas"]`, nunca crescimento
    invisível  `evento()` não serializa `faixas` nem `rodada` — o rastro por
               faixa é lido no processo, não no log
"""

from __future__ import annotations

from dataclasses import dataclass

from hearqa_ai.home.discovery import funil as mod
from hearqa_ai.home.discovery.funil import Funil, passo, passo_de_uma


@dataclass
class _Faixa:
    id: str
    title: str = "Uma Musica"
    subtitle: str = "Um Ato"


def _lote(n: int, prefixo: str = "t") -> list[_Faixa]:
    return [_Faixa(id=f"{prefixo}{i}") for i in range(n)]


class TestInerte:
    def test_funil_none_nao_faz_nada_e_nao_levanta(self) -> None:
        antes = _lote(5)
        depois = antes[:2]
        passo(None, "Y3", antes, depois, motivo="fora_do_alvo")
        passo_de_uma(None, "B1", antes[0], "duplicata")
        assert [f.id for f in antes] == ["t0", "t1", "t2", "t3", "t4"]
        assert [f.id for f in depois] == ["t0", "t1"]

    def test_as_listas_de_entrada_nao_sao_tocadas(self) -> None:
        f = Funil(pedido="x")
        antes = _lote(4)
        depois = [antes[1], antes[3]]
        copia_antes, copia_depois = list(antes), list(depois)
        passo(f, "O2", antes, depois, motivo="nao_famosa")
        assert antes == copia_antes and depois == copia_depois

    def test_entrada_lixo_nao_levanta(self) -> None:
        f = Funil()
        passo(f, "Z", None, None)
        passo(f, "Z", [object()], [object()], renomeadas={"a": "b"}, reposto=("indice", 2))
        passo_de_uma(f, "B1", object(), "estrutura")
        assert f.degraus  # registrou algo e seguiu vivo


class TestOQueRegistra:
    def test_quem_ficou_e_admitida_quem_saiu_leva_o_motivo(self) -> None:
        f = Funil(pedido="forro")
        antes = _lote(4)
        depois = [antes[0], antes[2]]
        passo(f, "Y3", antes, depois, motivo="fora_do_alvo")
        d = f.degraus[-1]
        assert d.nome == "Y3"
        assert (d.entraram, d.sairam, d.perdeu) == (4, 2, 2)
        assert d.faixas == {
            "t0": "admitida", "t1": "fora_do_alvo",
            "t2": "admitida", "t3": "fora_do_alvo",
        }
        assert d.motivos == {"fora_do_alvo": 2}
        assert d.exemplos["fora_do_alvo"] == ["Um Ato / Uma Musica"]

    def test_renomeadas_e_reposto(self) -> None:
        f = Funil()
        antes = _lote(2)
        passo(f, "LB", antes, antes, renomeadas={"t1": "Kuarup Produtora → Xangai"})
        passo(f, "B5", [], _lote(3, "n"), reposto=("indice", 3))
        lb, b5 = f.degraus[-2], f.degraus[-1]
        assert lb.faixas["t1"] == "renomeada: Kuarup Produtora → Xangai"
        assert lb.faixas["t0"] == "admitida"
        assert b5.repostos == {"indice": 3} and b5.repos == 3

    def test_estados_marca_cada_faixa_sem_cortar(self) -> None:
        """B4 lê o veredito de cada faixa; nada entra nem sai."""
        f = Funil()
        lote = _lote(3)
        passo(f, "B4", lote, lote, estados={"t0": "famosa", "t2": "sem veredito"})
        d = f.degraus[-1]
        assert (d.entraram, d.sairam, d.perdeu) == (3, 3, 0)
        assert d.faixas == {"t0": "famosa", "t1": "admitida", "t2": "sem veredito"}
        assert d.motivos == {}

    def test_a_rodada_e_carimbada_no_degrau(self) -> None:
        f = Funil()
        passo(f, "R", _lote(1), _lote(1))
        f.rodada = 2
        passo(f, "R", _lote(1), _lote(1))
        assert [d.rodada for d in f.degraus] == [0, 2]

    def test_passo_de_uma_acumula_no_degrau_da_rodada(self) -> None:
        f = Funil()
        a, b, c = _lote(3)
        passo_de_uma(f, "B1", a)
        passo_de_uma(f, "B1", b, "duplicata")
        passo_de_uma(f, "B1", c, "teto_artista")
        f.rodada = 1
        passo_de_uma(f, "B1", a)
        assert len(f.degraus) == 2, "um degrau por (caixa, rodada)"
        d0, d1 = f.degraus
        assert (d0.entraram, d0.sairam) == (3, 1)
        assert d0.faixas == {"t0": "admitida", "t1": "duplicata", "t2": "teto_artista"}
        assert d0.motivos == {"duplicata": 1, "teto_artista": 1}
        assert (d1.rodada, d1.entraram, d1.sairam) == (1, 1, 1)


class TestLimitado:
    def test_acima_do_teto_conta_em_truncado_em_vez_de_crescer(self) -> None:
        f = Funil()
        antes = _lote(mod._MAX_FAIXAS + 40)
        passo(f, "B6", antes, antes)
        d = f.degraus[-1]
        assert len(d.faixas) == mod._MAX_FAIXAS
        assert f.truncado["faixas"] == 40
        assert d.entraram == mod._MAX_FAIXAS + 40, "o AGREGADO continua completo"


class TestInvisivelNoLog:
    def test_evento_nao_serializa_faixas_nem_rodada(self) -> None:
        """⚠️ O MOTIVO ORIGINAL de o funil recusar rastro por faixa era o
        volume no log. A resposta é: o rastro por faixa fica na memória e
        `evento()` continua exatamente o que era."""
        f = Funil(pedido="x")
        f.rodada = 3
        passo(f, "O1", _lote(3), _lote(2), motivo="fora_do_sorteio")
        ev = f.evento()
        assert "rodada" not in ev
        for d in ev["degraus"]:
            assert "faixas" not in d and "rodada" not in d
        assert ev["degraus"][0]["motivos"] == {"fora_do_sorteio": 1}, (
            "3 entraram, 2 ficaram: UMA caiu — o agregado continua certo"
        )
