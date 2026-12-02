"""O banco local: ligar, olhar, zerar.

POR QUE ISTO EXISTE
===================
A AWS foi cancelada e o banco de 729k itens se foi. O algoritmo roda sobre um
arquivo SQLite (`shared/local_store`), e o estado inicial é **vazio** — o que
muda como se lê toda medição:

⚠️ **NUM BANCO VAZIO, TODA CENA PARECE DEFEITO DE DESCOBERTA.** A tabela de
causas do funil (índice → pool → fila) separa ESCRITA de SELEÇÃO de DESCOBERTA
comparando os três degraus. Com o índice em zero, os três degraus dão zero, e a
leitura "baixo já no índice → DESCOBERTA" é verdadeira mas inútil: não é defeito
do código, é um banco novo. As medições antigas (`reggae 1/12`, `samba 12/12 com
5 fora do pool`) eram daquele banco e **não se reproduzem aqui**.

O jeito de sair do zero é o jeito do produto: **toda busca de usuário colhe**
(invariante 5). Então se enche pedindo estações, não com um colhedor — e é por
isso que este script NÃO tem um comando de colheita (invariante 6: nenhum cron,
nenhum pré-aquecimento). O `--estacao` abaixo pede uma estação de verdade, pelo
mesmo caminho que o app pede, e a colheita acontece como consequência.

USO
===
    # ligar (uma vez por shell)
    export HEARQA_LOCAL_STORE=~/.hearqa/local.db
    export AI_PROVIDER=anthropic        # sem Bedrock, que é AWS
    export $(grep -E "^YOUTUBE_API_KEY=|^LASTFM_API_KEY=|^ANTHROPIC_API_KEY=" .env | xargs)

    uv run python scripts/banco_local.py --info
    uv run python scripts/banco_local.py --estacao samba       # GASTA COTA
    uv run python scripts/banco_local.py --zerar

⚠️ `--estacao` GASTA COTA DE BUSCA (o teto é 100 chamadas/dia para o produto
inteiro). `--info` e `--zerar` custam zero.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


def _exige_banco_local() -> Path:
    """⚠️ FALHA ALTO se a variável não estiver posta.

    Sem ela o código fala com a AWS — que não existe mais — e o erro chegaria
    como `ProfileNotFound` trinta quadros abaixo, parecendo um problema de
    credencial em vez de um passo esquecido.
    """
    from hearqa_ai.shared.local_store import local_store_path

    caminho = local_store_path()
    if caminho is None:
        sys.exit(
            "HEARQA_LOCAL_STORE não está definida.\n"
            "  export HEARQA_LOCAL_STORE=~/.hearqa/local.db\n"
            "Sem ela o código tenta falar com a AWS, que foi cancelada."
        )
    return caminho


async def _info() -> None:
    """O que o banco tem, por partição. Custo zero."""
    from hearqa_ai.shared.dynamodb import _recurso_local, _table_name

    caminho = _exige_banco_local()
    if not caminho.is_file():
        print(f"banco: {caminho}\n  (ainda não existe — nenhuma escrita até agora)")
        return

    tabela = await _recurso_local(caminho, _table_name()).Table(_table_name())
    total = tabela.contagem()
    tamanho = caminho.stat().st_size / 1_048_576

    print(f"banco: {caminho}")
    print(f"  {total} linhas, {tamanho:.1f} MB\n")

    if not total:
        # ⚠️ ISTO É UM AVISO, NÃO UM ERRO. Um banco vazio é o estado inicial
        # legítimo, e a leitura do funil muda por causa dele.
        print("  VAZIO — e isto muda como ler o funil:")
        print("  toda cena vai parecer DESCOBERTA, porque o índice está em zero.")
        print("  Peça estações (`--estacao <cena>`) e o banco cresce pela colheita.")
        return

    print("  por partição:")
    for pk, n in tabela.particoes()[:25]:
        print(f"    {n:6d}  {pk}")


async def _estacao(semente: str, country: str, lang: str) -> None:
    """Pede uma estação pelo caminho REAL. É isto que faz o banco crescer.

    ⚠️ CHAMA `build_radio_batch`, a mesma função que a rota chama. Não é um
    atalho de colheita: a rota só valida JWT e plano antes de chamar isto, então
    o que roda aqui é o produto.
    """
    from hearqa_ai.home import radio
    from hearqa_ai.home.providers.youtube_budget import remaining_today

    _exige_banco_local()

    resta = await remaining_today()
    print(f"cota de busca restante hoje: {resta}")
    if not resta:
        # ⚠️ O MESMO CUIDADO DO `--funil`: busca sem orçamento devolve VAZIO em
        # silêncio, e vazio se parece com "quebrado", "não existe" e "o filtro
        # rejeitou". Medir nesse estado produz uma nota sobre prova incompleta.
        sys.exit(
            "COTA ESGOTADA — a busca devolveria vazio em silêncio e a medida "
            "seria inválida. Espere a renovação (meia-noite do Pacífico)."
        )

    print(f'pedindo a estação "{semente}" (country={country}, lang={lang})…')
    # `user_sub` é POSICIONAL na assinatura real — passá-lo por nome junto com
    # `seed` por nome funciona, mas a ordem aqui espelha a definição.
    faixas = await radio.build_radio_batch(
        "local", semente, country=country, lang=lang, limit=20, genre=True,
    )

    print(f"\n{len(faixas)} faixas:")
    for i, e in enumerate(faixas, 1):
        print(f"  {i:2d}. {e.title}")

    if len(faixas) < 20:
        # Honestidade sobre o que isso significa num banco novo.
        print(
            f"\n⚠️ {len(faixas)} de 20. Num banco novo isto é esperado: a escada "
            "degrada pela similaridade e o índice ainda está raso. Peça a mesma "
            "cena de novo depois de algumas colheitas antes de culpar o código."
        )


def _zerar() -> None:
    """Apaga o arquivo. É para isto que um banco local num arquivo serve."""
    caminho = _exige_banco_local()
    for sufixo in ("", "-wal", "-shm"):  # o WAL deixa dois arquivos irmãos
        alvo = Path(str(caminho) + sufixo)
        if alvo.exists():
            alvo.unlink()
            print(f"apagado: {alvo}")
    print("banco zerado.")


def main() -> None:
    p = argparse.ArgumentParser(
        description="O banco local do algoritmo de música.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--info", action="store_true", help="o que o banco tem (zero cota)")
    p.add_argument("--estacao", metavar="CENA", help="pede uma estação (GASTA COTA)")
    p.add_argument("--country", default="BR")
    p.add_argument("--lang", default="pt")
    p.add_argument("--zerar", action="store_true", help="apaga o arquivo")
    args = p.parse_args()

    if args.zerar:
        _zerar()
    elif args.estacao:
        asyncio.run(_estacao(args.estacao, args.country, args.lang))
    else:
        # `--info` é o padrão: o comando sem argumento não deve gastar cota.
        asyncio.run(_info())


if __name__ == "__main__":
    if "AWS_PROFILE" in os.environ:
        # Não é fatal, mas confunde: um profile posto faz parecer que a AWS
        # ainda participa, e o erro de credencial apareceria como se fosse
        # problema de permissão.
        print(
            f"nota: AWS_PROFILE={os.environ['AWS_PROFILE']} está definida e não "
            "é usada aqui — o banco é local.\n",
            file=sys.stderr,
        )
    main()
