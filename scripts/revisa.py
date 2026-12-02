"""A revisão do que EU escrevo antes de mostrar ao fundador.

⚠️ ISTO NÃO É RÉGUA DO PRODUTO. O produto não tem piso, nota nem número-alvo —
números são diferentes para cada pesquisa. Este arquivo mede UM TEXTO: a
proposta de conserto que eu escrevo. Um crivo sobre a minha prosa não impõe
nada ao algoritmo.

POR QUE EXISTE
==============
Numa sessão só, com a regra escrita no `CLAUDE.md` que eu mesmo acabara de
redigir, eu:

  * escrevi "NUNCA pré-aquecimento" e, uma hora depois, propus
    *"conserta-se rodando a varredura"* — repetindo a frase de um agente sem
    conferir contra a regra. O fundador: *"esse app nunca faz warm, a gestão
    do banco é orgânica das buscas… imagine colocar música de todos os estilos
    e buscas do mundo? levaria décadas? isso é overfit"*
  * disse "LB", "F1b", "O2" ao fundador, que não sabe o que são
  * pus "⚠️ 13/20" num relatório, que é nota

O trabalho estava bom e o relatório final estragou tudo. O fundador:
*"se o trabalho foi bom, mas não teve revisão, e o relatório no final foi
ruim, nada adiantou. isso realmente precisa ser um processo."*

Então a revisão deixou de ser uma intenção e virou um comando.

    uv run python scripts/revisa.py proposta.txt
    uv run python scripts/revisa.py -          # da entrada padrão

Sai 1 e aponta a linha. Vermelho = não mostra ao fundador.

A PROPOSTA tem seções fixas, e a ordem é o processo:

    CAIXA:     a linha do mapa, copiada — não resumida
    IRMÃ:      quem mais responde a mesma pergunta (ou "não há", por escrito)
    CONSERTO:  o que muda, em uma frase
    ANTES:     3 sementes de mercados diferentes, por título
    DEPOIS:    as mesmas 3, depois da mudança
    REVISÃO:   o que eu conferi
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from relatorio import regex_dos_ids

#: As seções, na ordem do processo. `IRMÃ` é obrigatória e não pode ficar
#: vazia: foi a pergunta que faltou nas três correções de ordenação revertidas
#: — a mesma decisão vivia em dois ramos, e consertar um não movia o outro.
SECOES = ("CAIXA:", "IRMÃ:", "CONSERTO:", "ANTES:", "DEPOIS:", "REVISÃO:")

#: Linhas isentas da busca por id: a linha copiada do CSV começa pelo id, e a
#: linha que nomeia a função é endereço de código, não texto para o fundador.
_ISENTAS = ("CAIXA:", "função:", "funcao:", "funcoes:")

#: Vocabulário de régua. Vem de `tests/docs/test_o_ciclo_nao_propoe_overfit.py`
#: (`_CHEIRO_DE_REGUA`) — um teste afirma que as duas listas não divergem.
REGUA = (
    "pelo menos ", "no mínimo ", "mais de ", "acima de ",
    "piso de", "limiar", "threshold", "baseline",
)

#: Encher o banco a dedo. `\b` em `cron` e `warm` porque "cronograma" e
#: "sincroniza" são palavras legítimas — um lint que grita sempre se desliga.
AQUECIMENTO = (
    r"varredura", r"\bcron\b", r"pré-aquec", r"preaquec", r"aquecer o banco",
    r"backfill", r"\bwarm\b", r"\bsweep\b", r"pre-?warm",
)

#: Veredito disfarçado de medida.
NOTA = ("✅", "❌", "⚠️", "🔴", "🟢", "nota ", "score", "nota:")

#: ⚠️ A RÉGUA EM PROSA, que o vocabulário acima NÃO pegava. Eu não escrevi
#: "piso de ouvintes": escrevi uma comparação de ouvintes seguida de "logo não
#: é famosa" — a mesma régua, em forma de argumento. O Last.fm mede scrobbles
#: e erra nos DOIS sentidos; a medição está em `decisoes-medidas §4.11` e se
#: lê de lá. Quem decide fama é `shared/reconhecimento.py` — `perguntas.py
#: fama`. Em dúvida sobre uma música, verifique FORA do app.
CONTAGEM_COMO_PROVA = (
    "ouvintes", "listeners", "scrobbles", "views", "visualizações",
    "playcount", "execuções",
)

#: Cenas e artistas que aparecem nas MEDIÇÕES deste repositório. Numa seção de
#: medição (`ANTES:`, `DEPOIS:`) eles são o dado. Dentro de `CONSERTO:` são
#: overfit: a regra passou a depender de um nome.
#: Espelha `_NOMES_DAS_MEDICOES` do teste do ciclo — um teste prende a igualdade.
NOMES = (
    "xangai", "shaggy", "falamansa", "queen", "luiz gonzaga", "nicki minaj",
    "metallica", "cartola", "amália", "amalia", "nusrat", "sublime",
    "samba", "reggae", "classic rock", "sertanejo", "enka", "qawwali", "fado",
)


def _secao_de(linhas: list[str]) -> list[str]:
    """A seção a que cada linha pertence (ou "" antes da primeira)."""
    atual = ""
    fora: list[str] = []
    for linha in linhas:
        for s in SECOES:
            if linha.strip().startswith(s):
                atual = s
                break
        fora.append(atual)
    return fora


def revisa(texto: str) -> list[str]:
    """As queixas, uma por linha ofensiva. Vazio = pode mostrar."""
    linhas = texto.splitlines()
    secoes = _secao_de(linhas)
    rid = regex_dos_ids()
    queixas: list[str] = []

    def q(n: int, porque: str) -> None:
        queixas.append(f"linha {n}: {porque}\n    {linhas[n - 1].strip()[:88]}")

    for n, (linha, secao) in enumerate(zip(linhas, secoes, strict=True), 1):
        baixo = linha.lower()
        nua = linha.strip()

        if not any(nua.startswith(i) for i in _ISENTAS):
            achados = rid.findall(linha)
            if achados:
                q(n, f"id de caixa {sorted(set(achados))} — o fundador não sabe o "
                     "que é; use a coluna `nome` do mapa")

        for marca in NOTA:
            if marca in linha:
                q(n, f"{marca!r} é veredito, e quem julga é o fundador — o "
                     "rastro localiza")
                break

        for frase in REGUA:
            if frase in baixo:
                q(n, f"{frase!r} é régua: um número escolhido numa cena quebra "
                     "as outras")
                break

        for padrao in AQUECIMENTO:
            if re.search(padrao, baixo):
                q(n, f"{padrao!r} — o banco cresce das buscas dos ouvintes. "
                     "Encher a dedo é escolher a dedo, e o mundo tem milhões "
                     "de pedidos")
                break

        if secao == "CONSERTO:":
            citados = [nome for nome in NOMES if nome in baixo]
            if citados:
                q(n, f"o conserto cita {citados} — uma regra que depende de um "
                     "nome só serve àquela pesquisa. Em ANTES:/DEPOIS: é medição")

    # ⚠️ CONTAGEM COMO ARGUMENTO — E A SEÇÃO INTEIRA, NUNCA A LINHA.
    #
    # A primeira versão desta regra olhava linha a linha e NÃO pegou a frase
    # que eu de fato escrevi: a comparação de ouvintes numa linha, e o
    # "logo não é famosa" na seguinte. Um argumento se
    # espalha por frases; um lint que lê uma linha por vez lê menos que quem
    # escreve. Por isso roda DEPOIS do laço, sobre a seção inteira.
    #
    # Em `ANTES:`/`DEPOIS:` um número de ouvintes é a MEDIÇÃO e é bem-vindo.
    # Dentro de `CONSERTO:` — ou numa conclusão solta — é a régua proibida
    # vestida de evidência: o Last.fm mede scrobbles, não fama.
    for alvo in ("CONSERTO:", ""):
        indices = [i for i, sec in enumerate(secoes) if sec == alvo]
        corpo = " ".join(linhas[i].lower() for i in indices)
        if not any(c in corpo for c in CONTAGEM_COMO_PROVA):
            continue
        if not any(p in corpo for p in ("fam", "canônic", "canonic", "conhecid")):
            continue
        onde = next(
            (i + 1 for i in indices
             if any(c in linhas[i].lower() for c in CONTAGEM_COMO_PROVA)),
            1,
        )
        q(onde, "contagem (ouvintes/views) usada para decidir FAMA. O Last.fm "
                "mede scrobbles, e a medição de que isso erra nos dois "
                "sentidos está em `decisoes-medidas §4.11`. Pergunte ao juiz "
                "do produto: `uv run python scripts/perguntas.py fama` — e, "
                "em dúvida sobre uma música, verifique FORA do app.")

    for s in SECOES:
        corpo = [
            linhas[i].strip()
            for i, sec in enumerate(secoes)
            if sec == s and not linhas[i].strip().startswith(s)
        ]
        cabeca = next((ln for ln in linhas if ln.strip().startswith(s)), "")
        resto = cabeca.strip()[len(s):].strip() if cabeca else ""
        if not cabeca:
            queixas.append(f"falta a seção {s}")
        elif not resto and not any(corpo):
            queixas.append(
                f"a seção {s} está vazia"
                + (" — sem ela, um conserto que vale num ramo só passa"
                   if s == "IRMÃ:" else "")
            )
    return queixas


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="revisa a proposta antes de mostrar ao fundador",
    )
    ap.add_argument("arquivo", help='o arquivo da proposta, ou "-" para a entrada padrão')
    args = ap.parse_args(argv)
    texto = sys.stdin.read() if args.arquivo == "-" else Path(args.arquivo).read_text(encoding="utf-8")

    queixas = revisa(texto)
    if not queixas:
        print("a proposta passou: pode mostrar ao fundador")
        return 0
    print(f"{len(queixas)} coisa(s) a consertar ANTES de mostrar:\n")
    for item in queixas:
        print(f"  · {item}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
