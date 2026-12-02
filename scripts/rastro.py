"""O rastro de uma estação: onde cada faixa entrou, e onde cada uma caiu.

Roda o pipeline COMO O PRODUTO RODA — não como um probe de uma chamada só:

    rodada 0   /play    a 1ª música, com 2,5s de prazo. NÃO busca no YouTube:
                        monta a fila só com o banco, para o som começar já.
    rodada 1   /radio   a fila de verdade — esta BUSCA, e SUBSTITUI a da
                        rodada 0. É o que o ouvinte realmente recebe.
    rodadas 2… refil    o laço do cliente, até 6, quando a fila esvazia.

⚠️ A RODADA 1 SEMPRE RODA. Ela é a única que busca, e um rastro que para antes
dela mede o BANCO e não o produto — foi o que este arquivo fazia, porque a
guarda "cheguei a 20 vagas" corria antes da rodada 1 em vez de depois. Quatro
diagnósticos saíram daí. Para medir sem gastar busca existe `--so-primeira`,
que é explícito.

Cada faixa servida sai com a sua trilha de CAIXAS (os ids de
`docs/mapa/caixas.csv`); cada caixa que cortou diz quantas e por quê. O humano
aponta a música errada, a trilha nomeia a caixa, o CSV diz o que ela decide e
em qual função vive. NÃO HÁ NOTA NEM VEREDITO: o rastro localiza, quem julga é
quem lê os títulos.

Custo: a 1ª visita gasta ≤1 busca; cada rodada de /radio ≤4. A cota é impressa
antes e depois de cada passo. `--so-primeira` encerra após a 1ª visita;
`--estado` não gasta nada.

    rastro.py "forró"                 # o rastro completo
    rastro.py "forró" --so-primeira   # só o que o ouvinte recebe aos 2,5s
    rastro.py --estado                # banco, pools e cota — zero cota
    rastro.py "forró" --json          # o funil inteiro, para a IA
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
# O irmão `relatorio.py` é importado por nome: `scripts/` não é pacote.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hearqa_ai.home.discovery.funil import Funil

RODADAS = 6
VAGAS = 20
USER = "rastro:local"
COUNTRY, LANG = "BR", "pt"
_VERBOSO = False


def _silencia() -> None:
    """O log INFO do pipeline tem dezenas de linhas por rodada e enterra o
    rastro. Quem lê isto é o fundador; o log é para `--verboso`.

    `configure_logging()` só roda na API (`main.py`); num script o structlog
    fica com os defaults — sem filtro, imprimindo direto. Os loggers já
    criados são proxies que releem a configuração a cada chamada (o default
    não cacheia), então configurar aqui alcança todos."""
    import logging

    import structlog

    # ⚠️ ESCUTA A QUEDA DO MODELO, e é instalado ANTES do filtro de nível,
    # para valer com `--verboso` e sem. Os call sites falham ABERTOS por
    # desenho: devolvem "nada a relatar" quando o provedor não responde,
    # porque um tempo esgotado que apagasse músicas seria pior. Isso é certo,
    # e é também por que uma queda se esconde — um resultado vazio é idêntico
    # a uma corrida saudável sem nada a sinalizar. `note_unavailable` emite UM
    # evento estável para todos os 41 pontos de chamada, e este processador é
    # o único lugar onde o rastro consegue vê-lo.
    anteriores = list(structlog.get_config()["processors"])
    if _VERBOSO:
        structlog.configure(processors=[_anota_queda, *anteriores])
        return

    logging.getLogger().setLevel(logging.WARNING)
    structlog.configure(
        processors=[_anota_queda, *anteriores],
        wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING),
    )


# ----------------------------------------------------------------------------
# a queda do modelo
# ----------------------------------------------------------------------------
#: Onde o modelo não respondeu nesta corrida. Lista, não bandeira: o fundador
#: lê QUAIS juízes se calaram, e um deles ser o de cover muda a conclusão.
_QUEDAS: list[str] = []


def _anota_queda(_logger: Any, _nome: str, evento: dict) -> dict:
    """Processador do structlog: anota `ai_provider_unavailable` e segue.

    ⚠️ NUNCA ALTERA O EVENTO e nunca levanta. Um processador que falha derruba
    o log de quem o chamou, e aqui quem chama é o motor servindo uma fila.
    """
    try:
        if evento.get("event") == "ai_provider_unavailable":
            _QUEDAS.append(str(evento.get("where") or "?"))
    except Exception:
        pass
    return evento


def _piso_servivel() -> int:
    """O mínimo abaixo do qual a fila volta a degradar.

    Lido de `policy`, nunca repetido aqui: duas cópias do mesmo número
    divergiriam, e o relatório passaria a explicar uma regra que o produto não
    segue mais.
    """
    try:
        from hearqa_ai.home.discovery import policy

        return int(policy.PISO_SERVIVEL)
    except Exception:  # noqa: BLE001 - sem o piso, o placar só não explica
        return 0


#: Os juízes cuja queda INVALIDA o placar — os que respondem as duas perguntas
#: do fundador ("é famosa?" e "tem repetida?").
#:
#: ⚠️ E A LISTA É FECHADA DE PROPÓSITO. Antes, QUALQUER queda invalidava o
#: placar, e medido: `classify` (que responde *"isto é música ou um vlog de
#: turnê?"*) deu timeout em 3 de 6 corridas e marcou como incompleto um placar
#: que ele não pode afetar. Um aviso que grita no caso errado ensina a ignorar
#: o aviso — e o aviso existe porque uma estação errada já foi chamada de boa.
_JUIZES_DO_PLACAR = frozenset({
    "reconhecimento",   # é famosa?
    "mesma_musica",     # é a mesma composição?
    "nome_real",        # qual é o nome da música (agrupa as repetidas)
    "recording_judge",  # é a gravação, ou cover/karaokê?
})


def _quedas_do_modelo() -> list[str]:
    """Os juízes DO PLACAR que não responderam. Vazio = o placar vale.

    Outras quedas (um classificador de vlog, um atribuidor de artista) mudam o
    CONTEÚDO da fila e aparecem no rastro, mas não tornam o placar inválido:
    quem conta famosas e repetidas são os quatro de `_JUIZES_DO_PLACAR`.
    """
    return [q for q in _QUEDAS if q in _JUIZES_DO_PLACAR]


def _quedas_quaisquer() -> list[str]:
    """TODAS as quedas, para o rastro mostrar — nenhuma se esconde."""
    return list(_QUEDAS)


#: Onde o placar de cada semente fica entre corridas. FORA do repo e já no
#: `.gitignore` — é medição local, não código, e não entra em commit.
_PLACARES = Path(__file__).resolve().parents[2] / ".claude" / "station-quality"


def _arquivo_do_placar(semente: str) -> Path:
    """Um arquivo por semente, com o nome achatado."""
    nu = "".join(c if c.isalnum() else "-" for c in (semente or "").lower())
    return _PLACARES / f"placar-{nu.strip('-') or 'sem-semente'}.json"


def le_o_placar_anterior(semente: str) -> dict[str, Any] | None:
    """O placar da ÚLTIMA corrida desta semente, ou `None` na primeira.

    ⚠️ O FUNDADOR PEDIU O ANTES E O DEPOIS: *"quero o antes e depois do placar
    no final da execucao"*. Para haver "antes" é preciso gravar o placar de uma
    corrida e lê-lo na seguinte — e números é o que se compara, não texto.

    Nunca levanta: sem arquivo, arquivo corrompido ou disco somente-leitura, a
    corrida segue e o relatório diz que não há antes para comparar. Um
    comparador que derruba a medição é pior que não comparar.
    """
    try:
        bruto = _arquivo_do_placar(semente).read_text(encoding="utf-8")
        d = json.loads(bruto)
        return d if isinstance(d, dict) and d.get("vagas") else None
    except Exception:
        return None


def grava_o_placar(semente: str, placar: dict[str, Any]) -> None:
    """Guarda o placar desta corrida para a próxima comparar. Nunca levanta."""
    try:
        _PLACARES.mkdir(parents=True, exist_ok=True)
        d = dict(placar)
        d["quando"] = time.strftime("%d/%m %H:%M")
        _arquivo_do_placar(semente).write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except Exception as exc:
        print(f"(não deu para guardar o placar: {type(exc).__name__})")


async def _fatos_do_banco(fila: list[Any]) -> dict[str, dict[str, Any]]:
    """`{sk: ficha}` das faixas servidas — O ESTADO, numa leitura só.

    ⚠️ ZERO COTA, ZERO PERGUNTA AO MODELO. É a MESMA leitura que
    `fame.sinais_da_fama` faz no caminho quente (`song_store.fatos_de`), com a
    MESMA chave (`fame.chave_de`). Traz veredito, posição no catálogo do
    próprio artista, ouvintes, e quando foi julgado.

    É o que faltava para o relatório parar de imprimir a RESPOSTA do modelo no
    lugar do estado: o veredito pode ter sido carimbado dias antes, sobre uma
    pergunta que o juiz recebeu lavada (`decisoes-medidas §4.14`), e o rank
    do próprio banco o contradiz.
    """
    from hearqa_ai.home.discovery import fame, song_store

    chaves = [k for k in (fame.chave_de(e) for e in fila) if k]
    if not chaves:
        return {}
    return await song_store.fatos_de(chaves)


def _a_irma_de_cada_caixa() -> dict[str, str]:
    """`{id da caixa: quem mais responde a mesma pergunta}` — a IRMÃ.

    ⚠️ ESTA É A PERGUNTA QUE FALTOU NAS TRÊS REVERSÕES de ordenação: a mesma
    decisão vivia em dois lugares, e consertar um não movia o outro. Ela só
    existia como PORTÃO de uma skill (um passo que eu deveria lembrar de
    executar) e como `scripts/ficha.py <ID>`, um segundo comando. Agora o
    relatório a imprime junto com o achado, que é o que o fundador pediu:

        "e em que ponto do processo deu o erro e se alterar ele traz impacto
         bom ou ruim em outras buscas"

    Zero cota, zero rede.
    """
    # ⚠️ A COLUNA `funcoes` JÁ É A RESPOSTA, e não precisa de AST. Ela lista
    # `arquivo:funcao` separados por `;` — e quando tem mais de uma entrada, a
    # pergunta daquela caixa É respondida em mais de um lugar. Exemplo real:
    # a caixa de cover lista `station_pool._judge`, `recording_judge.judge_titles`
    # E `ordenacao._ranked` — esta última é exatamente a irmã que o Portão B
    # existe para achar. Contar chamadores por AST aqui seria uma segunda
    # resposta para uma pergunta que o mapa já responde.
    from relatorio import le_caixas

    fora: dict[str, str] = {}
    try:
        caixas = le_caixas()
    except Exception:
        return {}
    for cid, linha in caixas.items():
        partes = [p.strip() for p in (linha.get("funcoes") or "").split(";") if p.strip()]
        if len(partes) > 1:
            fora[cid] = " · ".join(partes[1:][:3])
    return fora


# ----------------------------------------------------------------------------
# cota
# ----------------------------------------------------------------------------
async def _cota() -> tuple[int, int]:
    from hearqa_ai.home.providers import youtube_budget

    _silencia()
    gastas = await youtube_budget.spent_today()
    return gastas, youtube_budget.DAILY_SEARCHES


def _cota_txt(antes: int, depois: int) -> str:
    return f"cota: {antes} → {depois}" if antes != depois else f"cota: {depois} (não gastou)"


# ----------------------------------------------------------------------------
# a corrida
# ----------------------------------------------------------------------------
def _rotulo(e: Any) -> str:
    return f"{(e.subtitle or '?')[:24]} / {(e.title or '')[:30]}"


def _trilha(funil: Funil, track_id: str, rodada: int) -> str:
    """As caixas desta rodada pelas quais a faixa passou, em ordem."""
    partes: list[str] = []
    for d in funil.degraus:
        if d.rodada != rodada or track_id not in d.faixas:
            continue
        estado = d.faixas[track_id]
        partes.append(d.nome if estado == "admitida" else f"{d.nome}({estado})")
    return " ".join(partes) or "—"


def _cortadas(funil: Funil, rodada: int) -> str:
    """`caixa n (motivo: exemplo)` para cada caixa que tirou faixa nesta rodada."""
    partes: list[str] = []
    for d in funil.degraus:
        if d.rodada != rodada or not d.motivos:
            continue
        for motivo, n in d.motivos.items():
            exemplo = (d.exemplos.get(motivo) or [""])[0]
            partes.append(f"{d.nome} {n} ({motivo}{': ' + exemplo if exemplo else ''})")
    return "   ".join(partes)


async def corrida(semente: str, genero: bool | None, *, rodadas: int, so_primeira: bool) -> dict[str, Any]:
    from hearqa_ai.home.discovery.search import find_all
    from hearqa_ai.home.queue_builder import queue_for, seed_for
    from hearqa_ai.home.radio import build_radio_batch

    _silencia()
    funil = Funil(pedido=semente)
    fila: list[Any] = []
    ids: set[str] = set()
    linhas: list[str] = []
    gastas, teto = await _cota()
    linhas.append(f'rastro de "{semente}" — {VAGAS} vagas, até {rodadas} refis')
    linhas.append(f"cota antes: {gastas} de {teto} buscas usadas (restam {teto - gastas})\n")
    cota_inicial = gastas

    def _serve(novas: list[Any], rodada: int, titulo: str, antes: int, depois: int) -> None:
        linhas.append(f"{titulo:<58} {_cota_txt(antes, depois)}")
        for e in novas:
            fila.append(e)
            ids.add(e.id)
            trilha = _trilha(funil, e.id, rodada)
            # De onde veio: a fonte que o `veio_de` anotou; senão, se passou
            # pela caixa R, o pool guardado; senão, a busca desta rodada.
            veio = funil.origem.get(e.id) or ("banco" if trilha.startswith("R") or " R " in f" {trilha} " else "busca")
            linhas.append(f"  {len(fila):2}. {_rotulo(e):<58} veio: {veio:<8} {trilha}")
        cortadas = _cortadas(funil, rodada)
        linhas.append(f"      {'+' if rodada else ''}{len(novas)} faixas ({len(fila)})" + (f"   cortadas: {cortadas}" if cortadas else ""))
        linhas.append("")

    # rodada 0 — /play
    funil.rodada = 0
    shown, _ = await find_all(
        semente, hinted_kind="music", country=COUNTRY, lang=LANG,
        user_sub=USER, funil=funil,
    )
    # ⚠️ AS DUAS PERGUNTAS, COMO O PRODUTO AS FAZ — e foi a falta disto que me
    # fez medir um caminho que o produto não toma. `router.play` roda
    # `_is_station_ask` e `seed_for` em paralelo e, quando as respostas
    # DIVERGEM, refaz a fila pelo ramo da estação. Medido em `maracatu`: a
    # LLM diz "é gênero", mas o canal do 1º vídeo é "Maracatu Águia Dourada -
    # Topic", então `seed_for` sozinho devolvia aquele grupo e o rastro
    # gravava 45 faixas de uma busca por um conjunto específico.
    #
    # `--tipo` força a resposta; "auto" (o padrão) pergunta ao produto.
    from hearqa_ai.home.router import _is_station_ask

    if genero is None:
        try:
            genero = await _is_station_ask(semente, shown)
        except Exception as exc:  # sem a pergunta, segue como busca
            linhas.append(f"  (a pergunta 'é gênero?' falhou: {type(exc).__name__})")
            genero = False
    seed, genre = await seed_for(shown, query=semente, station=semente if genero else "")
    fila0 = await queue_for(
        USER, seed=seed, genre=genre, exclude=[shown.id] if shown else [],
        country=COUNTRY, lang=LANG, limit=VAGAS, funil=funil,
    )
    linhas[0] = linhas[0].replace(
        f'"{semente}" —', f'"{semente}" ({"gênero" if genero else "artista"}) —', 1,
    )
    depois, _ = await _cota()
    novas = ([shown] if shown else []) + [e for e in fila0 if e.id not in ids and (shown is None or e.id != shown.id)]
    # A faixa que JÁ TOCAVA não ocupa vaga do pedido — é a 21ª, e o rodapé a
    # declara. As outras param em `VAGAS`.
    novas = novas[: VAGAS + (1 if shown else 0)]
    _serve(novas, 0, "rodada 0 · /play (1ª visita, prazo 2,5s)", gastas, depois)
    gastas = depois
    if so_primeira:
        linhas.append(f"cota depois: {gastas} de {teto} (gastou {gastas - cota_inicial})")
        return {"linhas": linhas, "funil": funil, "fila": fila, "seed": seed, "genre": genre,
                "cota_gastou": gastas - cota_inicial, "cota_restam": teto - gastas}

    # rodada 1 — /radio, e os refis
    for rodada in range(1, rodadas + 1):
        # ⚠️ A RODADA 1 SEMPRE RODA — ela é a ÚNICA que pode buscar no YouTube.
        #
        # A rodada 0 é o `/play`, que tem 2,5s para a primeira música e por
        # isso não busca: ela monta a fila só com o banco. O cliente então
        # chama `/radio` em seguida, e é essa que busca e devolve a fila de
        # verdade. Parar antes dela mede o BANCO, não o produto — e foi o que
        # o rastro fez, porque a guarda "cheguei a 20" rodava antes.
        #
        # `--so-primeira` é como se pede a medida sem busca, de propósito.
        if rodada == 1:
            # O `/radio` SUBSTITUI a fila do banco; só o refil acrescenta.
            fila.clear()
            ids.clear()
            if shown is not None:
                fila.append(shown)
                ids.add(shown.id)
        elif len(fila) >= VAGAS:
            linhas.append(f"chegou a {VAGAS}: parou (a 1ª parada do cliente)")
            break
        funil.rodada = rodada
        titulo = "rodada 1 · /radio (busca + escrita no banco)" if rodada == 1 else f"rodada {rodada} · refil"
        try:
            lote = await build_radio_batch(
                USER, seed, country=COUNTRY, lang=LANG, limit=VAGAS,
                exclude=sorted(ids), genre=genre, page=rodada - 1,
                interactive=False, aviso={}, funil=funil,
            )
        except Exception as exc:  # o rastro mostra a falha; não a esconde
            linhas.append(f"{titulo}: falhou — {type(exc).__name__}: {str(exc)[:80]}")
            break
        depois, _ = await _cota()
        novas = [e for e in lote if e.id not in ids]
        # ⚠️ O TETO É DO PEDIDO, E O RASTRO ESTAVA ESTOURANDO. A guarda acima
        # roda ANTES da rodada, então uma rodada que passa de `VAGAS` já foi
        # servida quando ela confere — e o rastro imprimia 26 e 32 faixas para
        # um pedido de 20. O cliente para em 20; o instrumento tem de parar
        # onde o cliente para, senão mede uma fila que ninguém recebe.
        teto_da_fila = VAGAS + (1 if shown else 0)
        if len(fila) + len(novas) > teto_da_fila:
            novas = novas[: max(0, teto_da_fila - len(fila))]
        _serve(novas, rodada, titulo, gastas, depois)
        gastas = depois
        if not novas:
            linhas.append("a rodada não trouxe faixa nova: parou (a 2ª parada do cliente)")
            break
    linhas.append(f"cota depois: {gastas} de {teto} (gastou {gastas - cota_inicial})")
    return {"linhas": linhas, "funil": funil, "fila": fila, "seed": seed, "genre": genre,
            "cota_gastou": gastas - cota_inicial, "cota_restam": teto - gastas}


# ----------------------------------------------------------------------------
# --estado: o banco e a cota, sem gastar nada
# ----------------------------------------------------------------------------
async def estado() -> list[str]:
    gastas, teto = await _cota()
    return [
        f"cota: {gastas} de {teto} buscas usadas hoje (restam {teto - gastas})",
        *_banco(os.environ.get("HEARQA_LOCAL_STORE", "")),
    ]


def _banco(caminho: str) -> list[str]:
    """O banco local, partição por partição e pool por pool. Só leitura."""
    linhas: list[str] = []
    if not caminho or not Path(caminho).is_file():
        linhas.append(f"banco: {caminho or '(HEARQA_LOCAL_STORE não definido)'} — não existe ainda")
        return linhas
    con = sqlite3.connect(caminho)
    total = con.execute("select count(*) from itens").fetchone()[0]
    linhas.append(f"banco: {caminho} — {total} linhas, {Path(caminho).stat().st_size / 1_048_576:.1f} MB")
    linhas.append("  por partição:")
    for pk, n in con.execute("select pk, count(*) from itens group by pk order by 2 desc"):
        linhas.append(f"    {n:6d}  {pk}")
    linhas.append("  pools guardados (o que a 1ª música usa):")
    agora = time.time()
    pools = list(con.execute("select sk, doc from itens where pk='HOME#STATION'"))
    if not pools:
        linhas.append("    nenhum — toda cena é 1ª visita (nível 0 do banco)")
    for sk, doc in pools:
        d = json.loads(doc)
        envs = [json.loads(r) if isinstance(r, str) else r for r in d.get("envelopes") or []]
        artistas = {(e.get("subtitle") or "").strip() for e in envs} - {""}
        reprovadas = len(d.get("notTheRecord") or [])
        idade = (agora - float(d.get("refreshedAt") or agora)) / 86400
        linhas.append(
            f"    {d.get('seed', sk)!r:22} {len(envs):3} faixas  {len(artistas):3} artistas"
            f"  {reprovadas:3} reprovadas  {idade:5.1f} dias"
        )
    return linhas


# ----------------------------------------------------------------------------
def _json(resultado: dict[str, Any]) -> dict[str, Any]:
    funil: Funil = resultado["funil"]
    ev = funil.evento()
    for d, bruto in zip(ev["degraus"], funil.degraus, strict=False):
        d["rodada"] = bruto.rodada
        d["faixas"] = dict(bruto.faixas)
    return {
        "pedido": funil.pedido, "seed": resultado["seed"], "genre": resultado["genre"],
        "fila": [{"id": e.id, "artista": e.subtitle, "titulo": e.title} for e in resultado["fila"]],
        "funil": ev,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="o rastro de uma estação: onde cada faixa entrou ou caiu")
    ap.add_argument("semente", nargs="*", help='a cena ou o artista, ex.: forró, "rock classico"')
    ap.add_argument("--tipo", choices=("auto", "genero", "artista"), default="auto")
    ap.add_argument("--rodadas", type=int, default=RODADAS)
    ap.add_argument("--so-primeira", action="store_true", help="só a 1ª visita (≤1 busca)")
    ap.add_argument("--estado", action="store_true", help="banco, pools e cota — zero cota")
    ap.add_argument("--tecnico", action="store_true",
                    help="a trilha por ids de caixa, para a IA (o padrão é o relatório)")
    ap.add_argument("--caixa", metavar="ID",
                    help="a ficha de uma caixa do mapa e o alcance dela — zero cota")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verboso", action="store_true",
                    help="mostra o log do pipeline (por padrão só o rastro)")
    args = ap.parse_args(argv)
    semente = " ".join(args.semente).strip()
    global _VERBOSO
    _VERBOSO = args.verboso

    if args.estado or not semente:
        if not semente and not args.estado:
            print("sem semente: mostrando o ESTADO (zero cota). Para o rastro: hea-estacao \"forró\"\n")
        for linha in asyncio.run(estado()):
            print(linha)
        return 0

    # ⚠️ "auto" É DECIDIDO DENTRO DA CORRIDA, e não aqui: a pergunta do produto
    # (`router._is_station_ask`) precisa do VENCEDOR da busca, que só existe
    # depois do `find_all`. Ver `corrida`.
    genero = None if args.tipo == "auto" else (args.tipo == "genero")

    try:
        resultado = asyncio.run(corrida(semente, genero, rodadas=args.rodadas, so_primeira=args.so_primeira))
    except Exception as exc:  # nunca um traceback na cara do fundador
        print(f'o rastro de "{semente}" falhou antes de servir: {type(exc).__name__}: {str(exc)[:120]}')
        return 1
    if args.json:
        print(json.dumps(_json(resultado), ensure_ascii=False, indent=1))
    elif args.tecnico:
        print("\n".join(resultado["linhas"]))
    else:
        # O PADRÃO É O RELATÓRIO, e a troca é deliberada: a trilha por id é
        # para a IA abrir a linha do CSV; quem lê primeiro é o fundador.
        from relatorio import mesma_cancao_pelo_modelo, o_modelo_nomeia, relatorio

        # ⚠️ A PERGUNTA É DO MODELO, e por isso roda aqui — não dentro do
        # `relatorio`, que é puro de propósito. Medido: uma regra de texto
        # acertou 3 de 7 casos difíceis (juntou "A Volta da Asa Branca" com
        # "Asa Branca", juntou um medley) e o modelo acertou 7 de 7.
        # Falha ABERTA: sem resposta, o relatório diz "não perguntado" em vez
        # de "não há" — que foi a mentira que motivou este conserto.
        # ⚠️ O ESTADO VEM DO BANCO, numa leitura, ZERO cota e ZERO pergunta
        # nova: veredito, rank no catálogo do artista, ouvintes e quando foi
        # julgado. É o que o relatório precisava para parar de imprimir a
        # RESPOSTA do modelo no lugar do estado.
        try:
            fatos = asyncio.run(_fatos_do_banco(resultado["fila"]))
        except Exception as exc:
            print(f"(a ficha do banco falhou: {type(exc).__name__})")
            fatos = {}

        try:
            cancoes = asyncio.run(
                mesma_cancao_pelo_modelo(resultado["fila"], fatos)
            )
        except Exception as exc:
            print(f"(a pergunta 'é a mesma canção?' falhou: {type(exc).__name__})")
            cancoes = None

        # ⚠️ QUEM RESPONDE "O QUE FALTA" É O MODELO, NÃO A TAG DO LAST.FM. A
        # versão anterior comparava a fila com `tag_top_tracks` e o fundador
        # recusou a fonte e a ideia: a tag lista Lady Gaga em `forro`, e uma
        # lista fixa de músicas é régua. Ver `relatorio.o_modelo_nomeia`.
        # Custo: uma pergunta ao modelo, ZERO cota do YouTube.
        try:
            nomeadas = asyncio.run(o_modelo_nomeia(semente))
        except Exception as exc:
            print(f"(a pergunta 'quais respondem o pedido?' falhou: {type(exc).__name__})")
            nomeadas = None

        antes = le_o_placar_anterior(semente)
        # ⚠️ AS OUTRAS QUEDAS APARECEM, mesmo sem invalidar o placar. Elas
        # mudam o CONTEÚDO da fila (um vlog que passou, um artista mal
        # atribuído) e quem lê precisa saber — só não são motivo para jogar
        # fora a contagem de famosas e repetidas.
        outras = sorted(set(_quedas_quaisquer()) - set(_quedas_do_modelo()))
        if outras:
            print(f"(o modelo não respondeu em: {', '.join(outras)} — "
                  "muda o conteúdo da fila, não o placar)")
        print(relatorio(
            resultado["funil"], resultado["fila"], semente=semente,
            cota_gastou=resultado["cota_gastou"], cota_restam=resultado["cota_restam"],
            cancoes=cancoes,
            nomeadas=nomeadas,
            alcance=_a_irma_de_cada_caixa(),
            modelo_caiu=_quedas_do_modelo(),
            fatos=fatos,
            antes=antes,
            alvo=VAGAS,
            piso=_piso_servivel(),
        ))

        # ⚠️ GRAVA DEPOIS DE IMPRIMIR, e só quando o modelo respondeu. Gravar
        # um placar incompleto faria a próxima corrida comparar contra uma
        # medição que não mediu — e anunciar melhora onde o modelo tinha
        # calado é a mentira que §4.14 registra.
        if not _quedas_do_modelo():
            from relatorio import conta_o_placar, famosas, o_banco_sustenta

            grupos, _n = famosas(resultado["funil"], resultado["fila"])
            sust, _contra = o_banco_sustenta(resultado["fila"], fatos or {})
            grava_o_placar(
                semente,
                conta_o_placar(
                    resultado["fila"], grupos, cancoes, sust, fatos,
                ),
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
