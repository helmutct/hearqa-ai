"""O README é a primeira coisa que alguém lê — e já foi a que mais mentiu.

POR QUE ESTE TESTE EXISTE
=========================
O `pyproject.toml` deste projeto dizia, em comentário:

    "Every dependency is pinned at the latest stable PyPI release (...)
     we do not lag the ecosystem."

Era verdade quando havia build com internet. Depois virou **instrução para
quebrar o projeto**: quem obedecesse pegaria a versão mais nova, que é
exatamente a que falta no espelho interno — e o `uv sync` inteiro falharia.

A lição não é "escreva melhor". É que **documentação que orienta precisa ser
verificável**, senão envelhece apontando para o lado errado. Este arquivo
prende as afirmações do README que o código pode confirmar.

⚠️ MORA EM `tests/`, NÃO EM `tests/docs/`, de propósito: `tests/docs/` tem as
ferramentas de agente como assunto e sai do pacote. Esta guarda tem de viajar
junto com o README que ela guarda.
"""

from __future__ import annotations

import pathlib
import re

import pytest

RAIZ = pathlib.Path(__file__).resolve().parent.parent
README = RAIZ / "README.md"


@pytest.fixture(scope="module")
def texto() -> str:
    return README.read_text()


def test_o_readme_existe(texto: str) -> None:
    # Sem ele, quem abre o projeto não tem onde ler as restrições — foi o
    # estado que deixou o `pyproject.toml` ser a única orientação visível.
    assert len(texto) > 500


def test_todo_caminho_citado_existe(texto: str) -> None:
    """Um ponteiro quebrado manda a pessoa procurar o que não está lá.

    Lê os caminhos entre crases que PARECEM caminho (têm barra ou extensão
    conhecida), em vez de toda crase: `uv sync` e `boto3` também estão entre
    crases e não são arquivos.
    """
    brutos = set(re.findall(r"`([^`\n]+)`", texto))

    # ⚠️ A PRIMEIRA PALAVRA, não a crase inteira. O README escreve
    # `scripts/perguntas.py <tema>` — com o argumento junto. Exigir que a
    # crase não tivesse espaço fazia o teste PULAR essas linhas, e foi assim
    # que um ponteiro quebrado passou na primeira prova por mutação.
    candidatos = {c.split()[0] for c in brutos if c.split()}

    caminhos = {
        c for c in candidatos
        # tem de PARECER caminho: barra, ou extensão de arquivo no fim
        if ("/" in c or re.search(r"\.(py|md|csv|json|toml)$", c))
        # e não pode ser outra coisa que também usa barra ou ponto:
        and "(" not in c                      # chamada: Part.from_bytes(...)
        and not c.startswith(("http", "~"))   # url, caminho de home
    }
    assert caminhos, "precondition: o README cita caminhos"

    # ⚠️ `shared/dynamodb` é MÓDULO, não arquivo: existe como `.py` ou como
    # pacote com `__init__.py`. Aceitar só o caminho literal reprovaria uma
    # citação correta — e um teste que reprova o certo é pior que nenhum.
    def existe(c: str) -> bool:
        base = RAIZ / c
        if base.exists():
            return True
        sob_src = RAIZ / "src" / "hearqa_ai" / c
        return any(
            p.exists()
            for p in (base.with_suffix(".py"), base / "__init__.py",
                      sob_src, sob_src.with_suffix(".py"), sob_src / "__init__.py")
        )

    faltando = [c for c in sorted(caminhos) if not existe(c)]
    assert not faltando, f"o README aponta para o que não existe: {faltando}"


def test_o_comando_de_teste_e_o_que_a_suite_usa(texto: str) -> None:
    # Um comando errado aqui é a primeira coisa que falha para quem chega, e
    # o `-m` da linha de comando SUBSTITUI o do addopts — por isso o
    # `not live` tem de estar escrito.
    assert "uv run pytest tests/ -q -m \"not live and not lento\"" in texto


def test_a_regra_de_dependencia_esta_escrita(texto: str) -> None:
    """A afirmação central: não pegar a versão mais nova.

    É a que substitui o comentário que dizia o contrário. Se sumir do README,
    o projeto volta a não ter onde avisar.
    """
    assert "mais nova" in texto
    assert "45 dias" in texto, "o limiar precisa ser um número, não 'antiga'"
    assert "conferir_deps.py" in texto, "a regra precisa vir com a ferramenta"


def test_o_pyproject_nao_manda_pegar_a_mais_nova() -> None:
    """A outra ponta: o comentário que mentia não pode voltar.

    Procura a afirmação, não a frase exata — reescrever com outras palavras e
    o mesmo sentido é o mesmo defeito.
    """
    py = (RAIZ / "pyproject.toml").read_text().lower()
    for proibido in ("latest stable", "do not lag", "no version drift"):
        assert proibido not in py, (
            f"o pyproject voltou a dizer {proibido!r} — isso instrui quem "
            "instala a pegar a versão que falta no espelho offline"
        )


def test_a_aws_e_declarada_morta(texto: str) -> None:
    # Quem não sabe disso tenta consertar persistência mexendo em credencial
    # de uma conta cancelada.
    assert "AWS não existe" in texto or "AWS não existe" in texto.replace("  ", " ")
    assert "SQLite" in texto


def test_o_nome_enganoso_vem_com_o_aviso(texto: str) -> None:
    # `shared/dynamodb` serve SQLite. O README tem de dizer, senão o nome
    # convida a apagar — e apagar quebra a persistência inteira.
    assert "shared/dynamodb" in texto
    assert "SQLite" in texto
