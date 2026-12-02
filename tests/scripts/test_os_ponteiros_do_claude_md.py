"""O `CLAUDE.md` não aponta para teste que não existe.

POR QUE ISTO EXISTE
===================
O `CLAUDE.md` deste motor declara oito invariantes e, para cada uma, escreve
`Prende: test_X.py` — e diz por escrito o porquê:

    "Toda invariante aqui tem um teste que a prende. Uma que não tivesse seria
     prosa, e prosa não roda sozinha — foi assim que quatro regras escritas na
     skill foram violadas mesmo depois de lidas."

MEDIDO EM 2026-11-01: **17 ponteiros, 17 mortos, 0 vivos.**

Os dez testes das invariantes e os seis da tabela de caps foram apagados pelo
commit `03f4d632` ("refaz a suite"), que removeu **52.108 linhas de teste e
acrescentou 3.394** — 93% da rede. O documento continuou prometendo que as
regras estavam presas; nenhuma estava.

A consequência foi medida, não imaginada: mudar `MAX_POR_ARTISTA_GENERO` de 6
para 1 — o cap que decide quantas faixas por artista o pool guarda, usado em
`station_pool.py` — deixa **1.738 testes verdes**. É a classe de defeito
(ESCRITA) que o próprio `CLAUDE.md` diz ter causado três correções revertidas.

⚠️ ESTE TESTE NÃO EXIGE QUE A INVARIANTE ESTEJA COBERTA. Ele exige só que o
PONTEIRO seja verdadeiro — que `test_X.py` citado exista. É pouco de propósito:
um teste que tentasse julgar "esta invariante está bem coberta?" seria
subjetivo e seria desligado. "O arquivo existe" é objetivo, roda em
milissegundos, e pega exatamente o apodrecimento que aconteceu.

⚠️ E O ESCOPO É O `CLAUDE.md`, NÃO TODO DOC. `docs/decisoes-medidas.md` é um
LOG HISTÓRICO — 88 dos seus 92 ponteiros estão mortos, e isso é esperado: ele
registra o que foi medido em cada data, inclusive contra testes que depois
saíram. Um registro histórico não deve ser reescrito para passar num teste; o
`CLAUDE.md` é a regra VIGENTE, e essa tem de ser verdadeira hoje.
"""

from __future__ import annotations

import pathlib
import re

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
_CLAUDE_MD = _RAIZ / "CLAUDE.md"

#: `test_alguma_coisa.py` — só a forma com `.py` explícito, que é um ponteiro
#: de ARQUIVO. Sem o `.py` o nome pode ser uma FUNÇÃO de teste, e exigir um
#: arquivo para ela daria vermelho em citação correta.
_PONTEIRO = re.compile(r"\b(test_[a-z0-9_]+)\.py\b")

#: Nomes GENÉRICOS que aparecem em exemplos de comando, não como ponteiro.
#:
#: ⚠️ UMA LISTA CURTA E LITERAL, nunca um padrão. `test_x.py` vive na linha
#: `uv run pytest tests/home/test_x.py` — é o "seu arquivo aqui" de um exemplo
#: de uso. Exemptar por regex (algo como "nomes com menos de N letras")
#: deixaria passar ponteiro real curto; exemptar por lista obriga quem
#: acrescentar um nome a pensar se é mesmo exemplo.
_EXEMPLOS = frozenset({"test_x"})


def _testes_existentes() -> set[str]:
    return {p.stem for p in (_RAIZ / "tests").rglob("test_*.py")}


def _ponteiros_mortos(doc: pathlib.Path) -> list[str]:
    citados = set(_PONTEIRO.findall(doc.read_text(encoding="utf-8")))
    return sorted(citados - _testes_existentes() - _EXEMPLOS)


class TestOCLAUDEMDNaoPrometeTesteInexistente:
    def test_todo_teste_citado_existe(self) -> None:
        mortos = _ponteiros_mortos(_CLAUDE_MD)
        assert not mortos, (
            f"CLAUDE.md cita {len(mortos)} testes que não existem:\n  "
            + "\n  ".join(f"{n}.py" for n in mortos)
            + "\n\nCada um desses é um `Prende:` falso: a invariante virou prosa "
            "e ninguém percebe, porque o documento diz que está coberta. Ou o "
            "teste voltou com outro nome (corrija a citação), ou a invariante "
            "está DESPROTEGIDA (escreva o teste, ou diga no doc que não há)."
        )

    def test_o_documento_existe_e_cita_alguem(self) -> None:
        """⚠️ Uma varredura que não acha nada passa vazia e não prova nada —
        exatamente o modo como uma catraca vira decoração."""
        assert _CLAUDE_MD.is_file(), f"{_CLAUDE_MD} não existe"
        citados = set(_PONTEIRO.findall(_CLAUDE_MD.read_text(encoding="utf-8")))
        assert citados, (
            "CLAUDE.md não cita nenhum `test_X.py` — se as citações foram "
            "removidas, as invariantes ficaram sem ponteiro nenhum e esta "
            "catraca passou a não medir nada"
        )

    def test_a_catraca_PEGA_um_ponteiro_inventado(self, tmp_path) -> None:
        """A asserção pode ficar vermelha? Esta é a prova."""
        falso = tmp_path / "FALSO.md"
        falso.write_text(
            "Prende: `test_que_nunca_existiu_mesmo.py`.\n", encoding="utf-8"
        )
        assert _ponteiros_mortos(falso) == ["test_que_nunca_existiu_mesmo"]

    def test_um_ponteiro_VIVO_nao_e_acusado(self, tmp_path) -> None:
        """A outra metade: acusar tudo é tão inútil quanto não acusar nada."""
        vivo = sorted(_testes_existentes())[0]
        ok = tmp_path / "OK.md"
        ok.write_text(f"Prende: `{vivo}.py`.\n", encoding="utf-8")
        assert _ponteiros_mortos(ok) == []

    def test_nome_de_funcao_sem_py_nao_e_cobrado(self, tmp_path) -> None:
        """⚠️ `test_algo` sem `.py` costuma ser o nome de uma FUNÇÃO (ou de uma
        classe `::TestAlgo::test_algo`). Cobrar um arquivo para ela daria
        vermelho numa citação correta — e uma catraca que grita em caso legítimo
        é desligada na primeira semana."""
        doc = tmp_path / "F.md"
        doc.write_text(
            "Ver `test_uma_funcao_qualquer` dentro de TestAlgo.\n",
            encoding="utf-8",
        )
        assert _ponteiros_mortos(doc) == []
