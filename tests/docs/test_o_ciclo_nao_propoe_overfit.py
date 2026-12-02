"""O ciclo não pode levar a uma solução que só serve a UMA pesquisa.

O fundador, duas vezes: *"esse app não pode ter overfitting pra forró ou
qualquer tipo de pesquisa específica"* e *"não existe régua, régua é overfit…
números são diferentes pra cada pesquisa"*.

A invariante já está presa no CÓDIGO (`test_as_invariantes_do_motor.py`: não
há lista de músicas famosas, nenhuma audiência real é excluída, a escala é
monotônica). O que ESTE arquivo prende é o CICLO — os documentos que dizem ao
Claude como trabalhar. Uma regra que vive só em prosa é uma regra que já foi
violada neste projeto depois de lida.

⚠️ A DISTINÇÃO QUE O TESTE FAZ, e sem ela ele seria ruído: um nome próprio
como **proveniência** é correto e desejável (*"corta os 3 Shanghai e mantém os
21 do Xangai real"* é a medição que justifica o mecanismo). Um nome próprio
dentro da REGRA — o que a caixa decide — é overfit. Por isso só a coluna
`decide` é vigiada, e as colunas `sintoma` e `medidas` não são.
"""

from __future__ import annotations

import csv
import pathlib
from typing import ClassVar

_AI = pathlib.Path(__file__).resolve().parents[2]
_CSV = _AI / "docs" / "mapa" / "caixas.csv"
_CLAUDE = _AI / "CLAUDE.md"

#: Cenas e artistas que aparecem nas medições deste repositório. Não é uma
#: lista de "o que é famoso" — é a lista do que já foi MEDIDO aqui, usada
#: para procurar vazamento de exemplo para dentro de regra.
_NOMES_DAS_MEDICOES = (
    "xangai", "shaggy", "falamansa", "queen", "luiz gonzaga", "nicki minaj",
    "metallica", "cartola", "amália", "amalia", "nusrat", "sublime",
    "samba", "reggae", "classic rock", "sertanejo", "enka", "qawwali", "fado",
)

#: Palavras que anunciam uma régua. Se aparecerem no que uma caixa DECIDE, a
#: decisão passou a depender de um número escolhido em vez de um mecanismo.
_CHEIRO_DE_REGUA = (
    "pelo menos ", "no mínimo ", "mais de ", "acima de ",
    "piso de", "limiar", "threshold", "baseline",
)


def _caixas() -> list[dict[str, str]]:
    with _CSV.open(encoding="utf-8", newline="") as f:
        return [{k: (v or "") for k, v in linha.items()} for linha in csv.DictReader(f)]


class TestNenhumaRegraDoMapaDependeDeUmNome:
    """A coluna `decide` é o que a caixa faz PARA QUALQUER PEDIDO."""

    #: `N2` cita "forró" e "rock internacional" para ILUSTRAR a distinção que
    #: ela decide (nome de cena × descrição de fora). O exemplo é o conteúdo
    #: da regra, não um caso especial — e sem ele a frase não se entende.
    _ILUSTRA_A_DISTINCAO: ClassVar[set[str]] = {"N2"}

    def test_decide_nao_cita_cena_nem_artista(self) -> None:
        vazamentos: list[str] = []
        for c in _caixas():
            if c["id"] in self._ILUSTRA_A_DISTINCAO:
                continue
            baixo = c["decide"].lower()
            achados = [n for n in _NOMES_DAS_MEDICOES if n in baixo]
            if achados:
                vazamentos.append(f"{c['id']}: cita {achados} em `decide`")
        assert not vazamentos, (
            "uma REGRA do mapa passou a depender de um nome próprio — o app "
            "atende qualquer pedido do mundo, e uma caixa que decide por nome "
            "é overfit:\n  " + "\n  ".join(vazamentos)
            + "\n\nExemplo e medição pertencem às colunas `sintoma` e `medidas`."
        )

    def test_decide_nao_tem_cheiro_de_regua(self) -> None:
        vazamentos = [
            f"{c['id']}: {p!r} em `decide`"
            for c in _caixas()
            for p in _CHEIRO_DE_REGUA
            if p in c["decide"].lower()
        ]
        assert not vazamentos, (
            "uma caixa passou a decidir por um número escolhido:\n  "
            + "\n  ".join(vazamentos)
            + "\n\nTodo piso corta a cauda, e a cauda é a variedade. A guarda "
            "que esta base aceita é RELATIVA (não deixar o pool com menos "
            "artistas do que tinha), nunca absoluta."
        )


class TestOCicloAvisaContraOverfit:
    """O documento que o Claude lê tem de dizer a regra, com o teste que a prende."""

    def test_o_faca_nao_faca_proibe_regua_por_nome(self) -> None:
        texto = _CLAUDE.read_text(encoding="utf-8").lower()
        for termo in ("overfit", "piso", "régua"):
            assert termo in texto, (
                f"`hearqa-ai/CLAUDE.md` não fala em {termo!r} — o ciclo pode "
                "propor uma solução que só serve a uma pesquisa"
            )

    def test_a_regra_aponta_para_o_teste_que_a_prende(self) -> None:
        """⚠️ PROSA NÃO BASTA, e este projeto tem a cicatriz: quatro regras
        escritas numa skill foram violadas depois de lidas. A linha que
        proíbe a régua tem de citar o teste que fica vermelho sozinho."""
        for linha in _CLAUDE.read_text(encoding="utf-8").splitlines():
            if "piso de ouvintes" in linha.lower():
                assert "test_as_invariantes_do_motor.py" in linha, (
                    "a linha que proíbe pisos não cita o teste que a prende — "
                    "uma regra sem teste é prosa, e prosa não roda sozinha"
                )
                return
        raise AssertionError("a regra contra piso sumiu do FAÇA / NÃO FAÇA")
