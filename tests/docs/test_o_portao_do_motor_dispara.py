"""O portão da edição dispara na caixa do motor — e cala no resto.

⚠️ EXISTE PORQUE O PROCESSO ERA VOLUNTÁRIO. As skills descreviam a ordem, mas
nada obrigava a segui-la: dava para abrir `radio.py` e editar direto, e o aviso
do commit chegava DEPOIS do trabalho errado. O fundador nomeou o padrão —
*"análises fracas e solução que quebram ao invés de ajudar"* — e três correções
de ordenação já foram revertidas por isso.

Este teste roda o hook de verdade, com a carga JSON que o Claude Code entrega,
e exige as duas metades: que ele AVISE onde deve, e que CALE onde não deve.
Um portão que avisa sempre é ruído, e ruído se ignora.
"""

from __future__ import annotations

import json
import pathlib
import subprocess

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[3]
_HOOK = _RAIZ / ".claude" / "hooks" / "antes-de-mexer-no-motor.sh"
_MOTOR = "/x/hearqa-ai/src/hearqa_ai/home"


@pytest.fixture(autouse=True)
def _sessao_limpa(tmp_path, monkeypatch):
    """⚠️ CADA TESTE NUMA SESSÃO NOVA, e esta fixture é o conserto de um
    defeito REAL deste arquivo: o hook marca "já avisei sobre este arquivo"
    num ficheiro do diretório temporário, e com nomes de sessão fixos a
    SEGUNDA execução da suíte achava as marcas da primeira — 10 testes
    passavam isolados e falhavam juntos.

    `TMPDIR` apontando para um `tmp_path` por teste faz cada um começar sem
    marca, que é a condição que eles afirmam medir.
    """
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    return tmp_path


def _roda(tool: str, caminho: str, sessao: str = "teste") -> str:
    """O hook, com a carga que o Claude Code entrega. Devolve o aviso ou ""."""
    carga = json.dumps({
        "tool_name": tool,
        "session_id": sessao,
        "hook_event_name": "PreToolUse",
        "tool_input": {"file_path": caminho},
    })
    r = subprocess.run(
        ["bash", str(_HOOK)], input=carga, capture_output=True, text=True, timeout=20,
    )
    assert r.returncode == 0, f"o hook saiu {r.returncode}: {r.stderr[:200]}"
    if not r.stdout.strip():
        return ""
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


class TestOPortaoExiste:
    def test_o_hook_esta_registrado_para_edicao(self) -> None:
        cfg = json.loads((_RAIZ / ".claude" / "settings.json").read_text(encoding="utf-8"))
        entradas = cfg["hooks"]["PreToolUse"]
        casa = [
            e for e in entradas
            if any("antes-de-mexer-no-motor" in h["command"] for h in e["hooks"])
        ]
        assert casa, "o portão da edição não está em settings.json — não roda"
        matcher = casa[0]["matcher"]
        for ferramenta in ("Edit", "Write"):
            assert ferramenta in matcher, (
                f"{ferramenta} fora do matcher: dá para editar o motor sem o aviso"
            )

    def test_o_script_e_executavel(self) -> None:
        import os

        assert _HOOK.is_file() and os.access(_HOOK, os.X_OK)


class TestAvisaOndeDeve:
    @pytest.mark.parametrize("arquivo", ["radio.py", "fila.py", "ordenacao.py",
                                         "discovery/station_pool.py"])
    def test_uma_caixa_do_motor_avisa(self, arquivo: str) -> None:
        aviso = _roda("Edit", f"{_MOTOR}/{arquivo}", sessao=f"s-{arquivo}")
        assert "CAIXA DO MOTOR" in aviso, f"{arquivo} não disparou o portão"

    def test_o_aviso_nomeia_os_portoes(self) -> None:
        """Um lembrete que não diz O QUE conferir é um lembrete inútil."""
        aviso = _roda("Edit", f"{_MOTOR}/radio.py", sessao="s-conteudo")
        for portao in ("ficha.py", "ESCRITA", "IRMÃ", "3 mercados", "revisa.py"):
            assert portao in aviso, f"o aviso não cita o portão {portao!r}"

    @pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
    def test_toda_ferramenta_de_edicao_dispara(self, tool: str) -> None:
        assert "CAIXA DO MOTOR" in _roda(tool, f"{_MOTOR}/radio.py", sessao=f"s-{tool}")


class TestCalaOndeNaoDeve:
    """⚠️ A METADE QUE IMPEDE O RUÍDO. Um portão que avisa em tudo é um portão
    que se aprende a ignorar — a mesma lição do CI que ficou vermelho por três
    semanas e ensinou a não olhar."""

    @pytest.mark.parametrize(
        "caminho",
        [
            "/x/hearqa-ai/src/hearqa_ai/chats/router.py",
            "/x/hearqa-ai/src/hearqa_ai/shared/agents.py",
            "/x/hearqa-ai/tests/home/test_qualquer.py",
            "/x/hearqa-ai/scripts/rastro.py",
            "/x/hearqa-website/src/app.tsx",
        ],
    )
    def test_fora_do_motor_fica_calado(self, caminho: str) -> None:
        assert _roda("Edit", caminho, sessao="s-fora") == "", (
            f"{caminho} não é caixa do motor e disparou o portão"
        )

    @pytest.mark.parametrize("tool", ["Read", "Bash", "Grep"])
    def test_quem_nao_edita_fica_calado(self, tool: str) -> None:
        assert _roda(tool, f"{_MOTOR}/radio.py", sessao="s-leitura") == ""

    def test_o_mesmo_arquivo_avisa_UMA_vez_por_sessao(self) -> None:
        """Um aviso em toda linha editada é ruído. A marca vive no diretório
        temporário da sessão e some com ela."""
        sessao = "s-repeticao"
        primeiro = _roda("Edit", f"{_MOTOR}/radio.py", sessao=sessao)
        segundo = _roda("Edit", f"{_MOTOR}/radio.py", sessao=sessao)
        assert "CAIXA DO MOTOR" in primeiro
        assert segundo == "", "o portão repetiu o aviso no mesmo arquivo"

    def test_outro_arquivo_na_mesma_sessao_AINDA_avisa(self) -> None:
        """A marca é por arquivo, não por sessão: mexer numa segunda caixa é
        uma segunda decisão, e merece o lembrete."""
        sessao = "s-dois-arquivos"
        _roda("Edit", f"{_MOTOR}/radio.py", sessao=sessao)
        assert "CAIXA DO MOTOR" in _roda("Edit", f"{_MOTOR}/fila.py", sessao=sessao)


class TestNuncaAtrapalha:
    def test_entrada_quebrada_nao_explode(self) -> None:
        """⚠️ UM HOOK QUE FALHA ATRAPALHA TODA EDIÇÃO. Carga inválida, campo
        faltando, JSON truncado — tudo tem de sair 0 e calado."""
        for carga in ("não é json", "{}", '{"tool_name":"Edit"}', ""):
            r = subprocess.run(
                ["bash", str(_HOOK)], input=carga, capture_output=True, text=True, timeout=20,
            )
            assert r.returncode == 0, f"saiu {r.returncode} para {carga!r}"

    def test_nunca_bloqueia(self) -> None:
        """Avisa, não proíbe: um portão que bloqueia vira contorno na terceira
        vez. A regra é a mesma do hook do commit."""
        carga = json.dumps({
            "tool_name": "Edit", "session_id": "s-bloqueio",
            "tool_input": {"file_path": f"{_MOTOR}/radio.py"},
        })
        r = subprocess.run(
            ["bash", str(_HOOK)], input=carga, capture_output=True, text=True, timeout=20,
        )
        saida = json.loads(r.stdout)["hookSpecificOutput"]
        assert "permissionDecision" not in saida, (
            "o portão passou a decidir permissão — ele avisa, não proíbe"
        )
