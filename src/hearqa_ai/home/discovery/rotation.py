"""Dois cliques no mesmo pedido não podem devolver a mesma estação.

O REQUISITO, nas palavras do fundador
=====================================
    "playlists com algum grau de randomicidade, porque senão sempre retorna a
     mesma coisa para o usuário para a mesma pesquisa. Por exemplo, se o
     usuário clicar duas vezes em rock clássico precisa ser diferente em cada
     uma."

MEDIDO ANTES DESTE MÓDULO, e falhava por inteiro:

    classic rock   1o clique=20  2o clique=20  em comum=20  (100%)
    samba          1o clique=20  2o clique=20  em comum=20  (100%)

A CAUSA, e ela não era falta de mecanismo
=========================================
`_variation_window` já roda uma janela por `page`, e os REFIS já incrementam
`page` — uma estação varia enquanto se escuta. O que nunca variava era o
COMEÇO: os cinco pontos de partida do app mandam `page: 0` fixo, e a rota de
gênero corta `tag_top_artists` nos mesmos 12 primeiros nomes toda vez.

E havia oferta de sobra sendo ignorada. Medido na API real, TODOS os gêneros
testados devolvem 100 artistas para o mesmo custo (leitura cacheada 7 dias,
zero cota do YouTube):

    classic rock  100      samba  100      forro  100
    jazz          100      enka   100

Doze usados, oitenta e oito descartados — oito janelas inteiras de variedade
que o produto já tinha comprado e nunca serviu.

POR QUE DERIVADA, E NÃO ALEATÓRIA
=================================
Um `random()` puro quebraria três coisas que funcionam:

  * **O pool cross-user** (`station_pool`) é chaveado por `(seed, country,
    lang)` e não tem TTL. Uma janela sorteada a cada requisição espalharia
    faixas de janelas diferentes no MESMO pool, e ele degradaria para todo
    mundo — o incidente `s1|elvis presley` com 39 faixas de um artista já
    mostrou o custo de escrever num pool compartilhado sem cuidado.
  * **Reprodutibilidade**: um lote que não se consegue reproduzir não se
    consegue depurar. Com a semente derivada, o mesmo ouvinte no mesmo dia
    obtém a mesma estação — que é o que permite investigar uma reclamação.
  * **Os refis**: `page` já avança durante a escuta. Uma base aleatória por
    requisição faria o refil pular para uma janela sem relação com a anterior,
    trocando "a estação evolui" por "a estação se contradiz".

`(user_sub, seed, dia)` dá o que se quer sem custar nada disso: dois OUVINTES
diferentes começam em janelas diferentes no mesmo dia, e o MESMO ouvinte começa
em outra janela amanhã. É o "algum grau" que o pedido descreve — variação
garantida, não caos.

⚠️ O DIA É UM PARÂMETRO, e não `date.today()` lido aqui dentro. Um módulo que
lê o relógio não é testável sem congelar tempo global, e este projeto já tem a
regra: `Date.now()` proibido nos scripts de workflow pela mesma razão.

⚠️ A DERIVAÇÃO VALE PARA A JANELA, NUNCA PARA A ORDENAÇÃO DO LOTE
=================================================================
Uma versão deste módulo exportava também um `seeded_rng` derivado do mesmo
material, para semear `round_robin_by_key`. Foi deletado, e a razão é o
requisito principal.

O plano lista quatro camadas de aleatoriedade e dá material derivado a ESTA —
a janela de artistas — porque aqui a derivação separa dois ouvintes e sobrevive
aos refis. A camada 4 pede o oposto: o acaso que decide, dentro de um empate de
qualidade, qual grupo abre a fila.

Semeá-la por `(user_sub, seed, dia)` congela o mesmo ouvinte: pedir "rock
clássico" duas vezes no mesmo dia devolveria a MESMA fila para sempre, que é o
requisito invertido. `test_radio_variety.TestOneArtistStationStillVaries`
prende isso com doze chamadas do mesmo usuário, e o docstring de lá resume a
divisão em uma frase: **a qualidade decide QUAL banda, o acaso decide dentro
dela.**

Um `nonce` por clique também não resolve: nos cinco pontos de partida do app
`page` chega 0 e um segundo clique imediato tem o mesmo histórico, então
qualquer material derivado do estado fica constante.
"""

from __future__ import annotations

import hashlib


def window_start(
    *, user_sub: str, seed: str, day: str, windows: int, page: int = 0
) -> int:
    """Em qual janela ESTE ouvinte começa hoje, para este pedido.

    Devolve o índice da janela (0..windows-1), já somado de `page` para que os
    refis continuem avançando a partir de onde o ouvinte começou.

    Pura e determinística: mesmos argumentos, mesmo resultado. Nunca levanta —
    entrada vazia devolve 0, que é o comportamento de hoje.
    """
    if windows <= 1:
        return 0
    material = f"{user_sub}|{seed}|{day}".encode()
    # BLAKE2b com digest curto: barato, bem distribuído, e — ao contrário de
    # `hash()` — ESTÁVEL entre processos. O `hash()` do Python é randomizado por
    # execução (PYTHONHASHSEED), então um Lambda novo daria outra janela para o
    # mesmo ouvinte no mesmo dia, e o pool veria as duas.
    digest = hashlib.blake2b(material, digest_size=8).digest()
    base = int.from_bytes(digest, "big") % windows
    return (base + max(0, page)) % windows


def rotate(itens: list[str], *, start: int, size: int) -> list[str]:
    """A janela de `size` itens que começa em `start`, circular.

    Circular porque a lista de artistas de uma tag é um RANKING, não um ciclo:
    parar no fim devolveria janelas curtas justamente nas posições mais altas.
    Dar a volta mantém toda janela do mesmo tamanho.
    """
    if not itens or size <= 0:
        return []
    if size >= len(itens):
        return list(itens)
    inicio = (max(0, start) * size) % len(itens)
    return (itens + itens)[inicio : inicio + size]


__all__ = ["window_start", "rotate"]
