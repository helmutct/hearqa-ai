"""Gera `contratos/motor.json` — o que os OUTROS repositórios precisam saber.

POR QUE ISTO EXISTE
===================
Enquanto tudo vivia num monorepo, os apps liam o schema do motor direto do
disco (`readFileSync('../../hearqa-ai/.../schemas.py')`) e um teste falhava
quando o servidor mudava. Isso funcionava por ACIDENTE de layout: bastava o
irmão estar ali ao lado.

Separados em repositórios, esse caminho deixa de existir — e a tentação é
apagar o teste, que é trocar uma guarda por nada. O contrato resolve sem
mentir: o motor PUBLICA o que promete, cada consumidor versiona a cópia que
recebeu, e um script compara. Quando o motor muda, a cópia diverge e o build
do consumidor fica vermelho — o mesmo sinal de antes, agora explícito.

⚠️ O CONTRATO É DERIVADO, NUNCA ESCRITO À MÃO. Editar o JSON para "consertar"
um build é desligar a guarda: ele tem de sair daqui, do código que serve a
requisição de verdade.

    uv run python scripts/gera_contrato.py           # escreve contratos/motor.json
    uv run python scripts/gera_contrato.py --check   # sai 1 se o disco divergir

Só biblioteca padrão: isto roda no CI de outro repositório, que não instala o
pacote do motor.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

RAIZ = pathlib.Path(__file__).resolve().parents[1]
SAIDA = RAIZ / "contratos" / "motor.json"


def _corpo_da_classe(fonte: str, nome: str) -> str:
    """O corpo de uma classe, até a próxima de primeiro nível."""
    i = fonte.index(f"class {nome}(")
    resto = fonte[i:]
    fim = re.search(r"\nclass [A-Za-z]", resto)
    return resto[: fim.start()] if fim else resto


def campos_obrigatorios(fonte: str, classe: str) -> list[str]:
    """Os campos SEM default — os que o servidor sempre manda no fio.

    ⚠️ PULA DOCSTRING. O padrão `    nome: tipo` também casa com prosa: uma
    docstring de campo que escreva "o rastro perde ao gravar: o log guarda uma
    contagem" declarava um campo `gravar` inexistente, e o gate passou a exigir
    dos clientes algo que o servidor nunca mandou. Falhava em TODOS de uma vez,
    que é a assinatura de um verificador quebrado.
    """
    achados: list[str] = []
    em_doc = False
    linhas = _corpo_da_classe(fonte, classe).split("\n")
    for n, linha in enumerate(linhas):
        aspas = linha.count('"""')
        if em_doc:
            if aspas % 2 == 1:
                em_doc = False
            continue
        if aspas % 2 == 1:
            em_doc = True
            continue
        if aspas >= 2:
            continue

        # `    nome: tipo` — com ou sem ` = ...` depois.
        m = re.match(r"^ {4}([a-zA-Z][a-zA-Z0-9_]*)\s*:\s*(.+)$", linha)
        if not m:
            continue
        nome, cauda = m.group(1), m.group(2)

        if "=" not in cauda:
            achados.append(nome)          # anotação pura: obrigatório
            continue

        # ⚠️ `= Field(...)` NÃO QUER DIZER OPCIONAL. Um `Field()` sem
        # `default=`/`default_factory=` é obrigatório tanto quanto a anotação
        # pura — e `Field(...)` com reticências é explicitamente obrigatório.
        # Tratar todo `=` como default deixava o contrato mentir por omissão,
        # que é pior que errar por excesso: some um campo que o servidor manda.
        if "Field(" not in cauda:
            continue                       # default literal: opcional

        bloco = cauda
        if cauda.rstrip().endswith("Field("):          # Field multi-linha
            for seguinte in linhas[n + 1:]:
                bloco += "\n" + seguinte
                if re.match(r"^ {4}\)", seguinte):
                    break
        if "default=" in bloco or "default_factory=" in bloco:
            continue
        achados.append(nome)
    return sorted(set(achados))


def monta() -> dict:
    src = RAIZ / "src" / "hearqa_ai"
    home = (src / "home" / "schemas.py").read_text()
    voz_schemas = (src / "voice" / "schemas.py").read_text()
    voz_router = (src / "voice" / "router.py").read_text()

    return {
        "_": (
            "DERIVADO do código do motor por scripts/gera_contrato.py. "
            "Não edite à mão: o valor tem de sair do código que serve a "
            "requisição, senão a guarda vira enfeite."
        ),
        "mediaEnvelope": {
            "obrigatorios": campos_obrigatorios(home, "MediaEnvelope"),
            "ondeNoMotor": "src/hearqa_ai/home/schemas.py",
            "porQue": (
                "Tudo que toca atravessa o fio como MediaEnvelope. Um cliente "
                "sem um destes campos quebra na reprodução, não na compilação."
            ),
        },
        "voz": {
            # O decorador quebra linha (`@router.post(\n    "/understand",`),
            # então a rota não está na mesma linha do verbo.
            "rotas": sorted(set(re.findall(
                r'@router\.\w+\(\s*\n?\s*"([^"]+)"', voz_router
            ))),
            "ondeNoMotor": "src/hearqa_ai/voice/router.py",
            "schemasObrigatorios": {
                nome: campos_obrigatorios(voz_schemas, nome)
                for nome in sorted(set(re.findall(r"class (\w+)\(BaseModel\)", voz_schemas)))
            },
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="sai 1 se o arquivo no disco divergir do código")
    args = ap.parse_args()

    novo = json.dumps(monta(), indent=2, ensure_ascii=False) + "\n"

    if args.check:
        if not SAIDA.exists():
            print(f"{SAIDA.relative_to(RAIZ)} não existe — rode sem --check", file=sys.stderr)
            return 1
        if SAIDA.read_text() != novo:
            print(
                f"{SAIDA.relative_to(RAIZ)} está desatualizado: o motor mudou e o "
                "contrato publicado não. Rode `uv run python scripts/gera_contrato.py`.",
                file=sys.stderr,
            )
            return 1
        print(f"{SAIDA.relative_to(RAIZ)} bate com o código.")
        return 0

    SAIDA.parent.mkdir(parents=True, exist_ok=True)
    SAIDA.write_text(novo)
    print(f"escrito {SAIDA.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
