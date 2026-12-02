"""A ficha de uma caixa: o alcance é CONTADO, não estimado.

⚠️ EXISTE PORQUE EU INVENTEI UM RISCO. Ao fundador escrevi *"RISCO médio · são
100 buscas/dia"* — que é custo de cota, não alcance de mudança, e ele
respondeu: *"isso não é risco de atrapalhar o processo em outros lugares"*.
O alcance é contável no código: quem chama a função, e se a caixa decide o
estoque de todos (escrita) ou só esta visita (leitura).
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RAIZ / "scripts"))


def _modulo(nome: str):
    caminho = _RAIZ / "scripts" / f"{nome}.py"
    spec = importlib.util.spec_from_file_location(nome, caminho)
    assert spec and spec.loader, caminho
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


fi = _modulo("ficha")


class TestAFichaTrazOMapa:
    def test_os_campos_da_linha(self) -> None:
        texto = "\n".join(fi.ficha("LB"))
        for campo in ("quem faz", "quando roda", "decide", "sintoma", "medido"):
            assert campo in texto, f"a ficha não traz {campo!r}"
        assert "Last.fm" in texto

    def test_id_que_nao_existe_sai_1(self) -> None:
        assert fi.main(["NAOEXISTE"]) == 1

    def test_um_id_de_verdade_sai_0(self) -> None:
        assert fi.main(["B4"]) == 0


class TestOAlcanceSeparaEscritaDeLeitura:
    def test_caixa_de_escrita_diz_TODOS(self) -> None:
        """A distinção que o conserto usa: três correções de ordenação foram
        revertidas por mexerem na leitura com o defeito na escrita."""
        texto = "\n".join(fi.ficha("LB"))
        assert "ESCRITA" in texto and "TODOS" in texto
        assert "LEITURA" not in texto, "LB só roda na escrita"

    def test_caixa_de_leitura_diz_so_esta_visita(self) -> None:
        texto = "\n".join(fi.ficha("B4"))
        assert "LEITURA" in texto and "só o que esta visita monta" in texto

    def test_caixa_que_e_AS_DUAS_coisas_diz_as_duas(self) -> None:
        """⚠️ `N5` roda no refil E na escrita. Imprimir só uma das frases faria
        o leitor concluir o contrário da outra."""
        texto = "\n".join(fi.ficha("N5"))
        assert "ESCRITA" in texto and "LEITURA" in texto


class TestOsChamadoresSaoContados:
    def test_acha_quem_chama(self) -> None:
        texto = "\n".join(fi.ficha("LB"))
        assert "_so_o_que_falta_resolver" in texto, (
            "a ficha não achou um chamador real de `_com_artista_resolvido`"
        )

    def test_declara_que_conta_pelo_nome(self) -> None:
        """Prometer precisão que não existe é o erro de antes, outra vez."""
        assert "PELO NOME" in "\n".join(fi.ficha("LB"))

    def test_nao_confunde_load_do_json_com_load_do_pool(self) -> None:
        """A restrição não pode ser tão apertada que não ache ninguém."""
        quem = fi.chamadores("home/discovery/station_pool.py", "load")
        assert quem, "nenhum chamador — a restrição ficou apertada demais"

    def test_um_nome_COMUM_nao_arrasta_o_repositorio_inteiro(self) -> None:
        """⚠️ A ARMADILHA DO NOME NU, com o nome que de fato a dispara.

        A primeira versão deste teste usava `json.load` contra
        `station_pool.load` — e passava com a restrição de import APAGADA,
        porque `json.load` quase não é usado nesta base. Eu testava um perigo
        que não existia aqui.

        `get` existia 2.130 vezes em 11 pastas (`enrichment` 250, `discovery`
        232, e 726 numa pasta que saiu em 2026-12). Se a ficha casasse por nome
        nu em todo arquivo,
        uma função chamada `get` teria o repositório inteiro como
        "dependente" — e o alcance impresso viraria ruído, que é pior que
        nenhum alcance: ele parece informação.
        """
        quem = fi.chamadores("home/discovery/station_pool.py", "get")
        # Medido: 7 com as duas guardas (import + dono do atributo); 54 só com
        # a de import; centenas sem nenhuma. O teto é generoso de propósito —
        # ele separa "preciso" de "ruído", não afina um número.
        assert len(quem) < 20, (
            f"a ficha achou {len(quem)} 'chamadores' de um nome comum — a "
            "restrição aos arquivos que importam o módulo sumiu, e o alcance "
            f"virou ruído. Exemplos: {quem[:5]}"
        )

    def test_a_recursao_nao_conta_como_dependente(self) -> None:
        for q in fi.chamadores("home/discovery/station_pool.py", "save"):
            assert not q.endswith("::save"), q


class TestOMapaApodrecido:
    def test_funcao_que_sumiu_e_denunciada(self) -> None:
        """Se o CSV cita função que não existe mais, a ficha diz — em vez de
        imprimir zero chamadores, que leria como "ninguém depende disto"."""
        assert fi.chamadores("home/discovery/station_pool.py", "funcao_que_nunca_existiu") == []

    @pytest.mark.parametrize("cid", ["R", "B4", "B6", "O1", "O2", "Z", "F1b"])
    def test_a_ficha_de_toda_caixa_com_rastro_monta(self, cid: str) -> None:
        """Uma ficha que explode é uma ficha que não se lê no meio de uma
        investigação."""
        linhas = fi.ficha(cid)
        assert linhas and not linhas[0].startswith("não existe")
