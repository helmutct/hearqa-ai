"""Preenche o `channelId` nas linhas que já existem. Uma vez só.

POR QUE UM SCRIPT E NÃO ESPERAR A VARREDURA
===========================================
`refresh_sweep` já retro-preenche o campo — mas só toca linhas com mais de 21
dias, e medido agora **nenhuma linha do corpus passa de 20 dias**: a varredura
diária vem mantendo tudo fresco, que é o trabalho dela. Então o preenchimento
aconteceria ao longo de semanas, uma fatia por dia, e nada estaria pronto hoje.

Isto faz de uma vez o que a varredura faria devagar. Depois dele, a varredura
mantém o campo atualizado sozinha e este script não precisa rodar de novo.

O CUSTO É DESPREZÍVEL, E É DO POOL CERTO
========================================
`enrich_videos` é `videos.list`: **1 unidade por 50 vídeos, do pool de
10.000/dia** — o mesmo que a varredura de conformidade usa. Ele NUNCA toca as
100 buscas diárias. Corpus de ~5.278 linhas → ~106 unidades, ~1% do pool.

O QUE ISTO DESTRAVA
===================
`harvest_channel` precisa de um `channelId`, e sem ele vale o teto que
`youtube.py:396` registra: "um canal filtrado da BUSCA nunca pode entrar no
catálogo". Medido: 78% dos artistas bancados (1.446 de 1.845) têm exatamente
UMA faixa. Pedir "2pac" devolve uma fila de um; o canal dele tem 30 faixas,
por 2 unidades.

USO
===
    cd hearqa-ai
    export $(grep -E "^YOUTUBE_API_KEY=" .env | xargs)   # a chave DEV
    .venv/bin/python scripts/backfill_channel_ids.py --dry-run
    .venv/bin/python scripts/backfill_channel_ids.py --apply

⚠️ NUNCA com a chave de produção. Ela é compartilhada por todos os usuários e
já foi esgotada duas vezes por varreduras de desenvolvimento — e embora este
script use o pool folgado, o `_grant_id` do orçamento é por chave, então
misturar as duas confunde a contabilidade.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.home.discovery import song_key, song_store  # noqa: E402
from hearqa_ai.home.providers.youtube import enrich_videos  # noqa: E402
from hearqa_ai.shared.dynamodb import update_item  # noqa: E402

#: `videos.list` aceita 50 ids por chamada, e é assim que o custo fica em
#: 1 unidade por 50 em vez de 1 por vídeo.
PAGE = 50


async def main(apply: bool, limit: int) -> None:
    rows = await song_store.iter_all()
    # Só o que ainda não tem. Rodar de novo depois é um no-op barato.
    faltando = [
        r for r in rows
        if any(not c.get("channelId") for c in (r.get("candidates") or []))
    ]
    print(f"linhas no corpus: {len(rows)}")
    print(f"sem channelId:    {len(faltando)}")
    if limit:
        faltando = faltando[:limit]
        print(f"limitado a:       {len(faltando)}")
    custo = -(-sum(len(r.get("candidates") or []) for r in faltando) // PAGE)
    print(f"custo estimado:   ~{custo} unidades do pool de 10.000")
    if not apply:
        print("\n--dry-run: nada escrito. Use --apply.")
        return

    now = int(time.time())
    escritas = preenchidos = 0
    for inicio in range(0, len(faltando), PAGE):
        lote = faltando[inicio:inicio + PAGE]
        ids = [c["videoId"] for r in lote for c in (r.get("candidates") or [])]
        try:
            vivo = await enrich_videos(ids[:PAGE])
        except Exception as exc:  # noqa: BLE001 - um lote ruim não para o resto
            print(f"  lote {inicio}: falhou ({type(exc).__name__}), seguindo")
            continue
        if not vivo:
            # AUSENTE NÃO É VAZIO. Uma resposta vazia significa que a chamada
            # falhou, não que os vídeos não têm canal — a varredura de
            # conformidade carrega a mesma regra, e por bom motivo: tratar
            # isso como "nenhum tem canal" esvaziaria o campo no corpus todo.
            continue
        for row in lote:
            cands = list(row.get("candidates") or [])
            mudou = False
            for c in cands:
                ch = (vivo.get(c.get("videoId")) or {}).get("channelId")
                if ch and not c.get("channelId"):
                    c["channelId"] = ch
                    mudou = True
                    preenchidos += 1
            if not mudou:
                continue
            try:
                # ESCRITA PARCIAL, não um put: `HOME#SONG` tem dois
                # escritores, e sobrescrever a linha inteira descartaria o que
                # o outro adicionou entre a leitura e a escrita.
                # `iter_all` devolve `songKey` (que É o SK) e nenhum PK — o
                # PK é constante para toda a tabela de músicas. A primeira
                # versão disto leu `row["PK"]` e falhou 36 vezes seguidas com
                # `'PK'`, o que é exatamente por que se testa num lote de 50
                # antes de tocar 5.278 linhas.
                await update_item(
                    song_key.SONG_PK, row["songKey"],
                    update_expression="SET candidates = :c, refreshedAt = :r",
                    expression_attribute_values={":c": cands, ":r": now},
                )
                escritas += 1
            except Exception as exc:  # noqa: BLE001
                print(f"  escrita falhou em {row.get('songKey','')[:40]}: {exc}")
        if escritas and escritas % 200 == 0:
            print(f"  ... {escritas} linhas escritas")

    # JULGUE PELO NÚMERO DE LINHAS, não pelo de chamadas. Uma execução que
    # reporta muitas chamadas e zero linhas está quebrada, não minuciosa — já
    # aconteceu neste projeto, reportando ~90 músicas "bancadas" contra zero
    # linhas escritas.
    print(f"\nlinhas escritas:   {escritas}")
    print(f"candidatos com id: {preenchidos}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    #  existe e é o PADRÃO, mas aceito explicitamente porque o
    # docstring o documenta — uma flag citada nas instruções e ausente do
    # parser faz a primeira execução falhar por engano meu, não do operador.
    p.add_argument("--dry-run", action="store_true", help="não escreve (padrão)")
    p.add_argument("--apply", action="store_true", help="escreve de verdade")
    p.add_argument("--limit", type=int, default=0, help="só as N primeiras linhas")
    a = p.parse_args()
    asyncio.run(main(a.apply, a.limit))
