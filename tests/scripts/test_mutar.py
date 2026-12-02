"""O mutador dirigido não pode dar verde falso — é o defeito que ele caça.

⚠️ O TESTE QUE IMPORTA MAIS É O DA CHAMADA DENTRO DE UMA EXPRESSÃO. A primeira
versão deste script apagava a LINHA inteira, então
`if t == titulo and identity.mesmo_ato(a, b):` não compilava e era PULADA — e
o script imprimia "todos os mutantes morreram". Verde falso, exatamente a
família de erro que ele existe para pegar, cometida pela própria ferramenta.
"""

from __future__ import annotations

import importlib.util
import pathlib

_MOD = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "mutar.py"
_spec = importlib.util.spec_from_file_location("mutar", _MOD)
assert _spec and _spec.loader
mutar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mutar)


FONTE = '''
def decide(a, b, tabelas):
    """Um comentário que cita mesmo_ato de propósito."""
    if a == b and identity.mesmo_ato(a, b):
        return True
    n = len(tabelas)
    registro.info("algo", n=n)
    return False
'''


class TestOAlvoSaiDaARVORE:
    def test_acha_a_chamada_DENTRO_da_condicao(self) -> None:
        nomes = {n for _, _, n in mutar._chamadas(FONTE, "decide")}
        assert "mesmo_ato" in nomes, (
            "a chamada mais importante mora dentro de uma expressao; perde-la "
            "e o verde falso que este script existe para impedir"
        )

    def test_ignora_encanamento(self) -> None:
        nomes = {n for _, _, n in mutar._chamadas(FONTE, "decide")}
        assert "len" not in nomes, (
            "mutar `len()` enche o relatorio de ruido, e relatorio que "
            "ninguem le e igual a nao ter relatorio"
        )

    def test_o_comentario_NAO_vira_alvo(self) -> None:
        # O nome aparece na docstring; só a CHAMADA conta.
        alvos = [a for a in mutar._chamadas(FONTE, "decide") if a[2] == "mesmo_ato"]
        assert len(alvos) == 1

    def test_funcao_inexistente_nao_inventa_alvo(self) -> None:
        assert mutar._chamadas(FONTE, "nao_existe") == []


class TestOMutanteCOMPILA:
    def test_a_chamada_na_condicao_vira_codigo_valido(self) -> None:
        alvos = [a for a in mutar._chamadas(FONTE, "decide") if a[2] == "mesmo_ato"]
        (rotulo, texto), = mutar._mutantes(FONTE, alvos)
        assert "mesmo_ato" not in texto.split("Um comentário")[-1].split('"""')[-1], (
            "a chamada tem de ter sumido do CODIGO"
        )
        compile(texto, "<mutante>", "exec")  # não pode levantar

    def test_o_mutante_preserva_o_resto_da_funcao(self) -> None:
        alvos = [a for a in mutar._chamadas(FONTE, "decide") if a[2] == "mesmo_ato"]
        (_, texto), = mutar._mutantes(FONTE, alvos)
        assert "registro.info" in texto, "mutar uma chamada nao pode apagar outras"


class TestNuncaDeixaOArquivoMutado:
    def test_o_original_volta_mesmo_com_erro(self, tmp_path, monkeypatch) -> None:
        alvo = tmp_path / "m.py"
        original = "def f():\n    return decide(1, 2)\n"
        alvo.write_text(original)

        def _explode(_testes):
            raise KeyboardInterrupt

        monkeypatch.setattr(mutar, "_roda", _explode)
        monkeypatch.setattr(
            "sys.argv", ["mutar", str(alvo), "f", "tests/"],
        )
        try:
            mutar.main()
        except KeyboardInterrupt:
            pass
        assert alvo.read_text() == original, (
            "um script de verificacao que deixa o codigo quebrado vira a causa "
            "do proximo bug"
        )
