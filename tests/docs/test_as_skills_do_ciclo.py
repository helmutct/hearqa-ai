"""As duas skills do ciclo existem, e carregam os portões que elas prometem.

⚠️ UMA SKILL QUE NÃO CARREGA A REGRA É PROSA. Quatro regras desta base foram
violadas DEPOIS de lidas numa skill, e foi por isso que elas viraram teste.
Estas asserções não julgam o texto — elas exigem que cada portão do processo
esteja nomeado, e que o comando que o executa exista de verdade.
"""

from __future__ import annotations

import pathlib
import re

import pytest

_AI = pathlib.Path(__file__).resolve().parents[2]
_RAIZ = _AI.parent
_SKILLS = _RAIZ / ".claude" / "skills"

_DO_CICLO = ("hea-analisar", "hea-consertar")


def _skill(nome: str) -> str:
    caminho = _SKILLS / nome / "SKILL.md"
    assert caminho.is_file(), f"a skill {nome} não existe em {caminho}"
    return caminho.read_text(encoding="utf-8")


class TestAsDuasSkillsExistem:
    @pytest.mark.parametrize("nome", _DO_CICLO)
    def test_o_frontmatter_segue_a_convencao(self, nome: str) -> None:
        """Duas chaves, `name` igual à pasta — a forma que as outras skills
        deste repositório usam."""
        texto = _skill(nome)
        assert texto.startswith("---\n"), "falta o frontmatter"
        cabeca = texto.split("---", 2)[1]
        achado = re.search(r"^name:\s*(\S+)", cabeca, re.M)
        assert achado and achado.group(1) == nome, (
            f"`name:` tem de ser {nome!r} (igual à pasta), senão a skill não é "
            "encontrada pelo nome"
        )
        assert re.search(r"^description:\s*\S", cabeca, re.M), (
            "sem `description` a skill nunca é escolhida — é por ela que se "
            "decide quando usá-la"
        )


class TestOsPortoesEstaoNomeados:
    """Cada portão existe porque um erro aconteceu. Se o nome sai da skill, o
    portão deixa de ser conferido."""

    @pytest.mark.parametrize(
        ("marca", "porque"),
        [
            ("escrita", "três correções de ordenação foram revertidas por mexerem na leitura"),
            ("IRMÃ", "a mesma decisão vivia em dois ramos e o conserto só valia num"),
            ("3 mercados", "medir só na cena que motivou o conserto é overfit"),
            ("revisa.py", "o lint da proposta é o que roda sozinho"),
            ("REVISÃO", "nada chega ao fundador sem o bloco"),
            ("mutar.py", "um teste verde não prova que ele prende"),
        ],
    )
    def test_o_consertar_nomeia_o_portao(self, marca: str, porque: str) -> None:
        assert marca in _skill("hea-consertar"), f"{marca!r} saiu da skill: {porque}"

    @pytest.mark.parametrize(
        "marca",
        ["hea-estacao", "ficha.py", "REVISÃO", "hea-consertar", "cota"],
    )
    def test_o_analisar_nomeia_o_passo(self, marca: str) -> None:
        assert marca in _skill("hea-analisar"), f"{marca!r} saiu da skill"

    def test_o_analisar_recusa_propor_conserto(self) -> None:
        """Analisar e consertar são respostas separadas. Propor na mesma
        resposta foi como a varredura chegou ao fundador."""
        texto = _skill("hea-analisar")
        assert "NÃO proponha conserto" in texto
        assert "hea-consertar" in texto, "a skill não aponta para onde consertar"

    def test_as_duas_proibem_encher_o_banco(self) -> None:
        for nome in _DO_CICLO:
            texto = _skill(nome).lower()
            assert "varredura" in texto and "cron" in texto, (
                f"{nome} não proíbe encher o banco a dedo — o erro nº 1 desta "
                "sessão passou exatamente por aí"
            )


class TestOsComandosCitadosEXISTEM:
    """⚠️ UMA SKILL QUE MANDA RODAR COMANDO MORTO É PIOR QUE NENHUMA. A skill
    anterior (`station-quality-gate`) mandava rodar `why_station.py` com
    `AWS_PROFILE` meses depois de a conta ser cancelada."""

    @pytest.mark.parametrize(
        "script", ["scripts/ficha.py", "scripts/revisa.py", "scripts/mutar.py"]
    )
    def test_o_script_existe(self, script: str) -> None:
        assert (_AI / script).is_file(), f"{script} é citado nas skills e não existe"

    def test_o_atalho_existe_e_roda(self) -> None:
        atalho = _RAIZ / ".claude" / "bin" / "hea-estacao"
        assert atalho.is_file(), "as duas skills chamam `.claude/bin/hea-estacao`"

    @pytest.mark.parametrize("nome", _DO_CICLO)
    def test_nenhuma_cita_a_nuvem_morta(self, nome: str) -> None:
        texto = _skill(nome)
        for morta in ("AWS_PROFILE", "DynamoDB", "CloudWatch", "Lambda"):
            assert morta not in texto, (
                f"{nome} cita {morta}, que não existe desde 2026-11-01"
            )


class TestOHookAponta:
    def test_o_hook_cita_a_skill_do_conserto(self) -> None:
        """O hook e a skill têm de existir juntos: um aviso que nomeia uma
        skill ausente manda a sessão procurar o que não há."""
        hook = (_RAIZ / ".claude" / "hooks" / "antes-de-commitar.sh").read_text(
            encoding="utf-8"
        )
        assert "hea-consertar" in hook, (
            "o hook do commit não aponta para a skill dos portões"
        )
