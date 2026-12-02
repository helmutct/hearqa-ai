"""A camada que o Claude lê cabe num prompt — e não cita infra que não existe.

⚠️ ISTO É ORÇAMENTO DE DOCUMENTO, NÃO NOTA DO PRODUTO. O produto não tem régua
(números são diferentes para cada pesquisa). O documento tem: medido em
2026-11-20, o Claude era convidado a ler 14.560 linhas de documentação para um
código de 14.700 — e a sessão rediagnosticava do zero toda vez. O fundador:
*"o ideal seria se tudo pudesse caber em um prompt"*.

Os tetos abaixo são o tamanho em que `hearqa-ai/CLAUDE.md` + `caixas.csv` +
um rastro cabem numa leitura. Subir um teto é decisão declarada, aqui.
"""

from __future__ import annotations

import pathlib

_AI = pathlib.Path(__file__).resolve().parents[2]
_RAIZ = _AI.parent

#: O ciclo, o FAÇA/NÃO FAÇA e o "onde está" — tudo o que a sessão precisa.
_TETO_CLAUDE_AI = 120
#: O mapa do monorepo e os ponteiros; nada do que vive noutro lugar.
_TETO_CLAUDE_RAIZ = 80

#: A AWS foi cancelada em 2026-11-01. Qualquer um destes num documento que o
#: Claude lê manda uma sessão rodar um comando contra o nada.
_INFRA_MORTA = ("AWS_PROFILE", "Lambda", "DynamoDB", "CloudWatch", "deploy-to-lambda",
                "Cognito", "Secrets Manager", "CloudFront")


def _linhas(p: pathlib.Path) -> int:
    return len(p.read_text(encoding="utf-8").splitlines())


class TestOsDocumentosCabem:
    def test_o_claude_md_do_motor(self) -> None:
        n = _linhas(_AI / "CLAUDE.md")
        assert n <= _TETO_CLAUDE_AI, (
            f"hearqa-ai/CLAUDE.md tem {n} linhas (teto {_TETO_CLAUDE_AI}). Uma "
            "regra nova entra como UMA linha do FAÇA/NÃO FAÇA; uma medição vai "
            "para docs/decisoes-medidas.md; história vai para o git."
        )

    def test_o_claude_md_da_raiz(self) -> None:
        n = _linhas(_RAIZ / "CLAUDE.md")
        assert n <= _TETO_CLAUDE_RAIZ, (
            f"CLAUDE.md da raiz tem {n} linhas (teto {_TETO_CLAUDE_RAIZ}). Ele é "
            "o mapa do monorepo e os ponteiros — o conteúdo mora nos apps."
        )


class TestNadaCitaInfraMorta:
    def _alvos(self) -> list[pathlib.Path]:
        docs = [_AI / "CLAUDE.md", _RAIZ / "CLAUDE.md"]
        docs += sorted((_RAIZ / ".claude" / "skills").rglob("SKILL.md"))
        docs += sorted((_RAIZ / ".claude" / "commands").glob("*.md"))
        return [p for p in docs if p.is_file()]

    def test_sem_aws_nos_documentos_que_o_claude_le(self) -> None:
        achados: list[str] = []
        for p in self._alvos():
            texto = p.read_text(encoding="utf-8")
            for marca in _INFRA_MORTA:
                if marca in texto:
                    # Uma menção que DIZ que morreu é documentação; o que se
                    # proíbe é a instrução viva ("rode AWS_PROFILE=...").
                    linhas = [
                        ln for ln in texto.splitlines()
                        if marca in ln and not any(
                            m in ln.lower() for m in (
                                "cancelad", "morto", "morta", "morreu", "não existe", "nao existe", "saiu",
                                "cancelled", "went away", "gone", "dead", "no longer",
                            )
                        )
                    ]
                    achados += [f"{p.relative_to(_RAIZ)}: {ln.strip()[:90]}" for ln in linhas]
        assert not achados, (
            "documento que o Claude lê cita infra que não existe mais:\n  "
            + "\n  ".join(achados)
        )
