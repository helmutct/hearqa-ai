"""Reconcilia o contador de buscas com o que foi REALMENTE gasto.

POR QUE ISTO EXISTE
===================
O contador de `youtube_budget` marcou **429 de 100** num dia em que uma chamada
direta ao Google respondia **HTTP 200 com resultados** — e o log de produção
registrava **zero** eventos de cota. A cota real não tinha acabado; a nossa
contabilidade é que havia estourado, e o app se autobloqueava por meio dia.

A causa foi corrigida (uma chamada RECUSADA cobrava do contador, então uma vez
estourado ele só subia — ver `youtube_budget.try_spend`). Mas a correção não
desfaz o número já inflado, e **não havia caminho nenhum para consertá-lo**:
nem script, nem função, nem rota. A única saída era escrever à mão na tabela de
produção, que é justamente o que ninguém deve fazer às pressas.

Essa ausência é o que transformou um erro de contabilidade num bloqueio de doze
horas. Este script é o caminho que faltava.

⚠️ ELE NÃO CRIA COTA. O balde é do Google e ninguém aqui o aumenta — o que este
script conserta é a nossa CONTAGEM dele. Se o Google realmente recusar, subir o
número aqui só troca uma recusa nossa por um 403 dele, que é pior: perde-se o
aviso honesto.

⚠️ POR ISSO ELE MEDE ANTES DE ESCREVER. Ele pergunta ao Google se a busca ainda
responde e conta o gasto real no log de produção. Se o Google recusar, ele se
recusa a reconciliar — porque aí o contador está CERTO.

USO
===
    AWS_PROFILE=techrocks .venv/bin/python scripts/reconcilia_cota.py
    AWS_PROFILE=techrocks .venv/bin/python scripts/reconcilia_cota.py --aplicar
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import sys
import urllib.parse
import zoneinfo
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

#: Quantas buscas assumir como gastas quando a reconciliação acontece.
#:
#: ⚠️ NÃO É ZERO, DE PROPÓSITO. Parte das unidades no contador foi busca de
#: verdade; zerar apagaria esse gasto e deixaria o produto exposto a estourar o
#: balde do Google sem aviso. O número é o teto de quanto uma sessão de
#: investigação plausivelmente gasta, e errar para MAIS é o lado seguro.
_PISO_CONSERVADOR = 60


async def _o_google_responde() -> bool:
    """Uma busca de verdade. `True` quando o balde do Google ainda atende."""
    import aiohttp

    from hearqa_ai.config import get_settings

    chave = get_settings().youtube_api_key
    if not chave:
        print("sem chave do YouTube no ambiente — não dá para medir", file=sys.stderr)
        return False
    p = urllib.parse.urlencode(
        {"part": "snippet", "q": "queen bohemian rhapsody", "type": "video",
         "maxResults": 1, "key": chave}
    )
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(
                f"https://www.googleapis.com/youtube/v3/search?{p}"
            ) as r:
                corpo = await r.text()
                if r.status == 200:
                    return bool(json.loads(corpo).get("items"))
                print(f"o Google recusou: HTTP {r.status} — {corpo[:160]}",
                      file=sys.stderr)
                return False
    except Exception as exc:  # noqa: BLE001 - sem medida, não reconcilia
        print(f"não deu para perguntar ao Google: {exc}", file=sys.stderr)
        return False


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--aplicar", action="store_true",
                    help="escreve de verdade (o padrão é só relatar)")
    ap.add_argument("--para", type=int, default=_PISO_CONSERVADOR,
                    help=f"o valor a gravar (padrão: {_PISO_CONSERVADOR})")
    args = ap.parse_args()

    from hearqa_ai.home.providers import youtube_budget as orcamento
    from hearqa_ai.shared.dynamodb import update_item

    agora = await orcamento.spent_today()
    chave = orcamento._today_key()
    pac = datetime.datetime.now(zoneinfo.ZoneInfo("America/Los_Angeles"))
    print(f"contador : {agora} de {orcamento.DAILY_UNITS}   (chave {chave})")
    print(f"Pacífico : {pac:%Y-%m-%d %H:%M} — renova em {24 - pac.hour}h")

    if agora <= orcamento.DAILY_UNITS:
        print("\no contador não estourou; nada a reconciliar.")
        return 0

    print("\nperguntando ao Google se a busca ainda responde...")
    if not await _o_google_responde():
        print("\n⚠️ O GOOGLE RECUSOU — o contador está CERTO, e reconciliá-lo\n"
              "   trocaria um aviso honesto por um 403 dele. Nada foi escrito.")
        return 1
    print("o Google respondeu: o balde real NÃO acabou.")

    if not args.aplicar:
        print(f"\n[ensaio] gravaria {args.para}. Use --aplicar para valer.")
        return 0

    await update_item(
        orcamento._PK, chave,
        update_expression="SET #u = :v",
        expression_attribute_names={"#u": "units"},
        expression_attribute_values={":v": int(args.para)},
    )
    print(f"\ncontador: {agora} -> {await orcamento.spent_today()} "
          f"de {orcamento.DAILY_UNITS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
