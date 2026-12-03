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
import ast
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


def sem_comentarios(fonte: str) -> str:
    """O código, sem as linhas de comentário.

    ⚠️ NECESSÁRIO: o comentário que explica um conserto CITA o código antigo.
    O router da voz escreve `Depends(get_user_sub)` ao contar como era antes, e
    um `re.search` no arquivo cru acusaria justamente o código certo — exigindo
    apagar a explicação para o gate ficar verde.
    """
    return "\n".join(
        linha for linha in fonte.split("\n") if not linha.strip().startswith("#")
    )


def constante_int(fonte: str, nome: str) -> int:
    """O valor de uma constante inteira de módulo, mesmo que seja uma CONTA.

    ⚠️ NÃO É UM REGEX DE LITERAL, e já foi: `MAX_VIDEO_BASE64_LEN` passou a ser
    derivado de `MAX_VIDEO_BYTES` (`(n + 2) // 3 * 4`) justamente porque digitar
    o número redondo pôs o teto do servidor abaixo do do cliente. Um regex de
    dígitos devolvia `None` e derrubava o gerador — e a saída preguiçosa seria
    republicar um literal no JSON, que é a guarda virando enfeite.

    Avalia pelo AST, sem `eval`: só int, nome de constante já lida e as quatro
    operações. Qualquer outra coisa levanta, porque um contrato publicado não
    pode depender de adivinhação.
    """
    arvore = ast.parse(fonte)
    conhecidos: dict[str, int] = {}

    def valor(no: ast.expr) -> int:
        if isinstance(no, ast.Constant) and isinstance(no.value, int):
            return no.value
        if isinstance(no, ast.Name):
            return conhecidos[no.id]
        if isinstance(no, ast.BinOp):
            e, d = valor(no.left), valor(no.right)
            if isinstance(no.op, ast.Add):
                return e + d
            if isinstance(no.op, ast.Sub):
                return e - d
            if isinstance(no.op, ast.Mult):
                return e * d
            if isinstance(no.op, ast.FloorDiv):
                return e // d
        raise ValueError(f"{nome}: expressão não suportada ({ast.dump(no)[:60]})")

    # Em ordem de arquivo, para que a constante derivada veja a que a precede.
    for no in arvore.body:
        if not isinstance(no, ast.Assign) or len(no.targets) != 1:
            continue
        alvo = no.targets[0]
        if not isinstance(alvo, ast.Name):
            continue
        try:
            conhecidos[alvo.id] = valor(no.value)
        except (ValueError, KeyError):
            continue  # não é constante inteira; não é problema nosso

    if nome not in conhecidos:
        raise ValueError(f"{nome} não encontrado como constante inteira")
    return conhecidos[nome]


def _corpo_do_frozenset(fonte: str, nome: str) -> str:
    """O trecho entre os parênteses de um `NOME = frozenset({...})`.

    Delimitado de propósito, em vez de varrer o arquivo inteiro: o módulo tem
    outros literais `"video/..."` — a descrição do campo `media_type` cita
    `video/mp4` em prosa. Um regex solto leria a prosa como item da lista, que
    é exatamente o defeito que o gate do envelope já teve uma vez.
    """
    i = fonte.index(f"{nome} = frozenset(")
    resto = fonte[i:]
    fim = resto.index("})")
    return resto[: fim + 2]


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


def verbos_do_intent(fonte: str) -> list[str]:
    """Os verbos que `VoiceIntent.verb` pode trazer.

    ⚠️ ELES VIVEM NA DESCRIÇÃO DO CAMPO, não num `Literal`. `verb` é `str` puro,
    e isso é deliberado do lado do servidor: a descrição é o que o Gemini lê e
    obedece. O preço é que NADA, em nenhuma das pontas, impõe o conjunto — um
    verbo que o cliente trata e o servidor nunca emite é código morto; um que o
    servidor emite e o cliente ignora é um comando que não faz nada, em
    silêncio. Só comparar as duas listas revela.

    Os comentários `#` dentro do `Field(` são descartados: um deles cita
    `'favorite'` ao explicar por que a descrição é curta, e entraria como verbo.
    """
    corpo = _corpo_da_classe(fonte, "VoiceIntent")
    bloco = re.search(r"verb:\s*str[\s\S]{0,900}?\n {4}\)", corpo)
    if not bloco:
        raise SystemExit("não achei o campo `verb` de VoiceIntent")
    sem_comentario = sem_comentarios(bloco.group(0))
    texto = "".join(re.findall(r'"([^"]*)"', sem_comentario))
    frase = re.search(r"transport action:\s*([a-z, ]+?)\.", texto)
    if not frase:
        raise SystemExit("a descrição do `verb` não enumera mais os verbos")
    return sorted({
        v.strip() for v in frase.group(1).replace(" or ", ", ").split(",") if v.strip()
    })


def monta() -> dict:
    src = RAIZ / "src" / "hearqa_ai"
    home = (src / "home" / "schemas.py").read_text()
    voz_schemas = (src / "voice" / "schemas.py").read_text()
    voz_router = (src / "voice" / "router.py").read_text()
    video_schemas = (src / "video" / "schemas.py").read_text()
    video_router = (src / "video" / "router.py").read_text()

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
        "busca": {
            # Quantas hipóteses do reconhecedor de fala o servidor aceita. O
            # cliente CORTA nesse número para a requisição sair honesta, em vez
            # de contar que o servidor descarte uma cauda que não devia ter
            # sido mandada. Se o cliente passar do teto, o excesso é jogado
            # fora em silêncio — nenhum erro em lugar nenhum.
            "maxAlternatives": int(
                re.search(
                    r"\n    alternatives: list\[str\] = Field\([^)]*max_length=(\d+)",
                    home,
                ).group(1)
            ),
            "ondeNoMotor": "src/hearqa_ai/home/schemas.py",
        },
        "voz": {
            # O decorador quebra linha (`@router.post(\n    "/understand",`),
            # então a rota não está na mesma linha do verbo.
            "rotas": sorted(set(re.findall(
                r'@router\.\w+\(\s*\n?\s*"([^"]+)"', voz_router
            ))),
            "verbos": verbos_do_intent(voz_schemas),
            # TODOS os campos de VoiceIntent (não só os obrigatórios): o
            # cliente lê `addressed`, `artist`, `other_request`… e um campo
            # renomeado no servidor vira `undefined` em silêncio no cliente.
            # É o bug que este contrato existe para pegar, e `obrigatorios`
            # não o pega — no VoiceIntent todo campo tem default.
            "camposDoIntent": sorted(set(re.findall(
                r"^ {4}([a-z][a-z0-9_]*)\s*:", _corpo_da_classe(voz_schemas, "VoiceIntent"), re.M
            ))),
            # O teto do áudio que o servidor aceita. O cliente corta a gravação
            # por DURAÇÃO e o servidor valida por TAMANHO EM BASE64 — duas
            # réguas diferentes para a mesma coisa. Se o teto do cliente
            # ultrapassar este, falham exatamente os comandos MAIS LONGOS, que
            # são os que mais importam acertar.
            "maxAudioBase64": constante_int(voz_schemas, "MAX_AUDIO_BASE64_LEN"),
            # ⚠️ A VOZ NÃO EXIGE CONTA, e isso é propriedade de PRODUTO: com
            # `Depends(get_user_sub)` a rota levanta 401 e a palavra "Adi" para
            # de funcionar inclusive dentro do APK. Publicado para que o cliente
            # possa guardar a promessa sem ler o router do irmão.
            #
            # Lido SEM COMENTÁRIOS: o comentário que explica o conserto CITA
            # `Depends(get_user_sub)` ao dizer como era antes, e um teste que
            # lesse o arquivo cru acusaria o código certo.
            "exigeConta": bool(re.search(
                r"Depends\(get_user_sub\s*\)",
                sem_comentarios(voz_router),
            )),
            "ondeNoMotor": "src/hearqa_ai/voice/router.py",
            "schemasObrigatorios": {
                nome: campos_obrigatorios(voz_schemas, nome)
                for nome in sorted(set(re.findall(r"class (\w+)\(BaseModel\)", voz_schemas)))
            },
        },
        "video": {
            "rotas": sorted(set(re.findall(
                r'@router\.\w+\(\s*\n?\s*"([^"]+)"', video_router
            ))),
            # O teto em CARACTERES DE BASE64, que não é o teto do arquivo: o
            # cliente mede o clipe em BYTES e em SEGUNDOS, o servidor mede a
            # string codificada, e base64 infla ~33%. Um cliente que comparasse
            # o seu limite de bytes com este número deixaria passar um clipe que
            # o servidor recusa — e a recusa chega DEPOIS do upload inteiro.
            "maxVideoBase64": constante_int(video_schemas, "MAX_VIDEO_BASE64_LEN"),
            # ⚠️ O ALLOWLIST É LITERAL, e o cliente NÃO pode mandar o que o
            # `MediaRecorder` lhe dá: ele produz `video/webm;codecs=vp9,opus`, e
            # com os codecs o rótulo não bate com nenhum destes. Quem normaliza
            # é o cliente (corta no `;`); publicar a lista é o que permite ao
            # teste dele provar que normalizou para um valor que existe aqui.
            "tiposAceitos": sorted(set(re.findall(
                r'"(video/[a-z0-9.+-]+)"',
                _corpo_do_frozenset(video_schemas, "ALLOWED_VIDEO_TYPES"),
            ))),
            # Mesma propriedade de produto que a voz, e pela mesma razão: o
            # portal chama por `userPost`, e um `Depends(get_user_sub)` aqui
            # transformaria "analisar um clipe" em 401 para quem não assinou.
            # Lido SEM COMENTÁRIOS — a docstring do router CITA
            # `get_user_sub_or_anon` ao explicar a escolha.
            "exigeConta": bool(re.search(
                r"Depends\(get_user_sub\s*\)",
                sem_comentarios(video_router),
            )),
            "ondeNoMotor": "src/hearqa_ai/video/router.py",
            "schemasObrigatorios": {
                nome: campos_obrigatorios(video_schemas, nome)
                for nome in sorted(set(re.findall(r"class (\w+)\(BaseModel\)", video_schemas)))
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
