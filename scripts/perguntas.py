"""O que este produto SABE PERGUNTAR — gerado do código, não escrito à mão.

POR QUE ISTO EXISTE
===================
O mapa (`docs/mapa/caixas.csv`) descreve o CAMINHO de uma faixa: em que caixa
ela entrou, em qual caiu. Foi feito para a pergunta *"onde esta música errada
passou?"* e responde bem.

Mas hoje eu precisei de outra pergunta — *"o que o produto já sabe responder
sobre fama?"* — e o mapa não responde. Medido:

    30 arquivos decidem algo sobre fama ·  o mapa cita 18
    20 arquivos PERGUNTAM AO MODELO     ·  o mapa cita  2

`shared/reconhecimento.py`, que é o juiz de fama do produto, está entre os
ausentes. Então, com o mapa na mão, eu fui buscar ouvintes no Last.fm e usei a
contagem como prova de que uma música não era famosa — o piso que o
`CLAUDE.md` proíbe e que já foi rejeitado quatro vezes. O juiz, consultado
depois, classificou certo os dois casos em que a contagem mente nos DOIS
sentidos; a medição está em `docs/decisoes-medidas.md §4.11`.

Verificado FORA do app: a música que a contagem dizia obscura é a 11ª
brasileira mais regravada de todos os tempos (ECAD). Uma busca responde o que
nenhuma contagem interna responde.

⚠️ A LIÇÃO É SOBRE A FERRAMENTA, NÃO SOBRE A DISCIPLINA. Eu não esqueci a
regra: ela estava escrita e eu a havia redigido. O que faltou foi o comando
que mostra, no momento da dúvida, que a pergunta já tem dono. Um mapa de
CAMINHO não responde uma pergunta de SIGNIFICADO.

    uv run python scripts/perguntas.py              # todas, por tema
    uv run python scripts/perguntas.py fama         # as que decidem fama

Zero cota, zero rede: lê o código.
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src" / "hearqa_ai"
sys.path.insert(0, str(_SRC.parent))

#: Como uma pergunta ao modelo é feita nesta base. Os dois agentes vêm de
#: `shared/agents.py`, que é o único lugar onde um provedor vira cliente.
_AGENTES = ("judge_agent", "tier1_agent")


def _prompt_importando(rel: str) -> str:
    """O prompt pelo valor REAL, importando o módulo.

    ⚠️ LER O PROMPT POR AST É FRÁGIL, e o teste provou: `recording_judge` faz
    `_PROMPT = _prompt_for("music")` — uma constante cujo valor é uma CHAMADA,
    que monta o texto a partir de `_DOMAINS`. A palavra "cover" só existe lá
    dentro, então buscar "cover" não achava o juiz de cover. Varrer os nós de
    string pega fragmentos e inventa colagens.

    Importar o módulo dá o texto que o modelo de fato recebe. É seguro aqui
    porque todo módulo destes só define constantes e funções no topo — a
    pergunta ao modelo acontece dentro de `_agent()`, que ninguém chama.
    """
    import importlib

    try:
        mod = importlib.import_module("hearqa_ai." + rel.removesuffix(".py").replace("/", "."))
    except Exception:
        return ""
    for nome in ("_PROMPT", "PROMPT"):
        valor = getattr(mod, nome, None)
        if isinstance(valor, str) and valor.strip():
            return " ".join(valor.split())
    # O prompt montado por função (`_prompt_for(domain)`): chama com o padrão.
    for nome in dir(mod):
        if "prompt" not in nome.lower():
            continue
        fn = getattr(mod, nome)
        if not callable(fn):
            continue
        for arg in (("music",), ()):
            try:
                valor = fn(*arg)
            except Exception:
                continue
            if isinstance(valor, str) and valor.strip():
                return " ".join(valor.split())
    return ""


def _prompt_de(arvore: ast.Module) -> str:
    """O texto que o módulo manda ao modelo — a pergunta, em inglês.

    Procura a constante `_PROMPT` (a convenção desta base) e devolve a
    primeira frase. Vazio quando o prompt é montado dentro da função, que
    acontece em `recording_judge` e `verify`.
    """
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Assign):
            continue
        alvo = getattr(no.targets[0], "id", "")
        if alvo not in ("_PROMPT", "PROMPT"):
            continue
        try:
            valor = ast.literal_eval(no.value)
        except Exception:
            # Concatenação implícita de strings: junta as partes literais.
            partes = [
                n.value for n in ast.walk(no.value)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ]
            valor = "".join(partes)
        texto = " ".join(str(valor).split())
        return texto

    # ⚠️ O PROMPT NEM SEMPRE É UMA CONSTANTE. `recording_judge` o monta em
    # `_prompt_for(domain)` (o texto muda entre música e karaokê) e `verify`
    # faz o mesmo. Sem isto a pergunta aparece sem texto e o FILTRO não a
    # alcança — foi o que o teste pegou: buscar "cover" não achava o juiz de
    # cover, que é metade da razão da ferramenta existir.
    for no in ast.walk(arvore):
        if not isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if "prompt" not in no.name.lower():
            continue
        partes = [
            n.value for n in ast.walk(no)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and len(n.value) > 25  # pula formatadores e rótulos curtos
        ]
        if partes:
            return " ".join(" ".join(partes).split())
    return ""


def _primeira_frase(texto: str, largura: int = 150) -> str:
    for fim in (". ", "? ", ".\n"):
        if fim in texto[:largura + 60]:
            return texto[: texto.index(fim) + 1]
    return texto[:largura] + ("…" if len(texto) > largura else "")


def _funcao_que_pergunta(arvore: ast.Module) -> list[str]:
    """As funções do módulo que constroem um agente."""
    fora: list[str] = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for c in ast.walk(no):
            chamado = (
                getattr(c.func, "id", "") or getattr(c.func, "attr", "")
                if isinstance(c, ast.Call) else ""
            )
            if chamado in _AGENTES and no.name not in fora:
                fora.append(no.name)
    return fora


#: O tema de cada pergunta — derivado do caminho, não de uma lista escrita à
#: mão: `home/` e `discovery/` são o motor de música; `shared/` é o que
#: qualquer superfície usa; o resto é outro produto.
def _tema(rel: str) -> str:
    if rel.startswith(("party/", "iptv/", "intent/", "enrichment/")):
        return "fora do motor de música"
    if rel.startswith("shared/"):
        return "compartilhado (todo o produto)"
    return "o caminho da estação"


def levanta() -> list[dict[str, str]]:
    """Toda pergunta ao modelo, lida do código."""
    fora: list[dict[str, str]] = []
    for caminho in sorted(_SRC.rglob("*.py")):
        try:
            texto = caminho.read_text(encoding="utf-8")
        except Exception:
            continue
        if not any(a in texto for a in _AGENTES):
            continue
        rel = caminho.relative_to(_SRC).as_posix()
        if rel == "shared/agents.py":  # o despachante, não uma pergunta
            continue
        try:
            arvore = ast.parse(texto)
        except SyntaxError:
            continue
        fora.append({
            "arquivo": rel,
            "tema": _tema(rel),
            "funcoes": ", ".join(_funcao_que_pergunta(arvore)) or "—",
            # O valor real primeiro; o AST só quando o import falha.
            # ⚠️ O FILTRO BUSCA NO PROMPT INTEIRO e a tela mostra a primeira
            # frase: "cover" está no MEIO do prompt do juiz de cover, então
            # filtrar pelo que se exibe não acharia o dono da pergunta.
            "pergunta": _primeira_frase(inteiro := (
                _prompt_importando(rel) or _prompt_de(arvore)
            )),
            "completo": inteiro,
        })
    return fora


#: ⚠️ O PROMPT É EM INGLÊS E QUEM PROCURA ESCREVE EM PORTUGUÊS. A primeira
#: versão desta ferramenta devolvia ZERO para `perguntas.py fama` — o juiz diz
#: "recognise", e eu procuraria "fama". Falhar no caso que motivou a
#: ferramenta é a forma mais cara de não servir para nada.
#:
#: Não é um dicionário de tradução: é a ponte entre a palavra da REGRA (o
#: `CLAUDE.md` e o fundador falam português) e a palavra do PROMPT.
_SINONIMOS = {
    "fama": ("recognise", "recognize", "famous", "widely", "deep album"),
    "famosa": ("recognise", "recognize", "famous", "widely"),
    "artista": ("recorded", "artist", "who performs", "channel"),
    "genero": ("genre", "scene", "tag"),
    "gênero": ("genre", "scene", "tag"),
    "cena": ("scene", "genre", "tag"),
    "musica": ("song", "music", "track", "upload"),
    "música": ("song", "music", "track", "upload"),
    "cover": ("cover", "karaoke", "tribute", "remix"),
    "karaoke": ("cover", "karaoke", "lyrics"),
    "repetida": ("same song", "duplicate", "mesma"),
    "letra": ("lyrics",),
}


def _casa(p: dict[str, str], filtro: str) -> bool:
    """O filtro casa este item — pelo texto ou por sinônimo da regra."""
    alvo = f"{p['arquivo']} {p.get('completo') or p['pergunta']} {p['funcoes']}".lower()
    f = filtro.lower().strip()
    if f in alvo:
        return True
    return any(s in alvo for s in _SINONIMOS.get(f, ()))


def relatorio(filtro: str = "") -> list[str]:
    perguntas = levanta()
    if filtro:
        perguntas = [p for p in perguntas if _casa(p, filtro)]
    out = [
        f"{len(perguntas)} pergunta(s) que este produto sabe fazer ao modelo"
        + (f" · filtro {filtro!r}" if filtro else ""),
        "═" * 96,
        "",
    ]
    for tema in ("o caminho da estação", "compartilhado (todo o produto)",
                 "fora do motor de música"):
        doTema = [p for p in perguntas if p["tema"] == tema]
        if not doTema:
            continue
        out.append(f"── {tema} " + "─" * (94 - len(tema)))
        for p in doTema:
            out.append(f"  {p['arquivo']}  →  {p['funcoes']}")
            out.append(f"     {p['pergunta'] or '(o prompt é montado dentro da função)'}")
            out.append("")
    out.append("Para usar uma delas numa investigação, chame a função — ela já existe.")
    out.append("⚠️ Nunca substitua uma destas por uma contagem (ouvintes, views):")
    out.append("   o Last.fm mede scrobbles e erra nos dois sentidos — a medição")
    out.append("   está em `docs/decisoes-medidas.md §4.11`. É o piso que o")
    out.append("   CLAUDE.md proíbe. Em dúvida, verifique FORA do app.")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="o que o produto sabe perguntar ao modelo")
    ap.add_argument("filtro", nargs="?", default="", help="ex.: fama, artista, genero")
    args = ap.parse_args(argv)
    for linha in relatorio(args.filtro):
        print(linha)
    return 0


if __name__ == "__main__":
    sys.exit(main())
