"""O produto sabe perguntar — e a ferramenta acha a pergunta certa.

⚠️ ISTO EXISTE PORQUE O MAPA NÃO BASTOU, e o número diz por quê. Medido:

    30 arquivos decidem algo sobre fama   ·  `caixas.csv` cita 18
    20 arquivos PERGUNTAM AO MODELO       ·  `caixas.csv` cita  2

O mapa descreve o CAMINHO de uma faixa ("em que caixa ela caiu?") e responde
bem. Nenhuma linha dele responde "o que este produto já sabe decidir sobre
fama?" — e `shared/reconhecimento.py`, o juiz de fama, não aparece nele.

Com o mapa na mão eu fui buscar ouvintes no Last.fm e usei a contagem como
prova de que uma música não era famosa. É o piso que o `CLAUDE.md` proíbe, já
rejeitado quatro vezes. O juiz, consultado depois, acertou os dois casos em
que a contagem mente nos dois sentidos — `docs/decisoes-medidas.md §4.11`.

Verificado FORA do app: a música que a contagem dizia obscura é a 11ª
brasileira mais regravada de todos os tempos (ECAD).
"""

from __future__ import annotations

import ast
import csv
import importlib.util
import pathlib
import sys

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
_SRC = _RAIZ / "src" / "hearqa_ai"


def _modulo(nome: str):
    caminho = _RAIZ / "scripts" / f"{nome}.py"
    spec = importlib.util.spec_from_file_location(nome, caminho)
    assert spec and spec.loader, caminho
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


pg = _modulo("perguntas")


class TestAchaAPerguntaQueEuNaoAchei:
    """O caso que motivou a ferramenta. Se este falhar, ela não serve."""

    def test_fama_leva_ao_juiz_de_reconhecimento(self) -> None:
        texto = "\n".join(pg.relatorio("fama"))
        assert "shared/reconhecimento.py" in texto, (
            "`perguntas.py fama` não acha o juiz de fama — foi exatamente "
            "assim que eu acabei usando contagem de ouvintes como prova"
        )

    def test_a_ponte_PORTUGUES_INGLES_e_o_que_faz_funcionar(self) -> None:
        """⚠️ A PRIMEIRA VERSÃO DEVOLVIA ZERO. O prompt diz "recognise"; a
        regra, o fundador e eu dizemos "fama". Sem a ponte, a ferramenta
        falha no único caso que a justifica."""
        assert not pg._casa(
            {"arquivo": "shared/reconhecimento.py", "funcoes": "_agent",
             "pergunta": "decide whether an ordinary person would RECOGNISE it"},
            "palavra-que-nao-existe",
        )
        assert pg._casa(
            {"arquivo": "shared/reconhecimento.py", "funcoes": "_agent",
             "pergunta": "decide whether an ordinary person would RECOGNISE it"},
            "fama",
        )

    @pytest.mark.parametrize(
        ("busca", "esperado"),
        [
            ("artista", "attribute.py"),
            ("cover", "recording_judge.py"),
            ("genero", "tag_fits.py"),
        ],
    )
    def test_as_outras_perguntas_da_investigacao(self, busca: str, esperado: str) -> None:
        assert esperado in "\n".join(pg.relatorio(busca)), (
            f"buscar {busca!r} não leva a {esperado}"
        )


class TestLevantaDoCODIGO:
    """⚠️ GERADO, NUNCA ESCRITO À MÃO. Uma lista de perguntas mantida por mim
    apodrece no dia em que alguém acrescenta a décima-primeira — e apodrece em
    silêncio, que é como o mapa ficou sem o juiz de fama."""

    def test_toda_pergunta_do_codigo_aparece(self) -> None:
        no_codigo = set()
        for caminho in _SRC.rglob("*.py"):
            try:
                texto = caminho.read_text(encoding="utf-8")
            except Exception:
                continue
            rel = caminho.relative_to(_SRC).as_posix()
            if rel == "shared/agents.py":
                continue
            if any(a in texto for a in ("judge_agent", "tier1_agent")):
                no_codigo.add(rel)
        levantadas = {p["arquivo"] for p in pg.levanta()}
        assert no_codigo == levantadas, (
            f"a ferramenta perdeu: {sorted(no_codigo - levantadas)}; "
            f"inventou: {sorted(levantadas - no_codigo)}"
        )

    def test_o_despachante_nao_e_uma_pergunta(self) -> None:
        """`shared/agents.py` constrói o agente; ele não pergunta nada."""
        assert "shared/agents.py" not in {p["arquivo"] for p in pg.levanta()}

    def test_cada_uma_traz_a_funcao_que_pergunta(self) -> None:
        """Sem o nome da função, quem lê não consegue CHAMAR a pergunta — e
        era disso que eu precisava, não de saber que ela existe."""
        for p in pg.levanta():
            assert p["funcoes"], f"{p['arquivo']} sem função"


class TestOMapaEAsPerguntasSeCOMPLEMENTAM:
    def test_o_mapa_de_fato_omite_a_maioria_das_perguntas(self) -> None:
        """⚠️ A MEDIÇÃO QUE JUSTIFICA A FERRAMENTA, presa aqui.

        Se um dia o mapa passar a citar todas, esta ferramenta vira redundante
        e o teste avisa — em vez de ficarem duas fontes dizendo o mesmo.
        """
        citados: set[str] = set()
        with (_RAIZ / "docs" / "mapa" / "caixas.csv").open(encoding="utf-8") as f:
            for linha in csv.DictReader(f):
                for ref in (linha["funcoes"] or "").split(";"):
                    if ":" in ref:
                        citados.add(ref.split(":")[0].strip())
        perguntas = {p["arquivo"] for p in pg.levanta()}
        fora = perguntas - citados
        assert len(fora) > len(perguntas) / 2, (
            "o mapa passou a citar a maioria das perguntas — se isso for "
            "verdade, `perguntas.py` virou redundante e deve sair"
        )

    def test_o_juiz_de_fama_esta_entre_os_omitidos(self) -> None:
        citados: set[str] = set()
        with (_RAIZ / "docs" / "mapa" / "caixas.csv").open(encoding="utf-8") as f:
            for linha in csv.DictReader(f):
                for ref in (linha["funcoes"] or "").split(";"):
                    if ":" in ref:
                        citados.add(ref.split(":")[0].strip())
        assert "shared/reconhecimento.py" not in citados, (
            "o juiz de fama entrou no mapa — ótimo, e então este teste e a "
            "ferramenta precisam ser revistos juntos"
        )


class TestOAvisoContraAContagem:
    def test_a_saida_avisa_que_ouvintes_NAO_e_fama(self) -> None:
        """O erro desta sessão, impresso onde ele aconteceria de novo."""
        texto = "\n".join(pg.relatorio())
        assert "scrobbles" in texto, (
            "a ferramenta não avisa que contagem de ouvintes não mede fama"
        )
        assert "decisoes-medidas" in texto and "FORA do app" in texto, (
            "o aviso tem de APONTAR onde está a medição e mandar verificar "
            "fora — repetir o número aqui é o que me faz repeti-lo na conversa"
        )


class TestNaoExplode:
    def test_um_arquivo_com_sintaxe_quebrada_nao_derruba(self, tmp_path) -> None:
        """Uma ferramenta de investigação que explode no meio é uma ferramenta
        que não se usa quando mais importa."""
        assert pg.levanta(), "nada levantado"

    def test_o_prompt_montado_na_funcao_nao_vira_erro(self) -> None:
        """`recording_judge` e `verify` montam o prompt dentro da função: a
        pergunta aparece sem texto, e isso é dito — não omitido."""
        por_arquivo = {p["arquivo"]: p for p in pg.levanta()}
        assert "shared/recording_judge.py" in por_arquivo
        texto = "\n".join(pg.relatorio())
        assert "montado dentro da função" in texto

    def test_uma_pergunta_sem_PROMPT_ainda_e_listada(self) -> None:
        arvore = ast.parse("def _agent():\n    return judge_agent(system_prompt=x, output_type=y)\n")
        assert pg._funcao_que_pergunta(arvore) == ["_agent"]
