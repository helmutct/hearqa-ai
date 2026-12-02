"""O contrato publicado não apodrece em silêncio.

⚠️ EXISTE PORQUE A SEPARAÇÃO EM REPOSITÓRIOS TIRA UMA GUARDA. Enquanto tudo
era um monorepo, os apps liam o schema do motor DIRETO do disco — e o teste
deles ficava vermelho quando o servidor mudava. Isso funcionava por acidente
de layout: bastava o irmão estar ali ao lado.

Em repositórios separados esse caminho some. A saída preguiçosa é apagar o
teste do consumidor, que troca uma guarda por nada: o servidor passa a poder
mudar o fio sem que nenhum cliente perceba, e o defeito aparece em produção,
na reprodução, não na compilação.

O contrato substitui o caminho de disco: o motor PUBLICA o que promete
(`contratos/motor.json`), e cada consumidor versiona a cópia que recebeu. Este
teste guarda a METADE de cá — que o publicado não divirja do código que serve
a requisição. A metade de lá é o `check-contrato` de cada consumidor.

Sem este teste o arquivo viraria enfeite: alguém muda `MediaEnvelope`, esquece
de regenerar, e o contrato passa a descrever um servidor que não existe mais —
que é pior que não ter contrato, porque agora há um documento afirmando o
errado.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

RAIZ = pathlib.Path(__file__).resolve().parents[2]
CONTRATO = RAIZ / "contratos" / "motor.json"
GERADOR = RAIZ / "scripts" / "gera_contrato.py"


def test_o_contrato_existe() -> None:
    assert CONTRATO.exists(), (
        "contratos/motor.json sumiu — é o que os outros repositórios leem. "
        "Rode `uv run python scripts/gera_contrato.py`."
    )


def test_o_contrato_bate_com_o_codigo() -> None:
    """O `--check` do gerador, rodado pela suíte.

    É o mesmo comando que o CI roda; tê-lo aqui faz a divergência aparecer no
    `pytest` de quem mexeu, não só depois do push.
    """
    r = subprocess.run(
        [sys.executable, str(GERADOR), "--check"],
        capture_output=True, text=True, cwd=RAIZ,
    )
    assert r.returncode == 0, (
        f"o contrato publicado divergiu do código:\n{r.stderr or r.stdout}"
    )


def test_o_contrato_nao_esta_vazio() -> None:
    """Um extrator quebrado devolve listas vazias e o `--check` fica VERDE —
    o arquivo bate consigo mesmo. Já aconteceu nesta sessão: o regex não casava
    `@router.post(` quebrado em duas linhas, e `rotas` saiu `[]`.

    Então o contrato tem de afirmar algo, não só concordar consigo.
    """
    d = json.loads(CONTRATO.read_text())

    obrig = d["mediaEnvelope"]["obrigatorios"]
    assert "id" in obrig and "src" in obrig, (
        f"MediaEnvelope sem os campos que todo cliente precisa: {obrig}"
    )
    assert len(obrig) >= 5, f"poucos campos obrigatórios — extrator quebrado? {obrig}"

    assert d["voz"]["rotas"], "nenhuma rota de voz extraída — extrator quebrado"
    assert "/understand" in d["voz"]["rotas"], d["voz"]["rotas"]
