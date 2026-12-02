"""O relatório que o fundador lê — montado do mapa e do funil, nunca escrito à mão.

POR QUE ISTO EXISTE
===================
Cinco versões de relatório escritas à mão foram recusadas, e cada recusa
nomeou o mesmo defeito: eu compunha a prosa. Dizia "LB" em vez de "Last.fm ·
quem canta esta gravação?"; punha ⚠️ e 13/20, que é nota; inventava "RISCO
médio" onde o alcance é contável; chamava de problema uma etapa que funcionou.

Então a prosa sai daqui, de duas fontes que já existem e já têm teste:

    docs/mapa/caixas.csv   o NOME de cada caixa, quem age, quando roda, o sintoma
    o Funil da corrida     quem entrou, quem saiu, por quê, e com que estado

⚠️ NÃO HÁ VEREDITO AQUI, e a distinção é a regra do produto: "13 das 20, e
estes são os títulos das outras 7" é FATO; "⚠️ 13/20" é NOTA. O fundador lê os
títulos e julga; esta ferramenta localiza. Nenhum ✅❌⚠️, nenhum score,
nenhuma fração sem denominador E nomes.

⚠️ E NENHUM ID DE CAIXA chega ao texto do fundador. O id (`B4`, `LB`) é o
endereço que a IA usa para abrir a linha do CSV; o nome é o que se lê. O teste
`test_o_relatorio_fala_portugues.py` fica vermelho se um id vazar.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[1]
_CSV = _RAIZ / "docs" / "mapa" / "caixas.csv"

#: Largura fixa, e deliberadamente não `get_terminal_size()`: a saída vive
#: numa linha injetada (`!comando`) de um slash-command, que é um PIPE — o
#: terminal informa 80 colunas de fallback, que não é a janela de ninguém.
#: Quem lê é o fundador na transcrição e a IA; 96 cabe nas duas.
LARGURA = 96

#: Os três estados que a caixa B4 grava por faixa (`radio.py:_veredito_por_faixa`).
#: Qualquer outro valor em `Degrau.faixas` é de outra caixa (N5 grava
#: `nao_canta`, LB grava `renomeada: …`) e não entra nesta contagem.
_FAMOSA, _FUNDA, _SEM = "famosa", "funda", "sem veredito"

#: Uma faixa servida pode não ter ficha lida: as caixas que COMPLETAM a fila
#: (índice, cena vizinha, repetição) entram depois da leitura, e o parcial dos
#: 2,5s pode servir antes dela. Isto NÃO é `sem veredito`, que é um estado real
#: do banco — é a ausência da leitura, e dizer "sem veredito" aqui seria
#: atribuir ao banco uma resposta que ele nunca deu.
_NAO_LIDA = "ficha não lida (entrou pela caixa que completa)"

#: O estado do banco em português corrente. As constantes acima são as CHAVES
#: que a caixa B4 grava no funil e não podem mudar; estas são as palavras que
#: chegam a quem lê. "sem veredito" e "ficha não lida" eram jargão meu.
_EM_PORTUGUES = {
    _FAMOSA: "o app diz que são famosas",
    _FUNDA: "o app diz que NÃO são famosas",
    _SEM: "o app nunca decidiu sobre estas",
    _NAO_LIDA: "entraram no fim, sem passar pela pergunta da fama",
}


def le_caixas(caminho: Path | None = None) -> dict[str, dict[str, str]]:
    """`{id: linha}` do mapa. É a ÚNICA fonte do nome de uma caixa."""
    with (caminho or _CSV).open(encoding="utf-8", newline="") as f:
        return {
            linha["id"]: {k: (v or "") for k, v in linha.items()}
            for linha in csv.DictReader(f)
        }


def ids_das_caixas(caixas: dict[str, dict[str, str]] | None = None) -> list[str]:
    """Os ids do mapa, do mais longo ao mais curto — a ordem que uma busca por
    token precisa, senão `B1` casa dentro de `B1a`."""
    return sorted((caixas or le_caixas()), key=len, reverse=True)


def regex_dos_ids(caixas: dict[str, dict[str, str]] | None = None) -> re.Pattern[str]:
    """O padrão que acha um id de caixa solto num texto.

    ⚠️ OS IDS DE UMA LETRA (`A`, `R`, `Z`) SÓ CONTAM PRECEDIDOS DE "caixa ".
    Sem isso o padrão dispara em "R$ 100", no artigo "a" e em qualquer "Z"
    isolado — e um lint que grita sempre é um lint que se desliga. Esta mesma
    função é usada pelo teste do relatório e pelo `revisa.py`, de propósito:
    duas regras diferentes para "é um id?" divergiriam.
    """
    todos = ids_das_caixas(caixas)
    longos = [i for i in todos if len(i) > 1]
    curtos = [i for i in todos if len(i) == 1]
    partes = [rf"(?<![\w/#-])(?:{'|'.join(longos)})(?!\w)"]
    if curtos:
        partes.append(rf"(?<=caixa )(?:{'|'.join(curtos)})(?!\w)")
    return re.compile("|".join(partes))


# ---------------------------------------------------------------------------
# o caminho
# ---------------------------------------------------------------------------
def _vistas_em_ordem(funil: Any) -> list[str]:
    """Os ids que rodaram, na ordem da PRIMEIRA aparição.

    `funil.degraus` é ordem de execução (`passo` sempre acrescenta), mas a
    mesma caixa aparece várias vezes — B5 tem três sítios, O1 outros três, e
    cada rodada repete tudo. Para o caminho interessa a primeira vez.
    """
    vistas: list[str] = []
    for d in funil.degraus:
        if d.nome not in vistas:
            vistas.append(d.nome)
    return vistas


def _estados_de(funil: Any, caixa: str) -> dict[str, str]:
    """`{id da faixa: estado}` acumulado de uma caixa em todas as rodadas."""
    fora: dict[str, str] = {}
    for d in funil.degraus:
        if d.nome == caixa:
            fora.update(d.faixas)
    return fora


def _o_que_aconteceu(funil: Any, caixa: str) -> str:
    """A frase da coluna direita: o que esta caixa fez nesta corrida.

    ⚠️ A CAIXA DIZ QUANTAS ELA OLHOU, NÃO QUANTAS FORAM SERVIDAS, e a
    primeira versão imprimia "15 famosa" aqui ao lado de "famosa para 8 das
    21" na seção abaixo. Os dois números estavam certos — a caixa leu a ficha
    de 35 candidatas, 15 famosas; a fila ficou com 21, 8 famosas — e lado a
    lado liam como contradição, que é pior que um número errado. Agora a
    coluna diz "de N que olhou".
    """
    estados = _estados_de(funil, caixa)
    contagem = {
        rotulo: sum(1 for v in estados.values() if v == rotulo)
        for rotulo in (_FAMOSA, _SEM, _FUNDA)
    }
    if sum(contagem.values()):
        detalhe = " · ".join(f"{n} {r}" for r, n in contagem.items() if n)
        return f"das {len(estados)} que olhou: {detalhe}"

    entraram = sairam = perdeu = repos = 0
    for d in funil.degraus:
        if d.nome != caixa:
            continue
        entraram += d.entraram
        sairam += d.sairam
        perdeu += d.perdeu
        repos += d.repos
    if repos:
        return f"completou com {repos}"
    # ⚠️ O MOTIVO GRAVADO MANDA NA FRASE. A caixa da saída corta o excedente
    # para 20, e "15 saíram" para a última linha do caminho lê como se a fila
    # tivesse perdido 15 músicas — o oposto do que aconteceu. O verbo vem do
    # que a caixa DIZ ter feito, não da subtração.
    motivos = {m for d in funil.degraus if d.nome == caixa for m in d.motivos}
    if perdeu and motivos == {"corte"}:
        return f"entregou {sairam} (cortou o excedente)"
    if perdeu:
        return f"{perdeu} {'saiu' if perdeu == 1 else 'saíram'}"
    if entraram:
        return f"{entraram} passaram" if entraram == sairam else f"{entraram} → {sairam}"
    return "rodou"


def _nao_rodaram(funil: Any, caixas: dict[str, dict[str, str]]) -> list[tuple[str, list[str]]]:
    """As caixas que deixam rastro e NÃO apareceram, agrupadas por `quando`.

    ⚠️ ISTO É METADE DO DIAGNÓSTICO, e foi o que eu não soube explicar ao
    fundador: uma fila servida do banco não passa pelas caixas que julgam, e
    por isso o que está nela foi decidido no dia em que foi salvo. Uma caixa
    ausente não é uma caixa que falhou.
    """
    vistas = set(_vistas_em_ordem(funil))
    por_quando: dict[str, list[str]] = {}
    for cid, linha in caixas.items():
        if linha["rastro"] != "sim" or cid in vistas:
            continue
        por_quando.setdefault(linha["quando"], []).append(linha["nome"])
    return sorted(por_quando.items())


# ---------------------------------------------------------------------------
# as perguntas do fundador
# ---------------------------------------------------------------------------
def _corta(texto: str, largura: int) -> str:
    """Corta na PALAVRA, nunca no meio dela.

    "Banco · lê de cada música: ouvintes, posição no artista, jul" foi o que a
    primeira versão imprimiu ao fundador. Um nome cortado no meio é ilegível, e
    o fundador já recusou exatamente isso ("quebra linha sem precisar")."""
    texto = texto.strip()
    if len(texto) <= largura:
        return texto
    corte = texto[: largura - 1]
    if " " in corte:
        corte = corte[: corte.rindex(" ")]
    return corte + "…"


def _rotulo(e: Any) -> str:
    """`Artista · Música`, sem o artista repetido dentro do título.

    O título do YouTube quase sempre começa pelo artista ("Luiz Gonzaga -
    Numa Sala De Reboco"), então imprimir os dois crus dá "Luiz Gonzaga ·
    Luiz Gonzaga - Numa Sala…" — ruído que rouba a largura do que importa."""
    artista = (e.subtitle or "?").strip()
    titulo = (e.title or "").strip()
    nu = artista.rstrip(" -–·")
    if nu and titulo.lower().startswith(nu.lower()):
        titulo = titulo[len(nu):].lstrip(" -–·|")
    return f"{artista} · {_corta(titulo or (e.title or ''), 46)}"


def famosas(funil: Any, fila: list[Any]) -> tuple[dict[str, list[Any]], int]:
    """`({estado: faixas}, servidas)` — a leitura de fama das faixas SERVIDAS."""
    estados = _estados_de(funil, "B4")
    grupos: dict[str, list[Any]] = {}
    for e in fila:
        grupos.setdefault(estados.get(e.id, _NAO_LIDA), []).append(e)
    return grupos, len(fila)


#: O topo do catálogo do PRÓPRIO artista. Não é piso de fama nem número-alvo:
#: é a pergunta "esta gravação está entre as que a tabela do artista lista no
#: topo, ou está na cauda dele?". Vale igual para Luiz Gonzaga e para Hibari
#: Misora, porque a tabela é a do artista, não de um mercado.
_TOPO_DO_CATALOGO = 20

#: `track_quality.MISSING_FROM_TABLE` — o artista TEM tabela e esta gravação
#: não está nela. É o sinal mais forte, e é diferente de "sem tabela".
_FORA_DA_TABELA = -1


def o_banco_sustenta(
    fila: list[Any], fatos: dict[str, dict[str, Any]]
) -> tuple[list[Any], list[tuple[Any, int, Any]]]:
    """`(sustentadas, contradizidas)` — o ESTADO, não a resposta do modelo.

    ⚠️ O DEFEITO QUE ESTA FUNÇÃO CONSERTA. O relatório imprimia "o modelo
    reconhece 20 das 21", e o fundador recusou: *"voce colocou o que o modelo
    faz, nao o estado atual"*. Aquele número é o veredito LIDO DO BANCO,
    carimbado dias antes — e medido, das 43 linhas `famosa` do banco local, 13
    estão fora do topo do catálogo do próprio artista e 7 têm `rank = -1`.

    A causa está em `decisoes-medidas §4.14`: o juiz de fama recebe o nome
    LAVADO da composição, sem o canal e sem o título real. Para
    "FalaMansa • Xote da Alegria • VERSÃO FORROZINHO" ele recebeu
    "Luiz Poderoso Chefão — Xote da Alegria" e respondeu `famosa` — **certo
    para a pergunta que recebeu**. O resultado foi gravado na linha da
    GRAVAÇÃO, e lá está, com `rank 168` e nenhum ouvinte.

    ⚠️ NÃO É RÉGUA, e a distinção é o que fez as quatro recusas anteriores.
    Não há piso de ouvintes, não há número-alvo, não há lista. `rank` é a
    POSIÇÃO DENTRO DO CATÁLOGO DO PRÓPRIO ARTISTA — o mecanismo que
    `decisoes-medidas §1.3` registra e que existe exatamente porque *"o juiz
    aprova QUALQUER faixa de artista conhecido: seis pares hit/cauda do mesmo
    artista, aprovou os doze"*. O nº 0 de um artista pouco escutado e o nº 0 de
    um global marcam igual.

    ⚠️ ABSTENÇÃO: sem `rank` gravado a faixa NÃO entra em nenhum dos dois
    lados. "Não sei" não é "contradiz" — é a invariante que `C418` custou.
    """
    sustentadas: list[Any] = []
    contra: list[tuple[Any, int, Any]] = []
    for e in fila:
        d = fatos.get(_sk_de(e)) or {}
        if d.get("verdict") != _FAMOSA:
            continue
        rank = _como_inteiro(d.get("rankNoArtista"))
        if rank is None:
            continue  # abstenção: o banco não sabe a posição
        if rank == _FORA_DA_TABELA or rank > _TOPO_DO_CATALOGO:
            contra.append((e, rank, d.get("listeners")))
        else:
            sustentadas.append(e)
    contra.sort(key=lambda t: (-t[1] if t[1] > 0 else 10**6))
    return sustentadas, contra


def por_composicao(
    fila: list[Any], fatos: dict[str, dict[str, Any]]
) -> list[tuple[str, list[tuple[Any, int | None, Any]]]]:
    """As gravações agrupadas pela COMPOSIÇÃO que o catálogo nomeou.

    ⚠️ O SINAL QUE O BANCO JÁ TINHA E NINGUÉM USAVA. `nomeMusica` é o nome que
    o catálogo dá à música daquela gravação, gravado junto com o veredito.
    Medido nas três cenas: cobertura de 100%, custo zero, nenhuma pergunta
    nova. Ele junta o que a CHAVE separa — a chave inclui o artista, e é por
    isso que oito gravações de duas canções davam "nenhuma repetida".

    Dentro do grupo, o rank diz qual gravação o catálogo prefere:

        "Xote da Alegria"    rank   1 Falamansa · rank 168 VERSÃO FORROZINHO
        "O Xote das Meninas" rank   6 Luiz Gonzaga · rank 6 MTG

    ⚠️ E NÚMEROS IDÊNTICOS SÃO UM SINAL POR SI. `MTG O Xote das Meninas`
    herdou rank 6 e 71.116 ouvintes da original: são a mesma linha de catálogo
    sob chaves diferentes. Ninguém olhava isso.

    Isto NÃO substitui `mesma_cancao_pelo_modelo`: o modelo decide se duas
    gravações são a mesma composição (medido 7/7 contra 3/7 de uma regra de
    texto). Esta função mostra, para os grupos que ELE formou, o que o catálogo
    sabe de cada gravação.
    """
    grupos: dict[str, list[tuple[Any, int | None, Any]]] = {}
    for e in fila:
        d = fatos.get(_sk_de(e)) or {}
        nome = (d.get("nomeMusica") or "").strip()
        if not nome:
            continue
        grupos.setdefault(nome, []).append(
            (e, _como_inteiro(d.get("rankNoArtista")), d.get("listeners"))
        )
    fora = [(n, g) for n, g in grupos.items() if len(g) > 1]
    for _n, g in fora:
        # ⚠️ O EMPATE DECIDE, E ELE ME TRAIU NA PRIMEIRA CORRIDA. Ordenar só
        # pela posição marcou "MTG O Xote das Meninas" como a conhecida: ela
        # herdou posição 6 da original, então as duas empatam, e o empate caiu
        # para quem chegou primeiro. O desempate é o TÍTULO MAIS CURTO — o
        # nome da música sem embalagem, a mesma regra que nomeia os grupos.
        g.sort(
            key=lambda t: (
                t[1] if t[1] is not None and t[1] >= 0 else 10**6,
                len(getattr(t[0], "title", "") or ""),
            )
        )
    return sorted(fora, key=lambda par: -len(par[1]))


def _como_inteiro(v: Any) -> int | None:
    """O rank como `int`, ou `None` quando não dá para saber.

    ⚠️ O BANCO DEVOLVE `Decimal`, E ISSO QUEBROU A CORRIDA REAL. O armazenamento
    guarda número como `Decimal`, e `f"{Decimal('6'):3d}"` levanta
    `ValueError: invalid format string` — a primeira corrida com esta seção
    morreu num traceback. Converter aqui, uma vez, em vez de em cada `f-string`.
    """
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _sk_de(env: Any) -> str:
    """A chave do banco desta faixa — a MESMA de `fame.chave_de`.

    Inventar aqui uma segunda forma de chavear criaria a irmã que o processo
    existe para evitar.
    """
    from hearqa_ai.home.discovery import fame

    k = fame.chave_de(env)
    return k.sk if k else ""


def _nucleo_do_titulo(titulo: str, artista: str) -> str:
    """O título sem o artista e sem a embalagem — só para AGRUPAR candidatos.

    ⚠️ ISTO NÃO DECIDE NADA, e a distinção é o conserto deste arquivo. Uma
    regra de texto foi medida contra o juiz do produto em sete casos difíceis:

        regra de texto  3/7      o modelo  7/7

    A regra juntou "A Volta da Asa Branca" com "Asa Branca", juntou um medley
    com uma das músicas que ele cita, e perdeu o japonês com embalagem
    (川の流れのように〜Live〜). Quem decide é `shared/mesma_musica.py`, que
    acertou os sete — inclusive os três que a regra errou.

    Então o texto serve para uma coisa só: escolher QUAIS PARES vale a pena
    perguntar. Comparar todos os pares de um pool de 34 seriam 561 perguntas;
    agrupando por núcleo sobram ~20, e a decisão continua sendo do modelo.
    """
    from hearqa_ai.home.discovery import identity

    return " ".join(identity.clean_title(titulo or "", artist=artista or "").split())


async def mesma_cancao_pelo_modelo(
    fila: list[Any], fatos: dict[str, dict[str, Any]] | None = None
) -> list[tuple[str, list[Any]]]:
    """Grupos de faixas que são a MESMA COMPOSIÇÃO — decidido pelo modelo.

    ⚠️ O RELATÓRIO MENTIU AQUI, e esta função é o conserto. Numa estação de
    `forró` ele imprimiu "nenhuma música servida duas vezes" enquanto 16 das
    21 vagas eram duas canções — "Xote das Meninas" e "Xote da Alegria", cada
    uma em oito gravações. A chave do banco inclui o ARTISTA (ela serve para
    ler o veredito de fama daquela gravação), e gravações diferentes têm
    artistas diferentes, então a chave as separava e a conta dava zero.

    O modelo responde a pergunta certa: *é a mesma composição, ou outra?* Ele
    sabe que versão ao vivo, remaster, DVD e participação são a mesma; que um
    medley que cita a música é diferente; e que "A Volta da Asa Branca" não é
    "Asa Branca". Vale em qualquer língua, sem lista e sem número.

    ⚠️ O PORTÃO DE PALAVRA SAIU, E ELE CEGAVA O MODELO. A versão anterior só
    perguntava quando os dois títulos compartilhavam uma palavra
    (`set(a) & set(b)`). Medido contra seis pares reais:

        Asa Branca × Ĩ Asa Branca (Ao Vivo)              o modelo VIA
        Garota de Ipanema × The Girl from Ipanema         o modelo VIA
        川の流れのように × Kawa no Nagare no You ni        CEGO
        My Way × Comme d'habitude                          CEGO

    Ele economizava 79% das perguntas (158 em vez de 741 no pool de forró) e
    cegava exatamente os casos não anglófonos — transliteração e título
    traduzido. O fundador nomeou esse risco: *"cuidado pra nao transforma isso
    demais em programacao e ficar sem llm bom"*.

    ⚠️ MAS TIRAR O PORTÃO SEM PENEIRA ESGOTOU A COTA. Medido: 158 → 592
    perguntas, e o Vertex devolveu `429 Resource exhausted` no meio da
    primeira corrida real. Trocar cegueira por cota esgotada é pior, porque o
    429 derruba a corrida inteira.

    A peneira que FICOU não é de texto, é de CONHECIMENTO: o `nomeMusica` que
    o catálogo já gravou (ver `por_composicao`). Quem o catálogo já nomeia tem
    a identidade respondida e não gasta pergunta; **o modelo entra só onde o
    catálogo se cala**, e aí sem nenhum filtro de palavra na frente — é o que
    deixa a transliteração chegar a ele.

    Medido no pool de forró (39 faixas): o catálogo nomeia as 39, acha 3
    grupos, gasta ZERO perguntas.

    ⚠️ E AS RESPOSTAS SÃO CACHEADAS por par ordenado, que é o padrão que
    `tag_fits` já tem e cujo docstring registra o motivo: sem cache, cinco
    chamadas idênticas deram `True, False, True, False, False`.
    """
    from hearqa_ai.shared.mesma_musica import mesma_composicao

    cache: dict[tuple[str, str], bool | None] = {}

    async def _mesma(a: Any, b: Any) -> bool | None:
        x = f"{a.subtitle or ''} - {a.title or ''}"
        y = f"{b.subtitle or ''} - {b.title or ''}"
        chave = (x, y) if x <= y else (y, x)
        if chave not in cache:
            cache[chave] = await mesma_composicao(x, y)
        return cache[chave]

    # 1. O CATÁLOGO primeiro, de graça: mesmo `nomeMusica` é a mesma canção.
    por_nome: dict[str, list[Any]] = {}
    for e in fila:
        nome = ((fatos or {}).get(_sk_de(e)) or {}).get("nomeMusica") or ""
        if nome.strip():
            por_nome.setdefault(nome.strip().casefold(), []).append(e)

    grupos: list[tuple[str, list[Any]]] = []
    vistos: set[str] = set()
    for membros in por_nome.values():
        if len(membros) > 1:
            grupos.append(
                (_nucleo_do_titulo(membros[0].title, membros[0].subtitle), membros)
            )
            vistos.update(e.id for e in membros)

    # 2. O MODELO decide SÓ ONDE O CATÁLOGO SE CALA — e esta é a peneira que
    #    ficou, depois de uma medição que me custou a corrida.
    #
    #    Tirei o portão de palavra porque ele cegava a transliteração, e o
    #    custo explodiu: 158 → 592 perguntas, e o Vertex devolveu 429
    #    (`Resource exhausted`) no meio da primeira corrida. Trocar cegueira
    #    por cota esgotada é pior: o 429 derruba a corrida inteira.
    #
    #    A peneira certa não é de texto, é de CONHECIMENTO: uma faixa cujo
    #    `nomeMusica` o catálogo já gravou não precisa de pergunta — a
    #    identidade dela está respondida. O modelo entra onde o catálogo não
    #    sabe, e aí sim sem nenhum filtro de palavra na frente, para a
    #    transliteração e o título traduzido chegarem a ele.
    #
    #    Medido no pool de forró (39 faixas): o catálogo nomeia as 39, acha 3
    #    grupos e gasta ZERO perguntas. Numa cena que o catálogo não cobre, as
    #    faixas sem nome vão todas ao modelo.
    sem_catalogo = [
        e for e in fila
        if e.id not in vistos
        and not ((fatos or {}).get(_sk_de(e)) or {}).get("nomeMusica")
    ]
    for env in sem_catalogo:
        alvo = None
        for _nome, membros in grupos:
            if await _mesma(membros[0], env):
                alvo = membros
                break
        if alvo is not None:
            alvo.append(env)
        else:
            grupos.append((_nucleo_do_titulo(env.title, env.subtitle), [env]))
    # ⚠️ O NOME DO GRUPO É O TÍTULO MAIS CURTO, que é o nome da canção. O
    # primeiro a chegar costuma ser o mais embalado ("o xote das meninas dvd
    # marina elali duetos"), e um grupo rotulado pela embalagem não se lê.
    grupos = [
        (min((_nucleo_do_titulo(e.title, e.subtitle) for e in g), key=len), g)
        for _n, g in grupos
    ]
    return sorted(
        [(n, g) for n, g in grupos if len(g) > 1], key=lambda par: -len(par[1])
    )


async def o_modelo_nomeia(semente: str) -> list[tuple[str, str]] | None:
    """As músicas que o MODELO diria que respondem este pedido.

    ⚠️ A FONTE ANTERIOR ERA A TAG DO LAST.FM, E O FUNDADOR A RECUSOU. Eu havia
    comparado a fila com `tag_top_tracks` e impresso "faltam Asa Branca, Assum
    Preto". Duas coisas erradas nisso, e ele nomeou as duas:

        "como voce sabe o que falta? (...) saber o que falta não é restringir
         demais? a estrategia de fama pelo llm não é suficiente?"

    1. A TAG NÃO SABE DE FAMA. A tag `forro` lista Lady Gaga e Pabllo Vittar.
       O próprio fundador já havia descartado a fonte: "last.fm nao é confiável
       pra famoso, tem musica extremamente famosa com poucos ouvintes".
    2. UMA LISTA FIXA É RÉGUA. Um conjunto de músicas que a fila "tem que"
       conter não existe para qawwali, enka, nem para o próximo pedido do
       mundo — e régua é overfit, rejeitada quatro vezes nesta base.

    O DONO DA PERGUNTA JÁ ESTAVA NO CÓDIGO: `musicas_do_modelo.musicas_nomeadas`
    pede ao modelo até 12 músicas específicas que respondem ao pedido, com o
    prompt dizendo "fame belongs to the SONG, not to whoever performs it" — a
    regra do produto, escrita lá. Ela tinha UM chamador, usado para BUSCAR;
    ninguém a usava para DIAGNOSTICAR.

    Não é lista e não é piso: a resposta é do modelo, por pedido, em qualquer
    língua, e muda com o pedido. Serve para OBSERVAR — "o modelo nomeou X, a
    fila não tem X" — nunca como alvo. Nenhuma função que ordena ou escreve
    pode ler isto; é a mesma regra de `MediaEnvelope.achadoPor`: procedência,
    nunca decisão.

    Devolve `None` quando o modelo não responde, e o texto diz "não perguntado"
    em vez de "não falta nada" — a confusão entre as duas foi a mentira que
    motivou o conserto do dedupe (`decisoes-medidas §2.9`).

    Custo: uma pergunta ao modelo, ZERO cota do YouTube.
    """
    from hearqa_ai.home.discovery import musicas_do_modelo

    pedido = (semente or "").strip()
    if not pedido:
        return None
    try:
        alvos = await musicas_do_modelo.musicas_nomeadas(pedido)
    except Exception:
        return None
    if not alvos:
        return None
    return [
        (a.artist or "", a.title or "")
        for a in alvos
        if (a.artist or "").strip() and (a.title or "").strip()
    ]


def nao_estao_na_fila(
    nomeadas: list[tuple[str, str]], fila: list[Any]
) -> list[tuple[str, str]]:
    """As que o modelo nomeou e a fila não tem — pela chave DO PRODUTO.

    ⚠️ `identity.song_key` E NÃO UMA COMPARAÇÃO NOVA. Inventar aqui um segundo
    jeito de dizer "é a mesma música" criaria a irmã que o processo existe para
    evitar: duas respostas divergentes para a mesma pergunta.
    """
    from hearqa_ai.home.discovery import identity

    na_fila = set()
    for e in fila:
        try:
            na_fila.add(identity.song_key(identity.artist_of(e), e.title or ""))
        except Exception:
            continue
    na_fila.discard("")
    fora: list[tuple[str, str]] = []
    for artista, titulo in nomeadas:
        try:
            chave = identity.song_key(artista, titulo)
        except Exception:
            continue
        if chave and chave not in na_fila:
            fora.append((artista, titulo))
    return fora


def repetidas(fila: list[Any]) -> list[tuple[str, list[Any]]]:
    """Grupos de faixas servidas que são a MESMA música, por `fame.chave_de`.

    ⚠️ ESTA CHAVE DOBRA MENOS QUE O PRODUTO, e o relatório diz isso em voz
    alta. `fame.chave_de` é a identidade com que o banco lê vereditos — ela
    junta "(DVD)", "(Ao Vivo)", "- Remaster" e "- Topic", mas não junta
    "Xote Da Alegria | IZA + Falamansa", porque o colaborador sobrevive ao
    limpador de título. A caixa "Tira as repetidas" do produto tem mais
    material (as tabelas de fama) e dobra mais. Então este número SUB-conta:
    se ele achou repetição, há repetição. Nunca o contrário.
    """
    from hearqa_ai.home.discovery import fame

    por_chave: dict[str, list[Any]] = {}
    for e in fila:
        chave = fame.chave_de(e)
        if chave:
            por_chave.setdefault(chave.sk, []).append(e)
    grupos = [(sk, g) for sk, g in por_chave.items() if len(g) > 1]
    return sorted(grupos, key=lambda par: -len(par[1]))


# ---------------------------------------------------------------------------
def _titulo(texto: str) -> list[str]:
    return ["", texto, "─" * LARGURA]


def _nomes(faixas: list[Any], teto: int = 3) -> str:
    """Os títulos, que é o que o fundador lê. Nunca só a contagem.

    Um por linha: três títulos lado a lado passaram de 180 colunas no pool
    real de forró, e uma linha que não cabe na tela é uma linha que não se lê.
    """
    linhas = [f"       {_corta(_rotulo(e), 84)}" for e in faixas[:teto]]
    resto = len(faixas) - teto
    if resto > 0:
        linhas.append(f"       + {resto} (veja a lista completa abaixo)")
    return "\n".join(linhas).lstrip()


def relatorio(
    funil: Any,
    fila: list[Any],
    *,
    semente: str,
    cota_gastou: int,
    cota_restam: int,
    caixas: dict[str, dict[str, str]] | None = None,
    cancoes: list[tuple[str, list[Any]]] | None = None,
    nomeadas: list[tuple[str, str]] | None = None,
    alcance: dict[str, str] | None = None,
    modelo_caiu: list[str] | None = None,
    #: `{sk: ficha}` do banco — veredito, rank no catálogo do artista, ouvintes
    #: e quando foi julgado. É O ESTADO, e vem de UMA leitura, zero cota.
    fatos: dict[str, dict[str, Any]] | None = None,
    #: O placar da corrida ANTERIOR desta mesma semente, para o antes → depois.
    #: `None` na primeira corrida, e o cabeçalho diz que não há antes.
    antes: dict[str, Any] | None = None,
    #: Quantas o pedido pediu, e o mínimo abaixo do qual a fila degrada. O
    #: placar usa os dois para dizer POR QUE parou antes do alvo.
    alvo: int = 0,
    piso: int = 0,
) -> str:
    """O relatório inteiro, como texto. Puro: não roda nada, não lê o banco."""
    mapa = caixas or le_caixas()
    out: list[str] = []
    gasto = "não gastou busca" if not cota_gastou else (
        f"gastou {cota_gastou} busca" + ("s" if cota_gastou > 1 else "")
    )
    out.append(f"{semente} — {len(fila)} músicas · {gasto} (restam {cota_restam} hoje)")
    out.append("═" * LARGURA)

    # ⚠️ O AVISO QUE FALTAVA, E QUE CUSTOU UMA ANÁLISE INTEIRA. O token do
    # provedor expirou e as 19 perguntas ao modelo passaram a falhar ABERTAS:
    # devolvem "nada a relatar", que é indistinguível de "conferi e está
    # limpo". O relatório saiu com a mesma cara de sempre, eu li "nenhuma
    # marcada como cover" e declarei a estação boa — com um upload de canal
    # fazendo versão do Falamansa em sexta posição.
    #
    # A cota do YouTube já era declarada aqui, pela mesma razão (busca sem
    # orçamento devolve vazio em silêncio). O modelo é o SEGUNDO recurso que
    # falha vazio, e não era declarado. Agora é.
    if modelo_caiu:
        out.append("")
        out.append("MEDIDA INCOMPLETA — o modelo não respondeu nesta corrida")
        out.append(f"    não responderam: {', '.join(sorted(set(modelo_caiu))[:6])}")
        out.append("    As perguntas que dependem dele (famosa, cover, artista,")
        out.append("    mesma canção) NÃO foram feitas — e um juiz que não roda")
        out.append("    lê igual a um juiz que aprovou. Rode")
        out.append("    `gcloud auth application-default login` e meça de novo.")
        out.append("═" * LARGURA)

    out += _titulo("O CAMINHO DESTE PEDIDO")
    for n, cid in enumerate(_vistas_em_ordem(funil), 1):
        linha = mapa.get(cid)
        if not linha:
            continue
        nome = _corta(linha["nome"], 58)
        out.append(f"{n:3}  {nome:<60}{linha['ator']:<10}{_o_que_aconteceu(funil, cid)}")

    # ⚠️ UM BLOCO, E A ESCRITA PRIMEIRO. A primeira versão imprimia quatro
    # blocos "Não rodaram" (um por valor de `quando`), e o que importa — as
    # caixas que decidem ao SALVAR — ficava no terceiro. A distinção entre
    # escrever e ler é a que o conserto usa; ela vem antes do resto.
    ausentes = _nao_rodaram(funil, mapa)
    da_escrita = [n for q, ns in ausentes if "escrita no banco" in q for n in ns]
    outras = [n for q, ns in ausentes if "escrita no banco" not in q for n in ns]
    if da_escrita:
        out.append("")
        out.append("     NÃO RODARAM — estas decidem quando o app SALVA música no banco:")
        for nome in da_escrita:
            out.append(f"       · {_corta(nome, 86)}")
        out.append("     → o que está nesta fila foi decidido no dia em que foi salvo, não agora.")
    if outras:
        out.append("")
        out.append("     Também não rodaram (a 1ª música não passa por elas):")
        for nome in outras:
            out.append(f"       · {_corta(nome, 86)}")

    # ═══ 1. SÓ MÚSICA FAMOSA? ═══════════════════════════════════════════
    # A primeira das quatro perguntas que o fundador nomeou:
    #   "o que me interessa é só musica famosa? sem duplicacao? e em que ponto
    #    do processo deu o erro e se alterar ele traz impacto bom ou ruim em
    #    outras buscas, e se a correcao nao é overfitting."
    # Elas viraram os quatro blocos deste relatório, nesta ordem, porque antes
    # as respostas estavam em TRÊS comandos e ele tinha de juntá-las de cabeça.
    grupos, servidas = famosas(funil, fila)
    out += _titulo("1. SÃO TODAS MÚSICAS FAMOSAS?")

    # ⚠️ O ESTADO, NÃO A RESPOSTA DO MODELO — ver `o_banco_sustenta`. Antes
    # esta linha dizia "o modelo reconhece N das M", que é o veredito lido do
    # banco, carimbado dias antes. O fundador: *"voce colocou o que o modelo
    # faz, nao o estado atual"*.
    sustentadas, contra = o_banco_sustenta(fila, fatos or {})
    if fatos:
        # ⚠️ EM PORTUGUÊS DE GENTE, e isto é a terceira reescrita. "o banco
        # sustenta", "fora da tabela", "rank 168" são palavras minhas: o
        # fundador leu e disse *"parece que foi feita pra maquinas lerem"*. O
        # que ele precisa saber é UMA coisa — esta é a gravação que as pessoas
        # conhecem, ou é outra gravação da mesma música?
        out.append(
            f"     {len(sustentadas)} das {servidas} são a gravação que as pessoas conhecem"
        )
        if contra:
            out.append("")
            out.append(
                f"     {len(contra)} o app marcou como famosa, mas é OUTRA gravação:"
            )
            for env, rank, _ouv in contra[:8]:
                if rank == _FORA_DA_TABELA:
                    porque = "não está entre as músicas deste artista"
                else:
                    porque = f"é a {rank}ª mais ouvida deste artista"
                out.append(f"       {_corta(_rotulo(env), 56)}")
                out.append(f"         {porque}")
            if len(contra) > 8:
                out.append(f"       + {len(contra) - 8} outras")
        idades = [
            int(d["julgadaEm"]) for d in fatos.values() if d.get("julgadaEm")
        ]
        if idades:
            import time as _t

            dias = (_t.time() - max(idades)) / 86400
            quando = "hoje" if dias < 1 else f"há {dias:.0f} dias"
            out.append("")
            out.append(
                f"     (o app decidiu isso {quando}; "
                f"nesta visita ele {'NÃO ' if modelo_caiu else ''}conseguiu perguntar de novo)"
            )
    else:
        tem_famosa = len(grupos.get(_FAMOSA, []))
        out.append(f"     o app marcou {tem_famosa} das {servidas} como famosas")
    # ⚠️ O ESTADO TRADUZIDO, e as constantes ficam como estão: elas são as
    # chaves que a caixa B4 grava no funil, e renomeá-las quebraria o fio.
    # "sem veredito" e "ficha não lida" são palavras minhas — o fundador leu e
    # disse *"parece que foi feita pra maquinas lerem"*.
    for estado in (_SEM, _FUNDA, _NAO_LIDA):
        faixas = grupos.get(estado) or []
        if faixas:
            out.append(f"     {_EM_PORTUGUES[estado]} ({len(faixas)})")
            out.append(f"       {_nomes(faixas)}")

    # ⚠️ O QUE O MODELO DIRIA, E NUNCA UMA LISTA. A versão anterior comparava
    # a fila com a tag do Last.fm e o fundador recusou: a tag não sabe de fama
    # (lista Lady Gaga em `forro`), e uma lista fixa é régua. Quem responde
    # agora é o dono da pergunta no código — ver `o_modelo_nomeia`.
    if nomeadas is None:
        out.append("")
        out.append("     não perguntado nesta corrida (o modelo não respondeu)")
    elif nomeadas:
        faltam = nao_estao_na_fila(nomeadas, fila)
        out.append("")
        if not faltam:
            out.append("     o modelo nomeou músicas para este pedido e a fila tem todas")
        else:
            out.append("     o modelo diria que estas respondem ao pedido, e não estão na fila:")
            for artista, titulo in faltam[:10]:
                out.append(f"       {_corta(f'{artista} - {titulo}', 80)}")
            if len(faltam) > 10:
                out.append(f"       + {len(faltam) - 10} outras")
        out.append("     (quem respondeu foi o modelo, por ESTE pedido — não há lista)")

    # ⚠️ COVER E KARAOKÊ ENTRAM NO MESMO BLOCO 1, e não como pergunta separada:
    # um karaokê não é música famosa, é outra gravação de uma. Era a 3ª seção
    # de seis, e o fundador leu seis títulos sem saber qual respondia o quê.
    nao_cantam = [
        e for e in fila if _estados_de(funil, "N5").get(e.id) == "nao_canta"
    ]
    rodou_n5 = any(d.nome == "N5" for d in funil.degraus)
    out.append("")
    if not rodou_n5:
        out.append("     cover e karaokê: a etapa que pergunta isso não rodou nesta visita")
    elif not nao_cantam:
        out.append("     cover e karaokê: nenhuma faixa servida foi marcada")
    else:
        out.append(
            f"     cover e karaokê: {len(nao_cantam)} marcadas "
            "(vão para o fim, não saem)"
        )
        out.append(f"       {_nomes(nao_cantam)}")

    # ⚠️ "É DO GÊNERO?" FICA DE FORA, e isto é uma decisão medida, não um
    # esquecimento. O único sinal (`scorecard.genre_share`) julga o ARTISTA,
    # não a faixa: uma estação de forró serviu "Pabllo Vittar - K.O." com
    # todos os degraus certos — ela está na tag `forro` e "K.O." é hit dela.
    # A via óbvia (`track.gettoptags`, "que gênero é ESTA música") foi medida
    # contra a API real e cobre 1 de 6 casos: só "Bohemian Rhapsody" responde;
    # "Asa Branca", "Enter Sandman", "O Sol Nascerá", "Allah Hoo" e "K.O."
    # devolvem lista vazia. Um número que só vale para rock anglófono é o
    # viés que este produto recusa — então o relatório não o imprime, e diz
    # que não imprime. Quem responde é quem lê os títulos.

    # ⚠️ DUAS PERGUNTAS DIFERENTES, e juntá-las foi o que fez o relatório
    # mentir. "A mesma GRAVAÇÃO duas vezes?" é a chave do banco (com artista).
    # "A mesma CANÇÃO em gravações diferentes?" ignora o artista — e é esta
    # que o ouvinte percebe: 16 de 21 vagas eram duas canções e o relatório
    # dizia "nenhuma repetida".
    # ⚠️ RECEBIDOS PRONTOS: quem decide é o modelo, e perguntar é `async`.
    # Esta função continua pura — monta texto, não chama rede. `None` significa
    # "não perguntei", que é diferente de "não há", e o texto diz qual é.
    out += _titulo("2. TEM MÚSICA REPETIDA?")
    if cancoes is None:
        out.append("     não perguntado nesta corrida (o modelo não respondeu)")
        canções = []
    elif not cancoes:
        canções = []
        out.append("     o modelo não achou duas gravações da mesma composição")
    else:
        canções = cancoes
    for nome, grupo in canções:
        artistas = " · ".join(sorted({(e.subtitle or "?").strip() for e in grupo})[:5])
        out.append(f'     "{_corta(nome, 36)}" ×{len(grupo)}')
        out.append(f"       {_corta(artistas, 86)}")
    if canções:
        # ⚠️ QUANTAS VAGAS, e não só quantos grupos. O fundador leu "×5" e "×4"
        # e o que importava era que 9 das 21 vagas eram DUAS canções.
        vagas = sum(len(g) for _n, g in canções)
        out.append("")
        out.append(
            f"     {vagas} das {len(fila)} vagas são {len(canções)} "
            f"{'canção' if len(canções) == 1 else 'canções'}"
        )
        out.append("     (quem decidiu que são a mesma composição foi o modelo — o mesmo juiz")
        out.append("      que sabe que um medley e uma citação são canções DIFERENTES)")

    # ⚠️ QUAL GRAVAÇÃO O CATÁLOGO PREFERE — o sinal que o banco já tinha e
    # ninguém usava. Dentro de uma mesma canção, o rank separa a gravação de
    # referência da intrusa: 1 contra 168. E números IDÊNTICOS denunciam a
    # mesma linha de catálogo sob chaves diferentes (MTG herdou rank 6 e
    # 71.116 ouvintes da original). Ver `por_composicao`.
    if fatos:
        pares = por_composicao(fila, fatos)
        if pares:
            out.append("")
            out.append("     de cada música repetida, qual é a gravação conhecida:")
            for nome, itens in pares[:4]:
                out.append(f'       "{_corta(nome, 40)}"')
                numeros = {(r, o) for _e, r, o in itens}
                for i, (env, rank, _ouv) in enumerate(itens[:4]):
                    if rank is None:
                        marca = "         "
                    elif i == 0 and rank >= 0:
                        marca = "  esta → "
                    else:
                        marca = "  outra  "
                    out.append(f"       {marca}{_corta(_rotulo(env), 60)}")
                if len(numeros) < len(itens):
                    out.append(
                        "         (duas delas são o MESMO registro de catálogo, "
                        "gravadas separado por engano)"
                    )

    # ⚠️ A MESMA GRAVAÇÃO FICA NO BLOCO 2, e não como seção própria: as duas
    # são a pergunta "sem duplicação?", e separá-las em dois títulos foi o que
    # fez o fundador ler seis seções sem saber qual respondia o quê.
    iguais = repetidas(fila)
    out.append("")
    if not iguais:
        out.append("     a mesma gravação: nenhuma servida duas vezes")
    for _sk, grupo in iguais:
        titulo = _corta(grupo[0].title or "", 40)
        artistas = " · ".join(sorted({(e.subtitle or "?").strip() for e in grupo}))
        out.append(f'     a mesma gravação: "{titulo}" ×{len(grupo)}   {artistas}')

    out.append("")
    out.append('     ("é do gênero?" não é perguntada: o único sinal julga o ARTISTA, não a')
    out.append("      faixa — leia os títulos, é a pergunta que só o ouvido responde)")

    # ═══ 3 e 4. ONDE DEU O ERRO, E MEXER ALI ESTRAGA? ════════════════════
    # As duas perguntas que o relatório NUNCA respondeu. Ele mostrava o
    # caminho inteiro e deixava a ligação "esta música errada ← esta caixa"
    # para quem lesse; e o alcance (muda todos × muda esta visita) vivia em
    # OUTRO comando, `ficha.py`. O fundador:
    #   "station_pool.py → _com_artista_resolvido (nao entendi nada, deveria
    #    ter mais contexto) (...) deveria ter problema e solucao separado?
    #    porque nao entendi o impacto também"
    # Cada achado dos blocos 1 e 2 vira uma linha aqui, com a caixa pelo NOME,
    # o sintoma COPIADO do CSV, e o alcance como a ferramenta o imprime.
    achados: list[tuple[str, str]] = []
    for nome, grupo in canções:
        achados.append((f'"{_corta(nome, 36)}" ×{len(grupo)}', "F1b"))
    if nao_cantam:
        achados.append((_corta(_rotulo(nao_cantam[0]), 54), "N5"))
    elif not rodou_n5 and (grupos.get(_FUNDA) or grupos.get(_SEM)):
        achados.append(("as que o modelo não reconhece", "N5"))

    # ⚠️ UMA ENTRADA POR CAIXA, não por achado — nos DOIS blocos. Medido na
    # primeira corrida real: três canções repetidas apontam para a MESMA caixa,
    # e o bloco 3 imprimiu o mesmo nome e o mesmo sintoma três vezes. Lido de
    # cima, parecia três problemas diferentes; é um, com três sintomas.
    por_caixa: dict[str, list[str]] = {}
    for rotulo, cid in achados:
        por_caixa.setdefault(cid, []).append(rotulo)

    # ⚠️ UM BLOCO SÓ, e antes eram dois. "Onde deu o erro" e "mexer ali
    # estraga?" são a MESMA caixa vista de dois lados, e separá-las fazia o
    # leitor casar os nomes de cabeça entre duas seções. Aqui cada caixa traz,
    # junto: por que apareceu, o sintoma do mapa, o alcance, a irmã e o que já
    # foi medido — que é onde "já tentado e revertido" está escrito.
    out += _titulo("3. ONDE O APP DECIDIU ISSO")
    if not achados:
        out.append("     nada a localizar: as duas perguntas acima não acharam problema")
    vistas = set(_vistas_em_ordem(funil))
    for cid, rotulos in por_caixa.items():
        linha = mapa.get(cid) or {}
        # ⚠️ EM PORTUGUÊS, e não "ESCRITA"/"LEITURA". A distinção é a que
        # evitou três reversões, mas as palavras eram minhas. O fundador
        # precisa saber o que acontece se mexer, não como eu chamo o lugar.
        if "escrita no banco" in (linha.get("quando") or ""):
            onde = "mexer aqui muda a lista de TODO MUNDO, não só esta busca"
        else:
            onde = "mexer aqui muda só esta busca; a lista guardada fica como está"
        out.append(f"     {_corta(linha.get('nome', cid), 78)}")
        out.append(f"       aconteceu com: {_corta(' · '.join(rotulos), 62)}")
        if linha.get("sintoma"):
            out.append(f"       é o problema conhecido: {_corta(linha['sintoma'], 60)}")
        if cid not in vistas:
            out.append("       ESTA ETAPA NÃO RODOU nesta visita — o que está na fila")
            out.append("       foi decidido no dia em que foi guardado")
        out.append(f"       {onde}")
        irma = (alcance or {}).get(cid)
        if irma:
            out.append(
                "       atenção: a mesma decisão é tomada em OUTRO lugar "
                "também, e consertar um só não resolve"
            )
        if linha.get("medidas"):
            out.append(f"       já foi medido antes: {_corta(linha['medidas'], 62)}")

    # ⚠️ A ESTRELA MARCA O QUE O BANCO SUSTENTA, não o que o modelo disse. Era
    # o veredito nu, e com ele a VERSÃO FORROZINHO levava estrela — o que fez
    # a lista parecer aprovada. Quando não há fichas, cai no veredito e o
    # cabeçalho diz qual dos dois está marcando.
    if fatos:
        marcadas = {e.id for e in sustentadas}
        legenda = "★ é a gravação conhecida"
    else:
        marcadas = {e.id for e in grupos.get(_FAMOSA, [])}
        legenda = "★ o app marcou como famosa"
    out += _titulo(f"AS {servidas} QUE TOCARAM" + " " * 30 + legenda)
    for n, e in enumerate(fila, 1):
        marca = "★" if e.id in marcadas else " "
        out.append(f"  {marca} {n:2} {_corta(_rotulo(e), 86)}")

    # ⚠️ `cancoes`, NÃO `canções`: a variável local vira `[]` quando o modelo
    # não respondeu, e o placar precisa distinguir "não perguntei" de "não há".
    out += _placar(
        fila, grupos, cancoes, sustentadas, fatos, modelo_caiu, antes,
        alvo=alvo, piso=piso,
    )
    return "\n".join(out)


def conta_o_placar(
    fila: list[Any],
    grupos: dict[str, list[Any]],
    canções: list[tuple[str, list[Any]]] | None,
    sustentadas: list[Any],
    fatos: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    """Os números do placar, para GRAVAR e comparar com a corrida anterior.

    ⚠️ SEPARADO DA IMPRESSÃO de propósito. O fundador pediu *"o antes e depois
    do placar no final da execucao"*, e para haver antes é preciso gravar o
    placar de uma corrida e lê-lo na seguinte. Texto não se compara; números
    se comparam.

    `repetidas: None` significa "não perguntei" — diferente de zero, e o
    comparador precisa dessa diferença para não anunciar uma melhora que é só
    o modelo tendo calado.
    """
    vagas = len(fila)
    if fatos:
        famosas_n = len(sustentadas)
        conferido = True
    else:
        famosas_n = len(grupos.get(_FAMOSA, []))
        conferido = False
    return {
        "vagas": vagas,
        "famosas": famosas_n,
        "conferido": conferido,
        "repetidas": (
            None if canções is None else sum(len(g) for _n, g in canções)
        ),
        "cancoes": None if canções is None else len(canções),
    }


def _placar(
    fila: list[Any],
    grupos: dict[str, list[Any]],
    canções: list[tuple[str, list[Any]]] | None,
    sustentadas: list[Any],
    fatos: dict[str, dict[str, Any]] | None,
    modelo_caiu: list[str] | None,
    antes: dict[str, Any] | None = None,
    #: Quantas o PEDIDO pediu (o `limit`), e o mínimo abaixo do qual a fila
    #: volta a degradar. Sem os dois o placar não explica por que parou.
    alvo: int = 0,
    piso: int = 0,
) -> list[str]:
    """O PLACAR: famosas e repetidas sobre as vagas. A última coisa que se lê.

    ⚠️ O PROCESSO TEM DE TERMINAR COM O ESTADO, e não com prosa. O fundador
    pediu com estas palavras: *"o processo tem que terminar com o status atual
    famosas e repetidas x/20"*. Antes o relatório acabava na lista das que
    tocaram, e para saber como a estação estava era preciso somar de cabeça o
    bloco 1 com o bloco 2.

    ⚠️ DUAS LINHAS, E SÃO AS DUAS PERGUNTAS DELE — "só musica famosa? sem
    duplicacao?". Nada de nota, nada de símbolo: a fração com o denominador, e
    o que falta para fechar.

    ⚠️ E DECLARA QUANDO NÃO SABE. Se o modelo não respondeu, o placar das
    repetidas não existe nesta corrida — imprimir "0 repetidas" ali seria dizer
    que conferiu, que é o erro que custou uma análise inteira (§4.14).
    """
    agora = conta_o_placar(fila, grupos, canções, sustentadas, fatos)
    vagas = agora["vagas"]
    linhas = ["", "═" * LARGURA]

    # ⚠️ ANTES E DEPOIS, e é por isso que o placar é gravado. Sem a corrida
    # anterior não há "antes", e o cabeçalho tem de dizer isso em vez de
    # fingir que o número de hoje é um resultado.
    tem_antes = bool(antes) and antes.get("vagas")
    linhas.append(
        "COMO ESTÁ A ESTAÇÃO — ANTES → DEPOIS" if tem_antes
        else "COMO ESTÁ A ESTAÇÃO   (primeira corrida: não há antes para comparar)"
    )

    def _lado(n: Any, v: int) -> str:
        """Um lado do placar. `None` é "não perguntado", NUNCA `None/20`.

        ⚠️ A primeira versão imprimia `None/3` — o teste pegou. "Não perguntei"
        não é um número, e escrevê-lo como número é o começo de tratá-lo como
        zero.
        """
        return "não perguntado" if n is None else f"{n}/{v}"

    def _seta(campo: str, agora_n: Any, vagas_agora: int) -> str:
        """`a/n → b/n`, ou só `b/n` quando não há corrida anterior."""
        if not tem_antes:
            return _lado(agora_n, vagas_agora)
        antes_n = (antes or {}).get(campo)
        va = (antes or {}).get("vagas", vagas_agora)
        # "não perguntei" não vira número nem seta: um lado ausente não
        # compara, e anunciar melhora onde o modelo calou é a mentira que
        # §4.14 registra.
        return f"{_lado(antes_n, va)} → {_lado(agora_n, vagas_agora)}"

    boas = agora["famosas"]
    resto = vagas - boas
    # ⚠️ "NÃO SÃO A GRAVAÇÃO CONHECIDA" É UMA AFIRMAÇÃO, e a corrida do fado
    # mostrou que ela era falsa: com ZERO famosas o texto dizia "20 não são a
    # gravação conhecida", quando a verdade é que o app nunca as julgou.
    # Afirmar que não são é dizer que conferiu.
    if not agora["conferido"]:
        cauda = "   (pelo que o app marcou; sem as fichas do banco para conferir)"
    elif boas == 0 and resto:
        cauda = f"   ({resto} o app nunca julgou)"
    elif resto:
        cauda = f"   ({resto} não são a gravação conhecida)"
    else:
        cauda = ""
    linhas.append(f"  famosas    {_seta('famosas', boas, vagas)}{cauda}")

    rep = agora["repetidas"]
    if rep is None:
        linhas.append(f"  repetidas  {_seta('repetidas', None, vagas)}")
    else:
        quantas = agora["cancoes"] or 0
        cauda_r = (
            f"   ({quantas} {'canção' if quantas == 1 else 'canções'} "
            f"ocupando {rep} vagas)" if rep else ""
        )
        linhas.append(f"  repetidas  {_seta('repetidas', rep, vagas)}{cauda_r}")

    # ⚠️ POR QUE A FILA PAROU, e isto é a regra nova visível. Uma fila de 11
    # com 20 vagas não é defeito desde 2026-11-22: *"podemos retornar menos de
    # 20 musicas (...) mas o que trazer precisa ser famoso e sem repeticao"*.
    # Sem esta linha, o leitor conta 11 de 20 e lê como falha.
    #
    # E os dois zeros têm de ler DIFERENTE: "medimos e não há" × "não medimos".
    # O pool de fado tem 20 faixas que ninguém nunca julgou.
    linhas.append("")
    if alvo and vagas < alvo:
        if not agora["conferido"]:
            linhas.append(
                f"  entregou {vagas} de {alvo}: sem as fichas do banco não dá "
                "para dizer por quê"
            )
        elif boas == 0:
            linhas.append(
                f"  entregou {vagas} de {alvo}: o app nunca julgou as faixas "
                "que o banco tem para esta cena"
            )
            linhas.append(
                '  (não é "não há música famosa aqui" — é que a pergunta não '
                "foi feita)"
            )
        elif boas >= piso:
            linhas.append(
                f"  entregou {vagas} de {alvo}: o banco não tem mais famosa e "
                "distinta, e preferiu fila curta a fila ruim"
            )
        else:
            linhas.append(
                f"  entregou {vagas} de {alvo}: abaixo do mínimo de {piso}, "
                "então completou com o que havia"
            )
    elif alvo and vagas > alvo:
        # ⚠️ 21 COM 20 VAGAS NÃO É "entregou as 20", e a corrida do forró
        # imprimiu isso. A faixa que tocava quando o pedido chegou entra na
        # fila sem ocupar vaga, então o rastro serve `alvo + 1`.
        linhas.append(
            f"  entregou {vagas}: as {alvo} do pedido mais a que já tocava"
        )
    elif alvo and vagas == alvo:
        linhas.append(f"  entregou as {alvo} que o pedido pediu")

    if tem_antes and (antes or {}).get("quando"):
        linhas.append(f"  (o antes é a corrida de {(antes or {})['quando']})")
    if modelo_caiu:
        linhas.append(
            "  ATENÇÃO: o modelo não respondeu nesta corrida — este placar "
            "está incompleto"
        )
    linhas.append("═" * LARGURA)
    return linhas
