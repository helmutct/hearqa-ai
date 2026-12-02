# Comentários arquivados do caminho da estação (2026-11-21)

O que saiu do código ao enxugá-lo, por arquivo e por função, com a
linha de origem. A LÓGICA não mudou: cada remoção passou pelo portão
`ast.dump` (árvore idêntica). As medições que ainda explicam uma
decisão pertencem a `decisoes-medidas.md` e à coluna `medidas` do
mapa — isto aqui é o sedimento, guardado para não se perder.


---

## `home/discovery/plan.py`

### (módulo)

```
# (linha 1)
"""Quanto ler do banco, quanto colher e quanto buscar — para ESTE pedido.

A REGRA QUE ORIENTA TUDO, nas palavras do fundador
=================================================
    "o banco NUNCA é suficiente para uma busca, pode ser quase suficiente,
     sempre queremos processar mais conteúdo — a exceção é quando a cota
     diária do YouTube acabou, aí nos viramos com o banco."

Então não existe um piso de "banco bom". Existe uma subtração: o que o pedido
quer menos o que o banco tem, e o resto é trabalho de descoberta. Medido, o
banco é sempre o parceiro menor — `classic rock` 13%, samba 12%, jazz 5%,
forró 3%.

E não existe "encher o banco por antecipação": não sabemos o que o usuário vai
pedir. O gasto segue o PEDIDO, e o banco melhora porque foi usado. Uma agenda
de colheita foi medida e rejeitada antes — colhia `1kilo` e `8d bollywood
gaana`, artistas que ninguém pediu.

OS DOIS BALDES SÃO INDEPENDENTES, e é isso que torna a ordem óbvia
==================================================================
    search.list            100 CHAMADAS/dia   →  ~4,00 por faixa aproveitada
    playlistItems/videos   10.000 unidades/dia →   0,04 por faixa   (100x)

Colher primeiro não é uma otimização: é a diferença entre gastar o recurso que
acaba e gastar o que sobra. E o dia em que a busca acaba é o MELHOR dia para
colher, porque não há competição — por isso `harvests` não zera junto.

PURO DE PROPÓSITO
=================
Nenhum I/O, nenhuma rede, nenhuma chave. A decisão inteira é testável sem tocar
em DynamoDB nem no YouTube — que é o que permite mutar cada constante e ver o
teste ficar vermelho, em vez de calibrar contra produção.
"""
```

```
# (linha 40)
#: Quantas faixas o estoque precisa ter para servir uma fila de N.
#:
#: A intuição do fundador — "para 20 músicas talvez precisemos de 200" — bate
#: com quatro fatores já medidos NESTE repo, e é daí que o número sai:
#:
#:     pool >= lote                  ~3x   (`_MAX_POOL` 60 para limite 15-20)
#:     exclusão por histórico        ~2x   (2ª escuta cai de 13 para 5 artistas)
#:     juiz + `_drop_unheard`        ~1,3x
#:     dedup por `song_key`          ~1,2x
#:                                   ─────
#:                                   ~9,4  ->  10
#:
#: ⚠️ CRITÉRIO DE SOBREVIVÊNCIA: se trocar por 5 OU por 20 não quebrar nenhum
#: teste, esta constante não está fazendo trabalho e deve ser DELETADA, não
#: ajustada. Uma constante que nada mede é um número que envelhece sozinho.
```

```
# (linha 57)
#: Faixas que uma colheita de canal rende, em média.
#:
#: ⚠️ ESTA CONSTANTE É UMA PROMESSA, E ELA PRECISA SER VERDADEIRA. `plan_for`
#: dimensiona a BUSCA subtraindo o que a colheita cobre, então prometer mais do
#: que o executor entrega faz o plano concluir que a busca não é necessária —
#: e o banco para de crescer sem que nada erre.
#:
#: Foi exatamente o que aconteceu. Ela valia 40 enquanto
#: `radio._HARVEST_TRACKS_PER_CHANNEL` valia 5:
#:
#:     o plano pedia    4 canais x 40 = 160 faixas
#:     o código dava    1 canal  x  5 =   5 faixas      <- 32x menos
#:
#: Com um gap de 150 o plano pedia UMA busca, e o pool de `sertanejo` ficou em
#: 64 faixas contra as 200 do alvo — por meses, com a fórmula correta e a cota
#: intacta.
#:
#: ⚠️ DERIVADA DO EXECUTOR: medido no canal de `Bruno & Marrone`, pedir 30
#: rende 22 depois dos portões, ~73%.
#:
#: ⚠️ O TESTE QUE ESTA LINHA CITAVA NUNCA EXISTIU. Dizia aqui que
#: `test_a_promessa_do_plano_e_verdadeira` prendia esta constante a
#: `radio._HARVEST_TRACKS_PER_CHANNEL`; `grep` em `tests/` devolve zero. A
#: promessa 22↔30 continua SOLTA, e é exatamente a que já custou meses uma vez
#: (ver o bloco abaixo).
#:
#: Uma citação de teste que não existe é pior que nenhuma: ela encerra a
#: pergunta "isto está protegido?" com um sim falso.
```

```
# (linha 95)
#: Quantos canais uma RODADA consegue colher de fato — o teto do executor.
#:
#: ⚠️ `HARVEST_MAX` ACIMA É O PEDIDO; ESTE É A ENTREGA, e a diferença é o que
#: a subtração do gap tem de respeitar. `radio._schedule_harvest` faz
#: `min(quantos, _HARVEST_PER_BATCH)`, então pedir 4 e receber 2 é o normal,
#: não uma falha.
#:
#: O teto do executor tem medição própria (ver `radio._HARVEST_PER_BATCH`):
#: colher um canal custa ~9,0s, o semáforo deixa 2 simultâneos, e 4 canais
#: viram DUAS ondas de ~18s — acima dos 15s que o cliente espera, o que faz a
#: rodada inteira ser descartada. Subir este número não torna a promessa
#: verdadeira; torna a colheita perdida.
#:
#: ⚠️ É CÓPIA DELIBERADA, pela mesma razão que `INTERACTIVE_RESERVE`: importar
#: de `radio` arrastaria o motor inteiro para dentro deste módulo, que se
#: declara PURO no topo. A igualdade é presa por teste —
#: `test_o_plano_da_cota.py`, `test_o_teto_da_rodada_e_um_numero_so`.
```

```
# (linha 118)
#: O PISO. A regra do fundador tornada literal: sempre há descoberta, exceto
#: com a cota esgotada. Sem isto, um pool que enche o lote encerra a
#: requisição e o banco nunca cresce — que é a razão mecânica da cobertura
#: travada.
```

```
# (linha 127)
#: Reserva do balde de busca para quem está esperando uma resposta.
#:
#: ⚠️ É O MESMO NÚMERO QUE `youtube_budget.INTERACTIVE_RESERVE`, E A IGUALDADE
#: É PRESA POR TESTE — `test_o_plano_da_cota.py`,
#: `TestOsNumerosSaoDERIVADOSNaoChutados.test_a_reserva_e_um_numero_so`.
#: (Citava `test_one_rule_per_question.py`, apagado pelo commit `03f4d632`; o
#: teste sobreviveu renomeado, a referência é que ficou podre.) Antes dizia apenas "espelha", que é uma promessa
#: que ninguém verifica: dois números iguais escritos à mão divergem em
#: silêncio, e a divergência aqui não quebra nada — ela só passa a deixar o
#: trabalho de fundo comer a reserva de quem está esperando.
#:
#: ⚠️ E É CÓPIA DE PROPÓSITO, não descuido. Importar de `youtube_budget`
#: arrastaria `config` e `shared.dynamodb` para dentro deste módulo, que se
#: declara PURO logo no topo — é essa pureza que permite mutar cada constante
#: daqui e ver o teste ficar vermelho, em vez de calibrar contra produção.
#: Medido: o import funciona e não quebra nada; o custo é o contrato, não a
#: execução. Então o número fica, e o teste é quem garante que ele é um só.
```

### plan_for

```
# (linha 174)
    """O plano para um pedido, dado o que o banco cobre e a cota que resta.

    `hits` vem de `coverage.measure` — quantos alvos deste pedido o índice já
    resolve. Nunca levanta: um plano é sempre produzível, mesmo com tudo zerado.

    ⚠️ `faltam_famosos` É A PERGUNTA QUE FALTAVA, e sem ela este plano contava
    faixas sem nunca perguntar QUAIS. Provado:

        plan_for(hits=200 faixas FUNDAS)   -> buscas=0, "index_rich"
        plan_for(hits=200 faixas FAMOSAS)  -> buscas=0, "index_rich"

    As duas leituras eram IDÊNTICAS. Um banco de 200 faixas fundas declarava-se
    rico e desligava a descoberta — com ZERO músicas que alguém conhece.

    `None` é abstenção e mantém o comportamento antigo: um chamador que não sabe
    medir fama não deve ser forçado a chutar. Ver `coverage.faltam_famosos`.
    """
```

```
# (linha 191)
    # ⚠️ O ALVO É LIMITADO PELO QUE O PEDIDO SABE NOMEAR, e esta linha é a
    # correção do fundador: *"quando disse 200 músicas, são 200 músicas
    # RELATIVAS A BUSCAS, e não 200 músicas quaisquer"*.
    #
    # `hits` sempre foi relativo ao pedido (`coverage.measure` recebe os alvos
    # DESTE pedido), mas o alvo de estoque era absoluto — e as duas unidades
    # não se comparam. MEDIDO em samba: o pedido gera **117 alvos**, então
    #
    #     falta = 200 - 117 = 83     mesmo com o banco cobrindo TUDO
    #
    # e o plano comprava busca para sempre, sem nunca poder dizer
    # `index_rich`. Um pedido não pode ser cobrado por músicas que ele não
    # sabe nomear.
    #
    # `None` é abstenção e mantém o comportamento antigo: um chamador que não
    # conta alvos não deve ser forçado a chutar.
```

```
# (linha 213)
    # ⚠️ UM HIT QUE FALTA VALE MAIS QUE CEM FAIXAS FUNDAS.
    #
    # A subtração acima é de QUANTIDADE, e ela pode dizer "cheio" enquanto os
    # hits do pedido não estão no banco. Quando isso acontece, o trabalho de
    # descoberta é REAL mesmo com o estoque grande — e é exatamente o caso que
    # fazia a cota ser gasta comprando "Bon Jovi Have a Nice Day" em vez de
    # "Livin' on a Prayer".
    #
    # O gap passa a ser o MAIOR dos dois: o de quantidade e o de fama, este
    # medido na mesma escala (cada hit que falta vale `OVERSHOOT` faixas, que é
    # quantas o estoque precisa por vaga servida).
```

```
# (linha 227)
    # ⚠️ O GAP DE FAMA TEM A SUA PRÓPRIA CONTA, E EM OUTRA ESCALA.
    #
    # Duas coisas o tornavam quase inerte, e as duas foram medidas:
    #
    # 1. UMA BUSCA DE ALVO RENDE ~1 ALVO, NÃO 25. O `radio.py` já registrava o
    #    custo: *"comprar 'Jorge Ben' devolve 25 resultados dos quais ~1 é
    #    canônica; comprar 'Jorge Ben Mas, Que Nada!' compra o alvo. A cota
    #    gasta é a MESMA."* Dimensionar fama com `TRACKS_PER_SEARCH` (25)
    #    subdimensionava por 25x.
    #
    # 2. A COLHEITA ABSORVIA O GAP QUE ELA NÃO SABE PAGAR. Colher APROFUNDA um
    #    canal que o banco já conhece — não descobre a música famosa de um
    #    artista AUSENTE. Com 10 famosas faltando, as 4 colheitas "cobriam" 88
    #    das 100 faixas e sobrava 1 busca: o mesmo que faltando 1.
    #
    # Então o piso de busca por FAMA é contado em ALVOS e não passa pela
    # subtração da colheita. A colheita continua acontecendo — ela é barata e
    # aprofunda o que existe — mas não desconta o que falta de cânone.
```

```
# (linha 247)
    # A COTA ACABOU. A exceção do fundador, explícita.
    #
    # `from_index` perde o teto: sem descoberta possível, cortar o banco é
    # gratuitamente pior. E a colheita CONTINUA — é o balde de 10.000, que a
    # busca nunca tocou. Tratar os dois como um só desligaria o caminho barato
    # justamente no dia em que ele é a única coisa que resta.
```

```
# (linha 263)
    # COLHER PRIMEIRO, sempre que faltar. 100x mais barato, e de outro balde.
    #
    # E COLHER TAMBÉM QUANDO NÃO FALTA NADA, com o mínimo: é assim que "o banco
    # nunca é suficiente" se cumpre sem gastar o recurso escasso. Um índice que
    # cobre este pedido ainda não cobre o próximo, e aprofundar um canal custa
    # do balde de 10.000 que a busca nunca toca.
```

```
# (linha 275)
    # BUSCAR SÓ O QUE A COLHEITA NÃO COBRE, com teto.
    #
    # ⚠️ DESCONTA O QUE A RODADA ENTREGA, NUNCA O QUE ESTE PLANO PEDE.
    #
    # `harvests` acima é o PEDIDO da requisição e pode valer até `HARVEST_MAX`
    # (4). Mas o executor tem um teto DURO de rodada — `radio._HARVEST_PER_BATCH`
    # (2) — e `_schedule_harvest` toma o menor dos dois:
    #
    #     picked = list(fresh.items())[: min(quantos, _HARVEST_PER_BATCH)]
    #
    # Esse teto está CERTO e tem medição: 4 canais levam ~18s contra os 15s que
    # o cliente espera, e a rodada inteira seria descartada (ver o comentário em
    # `radio._HARVEST_PER_BATCH`). O defeito era aqui: a subtração acreditava em
    # `4 × 22 = 88` faixas quando o máximo fisicamente entregável é `2 × 22 = 44`
    # — e então comprava MENOS busca do que o gap precisava.
    #
    # MEDIDO com `limit=20`:
    #
    #     hits=50  falta=67   descontava 88 -> apos=0  -> searches=1 (o piso)
    #                         real:      44 -> apos=23 -> searches=1  <- falta 1
    #
    # Vinte e três faixas sem fonte nenhuma, e o plano se declarando satisfeito.
    #
    # ⚠️ É A MESMA FAMÍLIA DE DEFEITO QUE `TRACKS_PER_HARVEST` JÁ REGISTRA ter
    # custado meses: a constante prometia 40 enquanto o executor dava 5, o plano
    # concluía que a busca era desnecessária e o pool de `sertanejo` ficou em 64
    # faixas contra as 200 do alvo. Lá o fator era 32x; aqui é 2x, e foi por isso
    # que passou despercebido.
    #
    # Prende: `test_o_plano_da_cota.py`, classe `TestAColheitaDescontaOQueEntrega`.
```

```
# (linha 309)
    # O PISO É SOBRE DESCOBERTA, NÃO SOBRE BUSCA — e a distinção é a diferença
    # entre o piso e um imposto.
    #
    # "O banco nunca é suficiente, sempre queremos processar mais conteúdo"
    # significa que a requisição sempre faz ALGUM trabalho de descoberta. Não
    # significa comprar uma busca quando não falta nada: `search.list` são 100
    # CHAMADAS por dia para o produto inteiro, e um pool que já cobre o pedido
    # gastaria uma delas para redescobrir o que tem.
    #
    # Aplicado a `searches` sozinho, o piso fazia exatamente isso — mesmo com
    # `falta == 0` e `reason == "index_rich"`. Os testes que existem para
    # impedir um refill de pagar busca com pool quente ficaram vermelhos, e
    # estavam certos: colher já é descoberta, e é a barata.
```

```
# (linha 329)
    # ⚠️ BANCO VAZIO GASTA O TETO, e isto é regra do fundador: *"Se o banco
    # está vazio, busca tudo da quota do YouTube (fica caro, gasta várias
    # quotas, e está certo)"*.
    #
    # Sem esta linha, limitar o alvo pelos alvos do pedido (a correção acima)
    # REDUZIA a cena fria: com 117 alvos o gap virava 117, a colheita cobria 88
    # e sobravam 2 buscas em vez de 4. Medido — foi uma regressão que eu
    # introduzi ao consertar a unidade, e as duas regras são independentes:
    # o alvo limita o que se considera "cheio", não o que se gasta no vazio.
```


---

## `home/queue_builder.py`

### (módulo)

```
# (linha 1)
"""The up-next list for a play — the one place that guarantees a queue exists.

THE BUG THIS ENDS
=================
Playing anything was supposed to create a full queue of upcoming tracks. It
often created a queue of ONE, and the listener got silence after the first
song. It was reported and fixed several times, and it kept coming back — not
because the fix regressed, but because the guarantee was never structural.

Every queue was assembled on the CLIENT, by a second, **un-awaited** HTTP call
to a different endpoint. Measured, five ways it broke:

  * the call was `void`, so a failure logged to diagnostics and told the user
    nothing, and the queue was length 1 for the whole round trip;
  * it needed a seed derived from the envelope's artist, and an empty artist
    silently produced no queue at all;
  * four of five play call-sites never passed what it needed — forgetting was
    not a type error and broke no test;
  * an empty refill batch returned silently, leaving the queue at 1;
  * nothing anywhere asserted a size.

So the answer is not another client-side fix. The queue belongs in the
server's response, where it is a fact about the answer rather than a protocol
both sides must remember — and where the website, the TV app and the Alexa
relay get it for free, none of which had the client logic at all.

WHAT MAKES IT CORRECT AS WELL AS PRESENT
========================================
Nothing here decides what a good track is. `build_radio_batch` already answers
that, and this module asks it: the pool is judged, fame-ordered and
band-shuffled, half the batch belongs to the artist asked for and half to
neighbours (`_ANCHOR_SHARE`), and the caller's exclusions keep repeats out. A
second implementation of "pick good songs" is exactly the duplication this
codebase keeps paying for.

WHAT IT REFUSES TO DO
=====================
It does not spend. `no_spend=True` reads the station pool and the banked
catalogue — two DynamoDB reads, no YouTube quota, no model calls — because the
listener is waiting on their FIRST track and must not wait on 4-8 provider
searches. A short queue now beats a full queue after the music should have
started; the client's normal refill tops it up.

It never raises, and never returns a partial answer silently: an empty queue is
logged as `play_queue_empty` so a recurrence is visible rather than mute, which
is the property all five failures above lacked.
"""
```

```
# (linha 59)
#: How many tracks to ASK FOR behind the one about to play.
#:
#: TWENTY, roughly 70 minutes. Ten is reachable in one sitting, which puts the
#: listener back at the end of the queue — the exact place this module exists
#: to keep them away from.
#:
#: ⚠️ IT IS A TARGET, AND TODAY IT IS NOT MET. Measured against the live index:
#:
#:     Queen 6 tracks / 2 artists      Pink Floyd 8 / 1
#:     Metallica 5 / 2                 Elvis Presley 8 / 2
#:
#: Two reasons, both structural rather than bugs here:
#:
#:   * THE STATION POOLS ARE EMPTY. `station_pool` held nothing for any seed
#:     sampled — so the cheap path falls through to the banked catalogue alone.
#:   * `_CATALOGUE_SHARE` deliberately caps the catalogue's contribution,
#:     because the index holds only the SEED artist and a catalogue-only batch
#:     is a discography, not a station. The neighbours that fill the rest come
#:     from the fan-out, which this path must not pay for.
#:
#: So a first queue is currently 5-8 real tracks rather than 20 — a large
#: improvement on the queue of ONE it replaces, and short of the goal. The
#: client's normal refill (`/v1/home/radio`, full path) tops it up, and every
#: refill warms the pool for the next listener, so this improves on its own.
#: Do not "fix" it by widening the catalogue share: that trades the station
#: back for a discography, which is the measured regression `_ANCHOR_SHARE`
#: and `_CATALOGUE_SHARE` both exist to prevent.
#:
#: A GENRE ASK RETURNS ZERO TODAY, and that one is worth closing: measured,
#: `tag_top_artists("rock")` is already cached and its top eight artists have
#: 42 banked tracks between them. `_from_catalogue` is artist-only by design,
#: so nothing reads them. Filling a genre queue from the tag's top artists'
#: catalogues costs no quota and is the obvious next step — left out of this
#: change deliberately, because it is a new capability rather than the fix.
```

```
# (linha 95)
#: The listener is waiting on their first track, so the whole queue lookup gets
#: this long and then gives up. On timeout the play proceeds with no queue and
#: the client refills — today's behaviour exactly, never an error.
#:
#: 1.5s, AND THE FIRST NUMBER WAS WRONG. It was 0.4s, guessed rather than
#: measured, and a run against the live index returned an empty queue for every
#: seed — Queen, Metallica, Pink Floyd, rock, Elvis — all timing out at exactly
#: 401ms. The unit tests were green throughout, because they stub the store.
#:
#: Measured from a laptop: `station_pool.load` 409ms, `song_store.by_artist`
#: 213ms, `artist_top_tracks` 105ms, sequential, ~1.9s in total for Queen. But
#: an EMPTY `get_item` also costs 103ms here, which is the round trip to
#: us-east-1 — in Lambda, same region, that term nearly vanishes. So this
#: budget is sized for the slow case rather than the normal one, which is what
#: a deadline is for: it exists to stop a pathological wait, not to enforce a
#: latency target on a healthy path.
#:
#: Measured end to end after that fix: 1.2-1.8s per seed from a laptop, of
#: which most is round trips. It is still well inside a play — the track is
#: resolved and streaming while this runs, and the queue only has to arrive
#: before the FIRST song ends — and it is concurrent with the station check in
#: `router.play`, so it costs the response `max(...)` rather than a sum.
#:
#: 2.5s rather than 2.0 because the goal is to catch a pathological wait, not
#: to enforce a latency target: a deadline that trims the normal path returns
#: an EMPTY QUEUE, which is the exact bug this module exists to end. Measured
#: at 0.4s it did precisely that — every seed timed out and every queue came
#: back empty, with all unit tests green because they stub the store.
```

### queue_for

```
# (linha 138)
    """Tracks to play after the current one. Never raises, never blocks long.

    Returns `[]` when the stores have nothing to offer — an honest empty that
    the caller reports, rather than a wait or a lie.
    """
```

```
# (linha 148)
    # ⚠️ O QUE O PRAZO IA JOGAR FORA. `asyncio.wait_for` CANCELA a tarefa, e o
    # trabalho pronto morre com ela. Medido em produção para `classic rock`:
    #
    #     build_radio_batch sem prazo   9,11s  -> 20 faixas
    #        Blue Öyster Cult, Toto, 10cc, CCR, Queen, The Who
    #     com o prazo de 2,5s           ->  ZERO
    #
    # E os 8s depois do primeiro segundo são ENRIQUECIMENTO, não descoberta:
    # `_com_as_famosas` 1,75s, `_vereditos_do_banco` 1,44s, `_audiencia_do_banco`
    # 1,43s, `classify.non_song_indexes` 1,20s. O pool guardado já respondia
    # aos 0,94s. Quem esperava recebia nada enquanto 115 faixas boas estavam
    # prontas — 23 vezes em 24 horas.
    #
    # Esta lista é do CHAMADOR, então sobrevive ao cancelamento.
```

```
# (linha 173)
                # PART OF THE POOL'S KEY, so reading with the wrong value
                # misses every warm pool. Measured on production: Metallica
                # held 19 tracks under `bg=True` and 0 under `bg=False`, and
                # this path was hardcoded to False — which is why a first
                # queue was 5-8 tracks instead of twenty.
```

```
# (linha 190)
        # O prazo venceu — mas o que já estava pronto continua bom. Servir o
        # parcial é estritamente melhor que servir nada: é a MESMA fila, só sem
        # os últimos degraus de ordenação, e o refil do cliente pede de novo
        # logo em seguida. Vazio continua vazio quando não deu tempo de nada.
        #
        # NÃO RETORNA AQUI: cai no filtro de `exclude` abaixo, senão a promessa
        # de "nunca enfileirar o que já toca" valeria só no caminho rápido.
```

```
# (linha 205)
    # ENFORCED HERE, NOT ASSUMED OF THE ENGINE. `build_radio_batch` already
    # honours `exclude`, so this is belt and braces — and it is warranted: the
    # single most visible way a queue can be wrong is playing the track the
    # listener is already hearing, and this module is where "what plays next"
    # is promised. A caller should not have to know which of two layers keeps
    # that promise.
```

```
# (linha 217)
    # ⚠️ O CORTE VEM DEPOIS DO FILTRO, nunca antes. O caminho normal já volta
    # cortado de `build_radio_batch`; o PARCIAL vem com a reserva de
    # `_com_reserva` justamente para que `banned` coma a folga em vez de comer
    # a fila. Cortar aqui é o que transforma a reserva em entrega cheia.
```

### seed_for

```
# (linha 236)
    """What to build the queue FROM, and whether it names a tag.

    THE SERVER KNOWS THIS; THE CLIENT WAS GUESSING. `continuationFor` derived
    the seed from the played envelope's subtitle, so a track whose artist was
    missing produced no seed, no station and no queue — one of the five breaks.
    Here the query has just been resolved, so the answer is known rather than
    inferred.

    Order matters. A station ask ("something chill") is a TAG and must seed the
    genre engine; anything else seeds from the ARTIST, because a title seeds
    badly — searching "Bohemian Rhapsody" builds a station of that one song,
    while "Queen" builds a station. That is the same reasoning the client-side
    version carried, kept because it was right.

    Falls back to the raw query only when there is no artist to use, which is
    better than returning nothing: a queue seeded from the words the listener
    actually said still plays music they asked for.

    ⚠️ `subtitle` É O CANAL, E UM CANAL NÃO É UM ARTISTA.
    ==================================================
    Esta função lia `envelope.subtitle` como se fosse o artista. Para uma faixa
    vinda do índice isso é verdade — o `song_store` guarda o artista já
    resolvido. Para qualquer coisa que NÃO passou pelo índice, `subtitle` é o
    nome do canal do YouTube, e semear a estação com ele é o defeito medido em
    produção:

        vídeo    "Ultimate 80s Rock Anthems 🔥 Bon Jovi • Queen • Guns N Roses"
        canal    "Vintage Club"          (1h15 de compilação, 20 músicas)
        semente  "rock 80"               -> tratada como ARTISTA

    O Last.fm NUNCA se abstém: perguntado por um artista inexistente ele
    improvisa. Medido na API real, `artist.getsimilar?artist=rock 80` devolve
    exatamente DOIS nomes — `Jorge Celedon` e `Los Chiches Vallenatos` — e o
    pool `s8|rock 80||` foi para produção com 14 faixas de rock e **41 de
    vallenato colombiano**, servidas a quem pediu rock dos anos 80.

    POR QUE `artists_of` E NÃO UMA REGRA DE DURAÇÃO. Duração não separa
    compilação de obra longa, e `discovery/search.py` já registra a medição: um
    teto de 45 min apaga Nusrat Fateh Ali Khan e um khyal de 59 min, enquanto as
    compilações que envenenaram este pool têm 18-41 min e passam por baixo.
    Tampouco serve uma lista de palavras — este repositório já a deletou duas
    vezes por ser cega em 2 dos 8 locales.

    `artist_of_upload` responde exatamente a pergunta que falta ("quem toca esta
    gravação?") e, o que decide o caso, **ABSTÉM-SE quando não há um artista** —
    que é precisamente o que uma compilação é. Medido nos 8 idiomas do app:
    7 de 7 compilações abstidas (en/es/hi/ja/fr/de/pt) e 5 de 5 músicas reais
    resolvidas, incluindo Fairuz em árabe, Lata Mangeshkar e 坂本九.

    E ela resolve o caso vizinho em vez de rejeitá-lo: "Queen - Live at Wembley
    (Full Concert)" devolve `Queen`. Um show do próprio artista É uma semente
    válida; só não é uma faixa de fila. São duas perguntas diferentes, e esta
    função só responde à primeira.

    A ABSTENÇÃO É O SINAL, MAS SÓ SOBRE O CANAL. `artist_of` falha aberto, então
    `None` significa "não achei" OU "o modelo caiu" — o próprio módulo avisa que
    quem PERSISTE precisa distinguir os dois. Aqui nada é persistido e o custo de
    errar é simétrico: sem artista confiável, a query é a melhor semente que
    existe, que é exatamente o fallback que esta função já tinha. Uma queda do
    modelo degrada para "semeia pela query", nunca para estação vazia.
    """
```

```
# (linha 298)
        # ⚠️ A GRAFIA QUE NÓS DECLARAMOS, NÃO A QUE FOI DIGITADA.
        #
        # O provedor indexa cada cena sob UM nome. Medido ao vivo: `forró`
        # devolve 20 artistas (Calcinha Preta, Luiz Gonzaga, Falamansa) e
        # `forro` devolve ZERO — e com zero a cena perde autoridade, cai no
        # degrau do modelo em `seeds.artists_for_genre`, e ele a INVENTA
        # (`plano_para("forro")` -> Chico César, Fábio Jr., Jorge & Mateus).
        # O pool é cross-user e sem TTL, então isso contamina toda a base.
        #
        # `semente_declarada` abstém (`""`) fora do catálogo, e aí a grafia do
        # ouvinte segue intacta — é ganho ou inerte, nunca prejuízo.
```

```
# (linha 320)
            # ⚠️ O ACERTO TAMBÉM É LOGADO, e não só a abstenção. O modelo TROCA
            # a semente da estação — de `TurmadoPagode` para `Turma do Pagode`,
            # ou para o nome errado — e o log só registrava quando ele se
            # calava. "O modelo renomeou o que você pediu" nunca aparecia, e é
            # uma das decisões que mais muda o resultado.
```


---

## `home/discovery/harvest.py`

### (módulo)

```
# (linha 1)
"""Harvest an artist's catalogue from their own channel, ~100× cheaper.

THE ECONOMICS
=============
Finding music through `search.list` costs **100 quota units** and returns ~25
mixed results — reactions, tutorials, live cuts, lyric videos — of which the
ranker keeps one. That is ~4.00 units per usable track, against a 10,000/day
pool shared by every user of the product, with no paid tier at any price.

Enumerating a channel instead:

    channelId (UC…) → uploads playlist (UU…)   pure string transform, 0 units
                    → playlistItems.list       1 unit per 50 video ids
                    → enrich_videos            1 unit per 50 (duration/category)

**~0.04 units per track**, and higher quality, because an artist's own channel
is pre-curated: measured on acdcVEVO, 50/50 were categoryId=10 and 50/50 were
song-length. The `channelId` that seeds it arrives inside the `videos.list`
response search already pays for (see `providers/youtube.enrich_videos`).

THE TRAP THIS MODULE EXISTS TO AVOID
====================================
A category+duration gate is NOT enough, and believing it was would have been
expensive — the resolution index has no TTL, so a bad harvested row is served
to every user forever. Measured live on the dev key:

  * **"The Rock Heroes - Topic"** — 3,480 uploads, every rock standard by
    title ("Paint It Black", "Imagine", "Comfortably Numb"). A CDBaby cover
    band: `℗ 2023 Tony Jones`. Its "Paint It Black" is **31 seconds** long.
  * **"Highway To Hell - Topic"** — 21 uploads. A band *named after* the AC/DC
    song, on Big Eye Music, with an album called "Thunderstruck". Its
    "Big Balls" is 3m42s, categoryId=10, and a perfectly plausible title —
    it **passes** duration and category cleanly.

Both would have been harvested wholesale. The distinguishing fact is not in the
title, the channel name, or the duration: it is *who actually performs this
song*. Same lesson as the 2CELLOS/Thunderstruck bug — when every threshold
fails, the missing thing is a fact, not a better number.

So each candidate must survive two independent statements agreeing:

  1. what the upload CLAIMS  — YouTube's auto-generated `Track · Artist`
     credit line, written by the distributor, not by an uploader
     (`providers/youtube.claimed_artist`);
  2. what the WORLD says     — Last.fm attribution by listener count
     (`providers/lastfm.canonical_artist`), keyless and uncapped.

Disagreement rejects. **Abstention also rejects** — `canonical_artist` returns
None for a title too ambiguous to attribute ("Imagine"), and a permanent index
is the wrong place to record a guess. Skipping costs one search later; a wrong
row costs every user forever.
"""
```

```
# (linha 75)
# NOT THE SAME BOUNDS AS `_is_partial()`, and the old comment claiming they
# were is what hid the difference for so long.
#
# THE FLOOR IS SHARED. 45 seconds means "a Short, not a song" in both places,
# so it is imported rather than re-typed.
```

```
# (linha 82)
# THE CEILING IS DELIBERATELY TIGHTER, because harvest has no judge behind it.
#
# The ranker raised its own ceiling to 45 minutes on a real measurement (see
# `LONG_MIN_SECONDS`): a 15-minute cap deleted 11 of 23 hindustani khyal
# results, 7 of 25 carnatic alapana and 12 of 26 qawwali, including Nusrat
# Fateh Ali Khan's own recordings. That was right THERE — and the same comment
# says why it was safe: "duration alone cannot separate a long raga from a long
# compilation… what CAN separate them is meaning, and the model already does",
# with `recording_judge` scoring 11/12 on exactly that set.
#
# Harvest calls no judge. Widening it to match would admit every "Back In Black
# (Full Album)" straight into an index that has NO TTL and is shared by every
# user — caught by `test_a_full_album_upload_is_not_a_track` when this was
# unified by mistake, on a 42-minute AC/DC album.
#
# So the two are different questions with different defences, and the honest
# fix was to say so rather than to make one number serve both.
#
# ⚠️ THE GAP IS REAL AND STILL COSTS SOMETHING: a genuine 20-minute raga on an
# artist's own channel is still refused at harvest, so that repertoire enters
# the index only through paid search. Closing it properly means giving harvest
# the same semantic judge the ranker has — worth doing, and not a constant.
```

```
# (linha 115)
#: Quantas faixas de UM canal chegam ao índice.
#:
#: ⚠️ O TETO É DA GRAVAÇÃO, NÃO DA ENUMERAÇÃO. Enumerar é barato (1 unidade por
#: 50 ids); caro é encher o índice que a estação lê. Medido antes deste teto:
#: 231 artistas (7,5% dos nomes) ocupavam 47% do índice, com 91 linhas de
#: Falamansa das quais 2 eram famosas.
#:
#: TRINTA, e o número sai da própria medida: `artist_top_tracks` devolve 12
#: hits por artista, então 30 cobre o cânone inteiro com folga para versões e
#: para o que a tabela do provedor não lista. Menos que isso cortaria repertório
#: legítimo de quem tem catálogo largo; muito mais volta a diluir.
```

### split_title

```
# (linha 154)
    """Split "<Artist> - <Song> (Official Video)" into `(song, artist_or_None)`.

    Returns the song alone when the title carries no artist prefix, which is
    the normal shape on an auto-generated `- Topic` upload.
    """
```

```
# (linha 164)
        # The separator must not be INSIDE a bracket. The pattern is
        # non-greedy, so on "Metallica: Fixxxer (Live - Sacramento, CA - July
        # 3, 2026)" it matched the FIRST " - ", which sits inside the
        # parenthetical — yielding song="Sacramento, CA - July 3, 2026)" and a
        # permanent index row keyed `metallica|july 3 2026`. Three such rows
        # reached the live index before this check existed.
        #
        # Detected by BALANCE rather than by listing bracket shapes: if the
        # prefix opens more brackets than it closes, the split landed inside
        # one. Falls through to the colon rule below rather than returning,
        # because such a title often still has a real "<Artist>: <Song>" head.
```

### (módulo)

```
# (linha 202)
# A trailing "(...)" or "[...]" left after the artist prefix is stripped. Only
# applied on the colon path, where the head is already known to be the channel's
# own artist — so what remains is that artist's own upload and the tail is
# provenance ("(Live - Sacramento, CA - July 3, 2026)"). Without this the same
# song stores one permanent row per performance date.
#
# NOT applied on the bare/dash paths: there a leading or sole parenthetical can
# be the title itself ("(I Can't Get No) Satisfaction"), and this is anchored to
# the END so it would not fire there anyway — but the narrower scope keeps that
# guarantee explicit rather than incidental.
```

### _unbalanced

```
# (linha 216)
    """True when `text` leaves a bracket open — i.e. it ends mid-parenthetical.

    Counting rather than pattern-matching, so it holds for any nesting depth
    and any of the three bracket shapes YouTube titles actually use. A title
    can legitimately CONTAIN balanced brackets ("(I Can't Get No) Satisfaction"),
    so only an UNCLOSED one indicates a bad split.
    """
```

### _artists_agree

```
# (linha 230)
    """True when two attributions name the same performer.

    Substring containment either way, because credits legitimately carry more
    detail than Last.fm's canonical name ("Queen" vs "Queen & David Bowie") and
    occasionally less. Both directions are checked so neither source has to be
    the more specific one.

    ACCENT-FOLDS, and that is not cosmetic. This used to fold with a bare
    `.lower()` + `isalnum()`, which keeps diacritics — so Last.fm's "Cesária
    Évora" did not match her own channel "Cesaria Evora - Topic", and the
    harvest gate rejected the artist's own uploads. Measured, it also rejected
    Marília Mendonça and Beyoncé on their own channels, while `search
    ._artists_match` accepted all three from the identical inputs.

    Two functions answering "are these the same act?" with different answers,
    and this one gates what enters the catalogue at all — so the disagreement
    was silently blocking exactly the non-Anglophone catalogue the product
    exists to reach. There is one folder now: `identity.normalise`.
    """
```

### harvest_channel

```
# (linha 259)
    """Tracks from a channel that survive the quality and attribution gates.

    Returns `[{videoId, title, artist, durationSeconds}]`, ready for
    `song_store.upsert`. Returns `[]` — **never raises** — on a tripped
    breaker, a missing key, a dead provider, or a channel that yields nothing:
    enumeration is an optimisation over search, so its failure must be silent
    and non-blocking, and a caller must always still be able to fall back.

    The guarantee is enforced HERE rather than trusted from below. The
    providers only swallow `httpx.HTTPError`; a DNS failure, a malformed JSON
    body or a Last.fm outage raises straight through them, and this promised
    "never raises" while propagating both — verified by stress test. Whatever a
    provider does, this boundary holds.

    `verify_attribution=False` skips the Last.fm cross-check. Only pass it for
    a channel already known to be the artist's own; it is the gate that stops
    a cover band being harvested wholesale.
    """
```

### priorizar_os_hits

```
# (linha 300)
    """Ordena a colheita pelos HITS DO PRÓPRIO ARTISTA, e corta no teto.

    O DEFEITO QUE ISTO CONSERTA
    ===========================
    `list_channel_uploads` enumera a playlist de uploads em ordem CRONOLÓGICA
    reversa — o que o artista publicou por último, não o que as pessoas ouvem.
    Com `MAX_TRACKS_PER_CHANNEL = 200` isso despeja a discografia inteira.
    MEDIDO no índice vivo:

        Falamansa    91 linhas ->  2 famosas   (2%)
        Iron Maiden  60 linhas ->  4 famosas   (7%)
        2Pac         76 linhas ->  8 famosas  (11%)
        Tomppabeats  46 linhas ->  0 famosas   (0%)

    E 231 artistas (7,5% dos nomes) ocupam 47% do índice. Não era falta de
    cobertura — os hits ESTÃO lá (Falamansa 12/12, Iron Maiden 10/10) — era
    DILUIÇÃO: eles vinham com 89 faixas fundas junto.

    ⚠️ ORDENA E CORTA, mas nunca abaixo do que a cena tem. É a regra que este
    projeto já registra: "the index is not demand — cap per artist, then rank
    by the artist's own top tracks".

    ⚠️ E A ABSTENÇÃO NÃO É PUNIDA. Um artista que o Last.fm não cataloga
    devolve tabela vazia, e aí a ordem de entrada é preservada INTEIRA — a cena
    que o provedor ignora não pode ser colhida pior por causa disso. É o mesmo
    guarda que protege qawwali, enka e fado em todo o resto do pipeline.

    ⚠️ ZERO COTA DO YOUTUBE. `artist_top_tracks` é Last.fm cacheado 7 dias, e o
    pipeline já paga essa mesma pergunta para julgar fama.
    """
```

```
# (linha 346)
    # ⚠️ SEM RAMO ESPECIAL PARA "NENHUMA CENA RECONHECE ESTE INTÉRPRETE", e isso
    # é deliberado: sem títulos conhecidos nenhum casa, todos recebem o mesmo
    # posto, e `sorted` é ESTÁVEL — a ordem de entrada sai intacta. Um `if not
    # nomes: return` foi escrito, mutado e removido por ser redundante, como já
    # aconteceu com a guarda "se o título já é um hit" em `musica_do_titulo`.
    # `test_a_cena_SEM_TABELA_nao_e_reordenada_nem_punida` prende o
    # COMPORTAMENTO, que é o que importa.
```

### _drop_non_songs

```
# (linha 377)
    """Remove uploads that are not song recordings.

    LAST, and deliberately so: the free structural gates (category, duration,
    attribution, variant families) have already run, so the model is only asked
    about the handful that survived them — one batched call per channel rather
    than one per upload.

    ~26% of what reached this point was tour vlogs, trailers and festival
    recaps, all of which pass every deterministic gate. See `classify` for the
    measurement and for why the model never gets the last word.

    Never raises and never removes on failure: `non_song_indexes` returns an
    empty set on any error, so a Bedrock outage costs the CLEANUP, never the
    harvest.
    """
```

### _drop_variant_families

```
# (linha 418)
    """Remove algorithmically-generated variant sets from a harvest.

    MEASURED ON THE FIRST SUCCESSFUL LIVE HARVEST: Linkin Park's channels
    yielded 32 rows, of which ~23 were "Already Over - Endel Cardio 1",
    "... Endel Version 3", "In My Head - Endel Warm Up 2" — an Endel
    partnership publishing dozens of workout/gaming soundscape renders of the
    same two songs. Every one passed category, duration AND attribution: they
    ARE Linkin Park, they ARE categoryId 10, they ARE 2-4 minutes.

    They are still not what anyone means by "play Linkin Park", and the index
    has no TTL, so each one permanently occupies a track key.

    THE SIGNAL IS STRUCTURAL, NOT LEXICAL. Deliberately NOT a list of
    "Endel"/"Soundscape"/"LPTV" keywords — that is the hand-tuned shape that
    goes stale the moment a different brand partnership appears, and it cannot
    generalise across languages. What actually distinguishes them is that ONE
    channel emits MANY titles sharing a stem before a separator. A real
    catalogue has one row per song; a render farm has fifteen per song.

    Kept loose (3+) so an artist's genuine "Song - Live" / "Song - Acoustic"
    pair survives — those are different recordings a listener might want.
    """
```

### _harvest

```
# (linha 481)
        # ⚠️ UMA PÁGINA POR VEZ, E O JULGAMENTO NO FIM DE CADA UMA — não no fim
        # da colheita inteira. O contrato desta função é acumular em `kept`
        # PROGRESSIVAMENTE, porque `harvest_channel` é a rede de segurança e
        # guarda o que já foi coletado quando a página seguinte falha. Juntar
        # tudo para julgar de uma vez descartava as faixas já verificadas —
        # cota de enumeração gasta, zero linhas gravadas. Um teste que existe
        # exatamente para isso pegou a regressão.
```

```
# (linha 509)
            # WHO THIS UPLOAD CLAIMS TO BE. Two channel shapes, and getting
            # this backwards keeps the impostors and drops the real artists:
            #
            #  * auto-generated (`- Topic`) — the distributor writes a
            #    `Track · Artist` credit line. Both impostors found live are
            #    this shape, so the claim is present and provably false.
            #  * hand-managed (VEVO, "Queen Official") — free-form description,
            #    NO credit line at all. Measured: every one of acdcVEVO's first
            #    50 uploads has `claimedArtist: None`. Requiring a credit line
            #    therefore rejected exactly the channels worth harvesting.
            #
            # So fall back to what the channel NAME asserts, minus branding.
```

```
# (linha 532)
            # A LIVE cut is not the canonical recording. The ranker already
            # demotes these at search time, but harvesting writes to an index
            # with NO TTL — so a live version admitted here becomes the one
            # permanent answer for that song, and the ranker never gets asked
            # again. Measured on acdcVEVO, whose recent uploads are mostly
            # live: "Let There Be Rock (Live Stuttgart 2000)", 658s.
            # Reuses the ranker's own classifier rather than a second pattern
            # that would drift away from it.
```

```
# (linha 562)
                    # The channel these came FROM — known for certain here,
                    # since it is this function's own argument. Recording it
                    # is what lets a later sweep find this artist again
                    # without paying a search to rediscover the channel.
```

### (módulo)

```
# (linha 578)
#: Quantos portões de atribuição correm ao mesmo tempo.
#:
#: DERIVADO DO PRAZO, não ajustado. A colheita vive no refil, cujo orçamento é
#: o timeout do cliente (15s). Medido no canal de `Bruno & Marrone`:
#:
#:     enumeração SEM portão   22 faixas em  2,1s
#:     enumeração COM portão   22 faixas em 15,9s   <- 87% do tempo é o portão
#:
#: 0,63s por faixa, em série. Com 8 em paralelo, 40 faixas custam ~5 rodadas de
#: portão (~3s) em vez de 25s — e é o que permite `_HARVEST_TRACKS_PER_CHANNEL`
#: deixar de ser 5.
#:
#: ⚠️ O TETO EXISTE PARA NÃO TROCAR UM LIMITE POR OUTRO: sem ele, 50 faixas
#: disparariam 50 chamadas simultâneas ao Last.fm e o 429 voltaria como
#: "artista não canta esta faixa" — uma REJEIÇÃO, gravada num índice sem TTL.
#: Este projeto já registrou um 429 lido como resposta limpa.
```

### _julgadas

```
# (linha 600)
    """As candidatas que o portão de atribuição aprova, julgadas EM PARALELO.

    POR QUE ISTO EXISTE, e é o gargalo que segurava o banco inteiro
    ==============================================================
    O portão era chamado dentro do laço de enumeração, uma faixa por vez.
    Medido, e é estrutural — não uma observação de latência de laptop:

        enumeração SEM portão   22 faixas em  2,1s
        enumeração COM portão   22 faixas em 15,9s

    **87% do tempo era o portão, em série.** E como a colheita roda no refil,
    cujo prazo é o timeout do cliente (15s), a única alavanca disponível era
    reduzir `max_tracks` — que foi de 50 para 5 exatamente por isso.

    O EFEITO COMPOSTO ERA O BANCO PARADO. `plan_for` dimensiona a busca
    subtraindo o que a colheita cobre, e assume `TRACKS_PER_HARVEST = 40`:

        o plano pede    4 canais x 40 =  160 faixas
        o código dava   1 canal  x  5 =    5 faixas      <- 32x menos

    Então o plano concluía que 1 busca bastava para um gap de 150, e o pool de
    `sertanejo` ficava em 64 faixas contra as 200 do alvo. Não era a fórmula:
    era a promessa que o executor não cumpria.

    ⚠️ E CORRIGIR A CONSTANTE PARA 5 SERIA O CONSERTO ERRADO — medido: o plano
    passaria a pedir 4 buscas por rodada, 24 por escuta, e a cota de 100
    chamadas/dia daria **4 escutas por dia no produto inteiro**. A colheita tem
    de ficar rápida, não a fórmula ficar pessimista.

    ⚠️ O CANAL É RESOLVIDO ANTES, e em série DE PROPÓSITO. `_artista_do_canal`
    guarda a resposta por canal — uma pergunta que vale para as ~50 faixas
    dele. Disparar tudo junto faria N chamadas idênticas antes de a primeira
    povoar o cache, trocando o gargalo de tempo por um de custo.

    ⚠️ ABSTENÇÃO NÃO É REJEIÇÃO. Uma exceção no portão (provedor fora, 429)
    descarta aquela faixa e nunca vira uma linha errada: o índice não tem TTL,
    então uma atribuição errada é permanente para todo mundo.
    """
```

```
# (linha 643)
    # UMA VEZ, ANTES DO PARALELO — ver o docstring.
    #
    # ⚠️ SÓ O CACHE DO CANAL, NUNCA O PORTÃO. `_artista_do_canal` faz DUAS
    # coisas — resolve o nome do canal (cacheado, uma vez) e pergunta ao
    # Last.fm se esse artista canta a faixa (por faixa, sem cache). Aquecer
    # chamando a função inteira rodava o PORTÃO uma vez a mais para a primeira
    # candidata, e `test_the_soundalike_band_is_refused` pegou o efeito: a
    # banda impostora passava.
    #
    # ⚠️ E NUNCA LEVANTA: o aquecimento é uma OTIMIZAÇÃO. Deixá-lo propagar
    # fazia um provedor fora do ar derrubar a colheita inteira em vez de
    # descartar as faixas uma a uma — cota de enumeração gasta, zero linhas.
```

### _julga

```
# (linha 672)
                # DOES THIS ARTIST PERFORM THIS SONG? Deliberately not "who is
                # most famous for this title" (`canonical_artist`) — that is a
                # global popularity contest, and Last.fm's counts measure who
                # SCROBBLES, not who listens. Measured: it rejects Marília
                # Mendonça, Ana Vilela, Caetano Veloso and Arijit Singh, and
                # hands "Idol" to BTS over YOASOBI. A gate that refuses Brazil
                # and India is not a quality gate.
```

```
# (linha 681)
                    # ⚠️ O SEPARADOR DO TÍTULO NÃO É UNIVERSAL, e o portão
                    # depende de conseguir separar "<artista> - <música>".
                    # MEDIDO: `performs_track('石原裕次郎','面影')` devolve
                    # True — o artista canta a faixa — e o portão rejeitava,
                    # porque `石原裕次郎「面影」` não usa espaço nem hífen.
                    # `banked=0` num canal inteiro.
                    #
                    # ⚠️ E NÃO É SÓ JAPONÊS: 72 linhas do índice usam 「」／·,
                    # incluindo `Legião Urbana · Eduardo e Mônica`, o formato
                    # dos uploads auto-gerados em qualquer idioma.
                    #
                    # Uma regex nova seria a QUARTA regra de string aqui —
                    # este portão já foi consertado uma vez para
                    # `IveteSangalo` e o docstring registra que separar
                    # maiúsculas seria overfit. `nome_real` responde por
                    # SIGNIFICADO e acerta os seis casos medidos, inclusive
                    # `Blue Öyster Cult - (Don't Fear) The Reaper`, onde o
                    # parêntese é parte do nome.
```

```
# (linha 706)
                # Prefer the canonical spelling when it names the same artist,
                # so the index stores "AC/DC" rather than a de-branded channel
                # name ("acdcVEVO" → "acdc"). A DIFFERENT name means this
                # artist is not the famous one for the title — legitimate for
                # the long tail — so the claim stands.
```

### (módulo)

```
# (linha 725)
#: O artista já resolvido de cada canal, por processo.
#:
#: O canal é UM por colheita e vale para as ~50 faixas dele — resolver por
#: faixa seria cinquenta chamadas onde basta uma.
```

### _artista_pelo_modelo

```
# (linha 733)
    """O artista, lido do upload pelo modelo, e CONFIRMADO pela fonte.

    ⚠️ O MODELO PROPÕE, O LAST.FM CONFIRMA. Ele lê o título como um catálogo o
    escreveria, mas erra o que só o catálogo sabe — devolveu "Victor Leo" onde
    o certo é "Victor & Leo". Aceitar sem confirmar traria de volta o problema
    que este portão existe para impedir.

    Nunca levanta: sem modelo ou sem confirmação, devolve `None` e a faixa é
    rejeitada como antes.
    """
```

```
# (linha 752)
    # ⚠️ O NOME LIDO TEM DE SER O DO CANAL, e esta linha é a que separa um
    # separador desconhecido de uma banda cover. "The Rock Heroes - Topic"
    # sobe "Paint It Black", o modelo lê o título corretamente e o Last.fm
    # confirma que os Rolling Stones a tocam — e a faixa entraria no índice
    # dizendo que The Rock Heroes a gravou. O portão existe exatamente para
    # impedir isso; o modelo só pode DESTRAVAR o nome que o canal já afirma.
```

### _artista_do_canal

```
# (linha 769)
    """O artista deste canal, ou `None` se ele não canta esta faixa.

    O DEFEITO, medido no log de produção:

        harvest_rejected_attribution  claimed='IveteSangalo'  title='Dunas'

    São músicas da Ivete Sangalo, no canal da Ivete Sangalo. O portão pergunta
    ao Last.fm "este artista canta esta faixa?" com o nome do CANAL, e o YouTube
    escreve canal colado:

        performs_track('IveteSangalo',  'Dunas')  ->  False
        performs_track('Ivete Sangalo', 'Dunas')  ->  True

    Um espaço separava a colheita de funcionar — e a colheita é a fonte barata
    de catálogo novo (2 unidades por canal contra 100 por busca). Medido:
    `banked=0` em 5 de 6 canais, e o pool de `sertanejo` parado em 36 faixas
    contra 200 do forró.

    ⚠️ NÃO É UM CASO BRASILEIRO, é o que a grafia de canal faz. Quatro de seis
    canais oficiais reprovados: `IveteSangalo`, `ClaraNunes`, `LuizGonzaga`,
    `BezerraDaSilva`. Os dois que passam (`michaeljacksonVEVO`, `AnittaVEVO`)
    têm o sufixo que `strip_channel_branding` já remove — a diferença é a
    marca, não o idioma.

    ⚠️ SEPARAR MAIÚSCULAS SERIA O OVERFIT. Uma regra `[a-z][A-Z]` conserta
    `IveteSangalo` e não conserta `claradobrasil`, `jetaudioandvideo` nem
    `tony713elo` — todos medidos em pools reais — e quebra `MobyDick00001`,
    `OzWho` e `PolloRock`. "Que artista é este canal?" é uma pergunta de
    SIGNIFICADO, e `artist_of_upload` já a responde: acerta os quatro.

    ⚠️ O PORTÃO CONTINUA VALENDO. Resolver o nome não é passe livre — o
    Last.fm ainda tem de confirmar que esse artista canta esta faixa. É o que
    barra `Canal Recordando` e `Biscoito Fino`, acervos com centenas de
    intérpretes.

    ABSTENÇÃO MANTÉM O CANAL: sem resolvedor, o portão decide com o nome do
    canal exatamente como decidia antes.
    """
```

### harvest_and_bank

```
# (linha 831)
    """Colhe um canal e grava o que ele rende. Devolve quantas faixas entraram.

    EXTRAÍDA DE `radio._harvest_one`, e não copiada, porque o corpo dela tem um
    passo que não é óbvio e é obrigatório: `remember_attribution`. O caminho de
    leitura da busca deriva suas chaves de `cached_canonical_artist` — que é
    só-cache, por ficar no caminho de custo zero — então **uma música que
    ninguém nunca atribuiu não gera chave e a busca nunca pede a linha**.

    Medido antes disso existir: 14 linhas escritas para Marília Mendonça, e
    "cuida bem dela" continuou pagando uma busca de 100 unidades. Uma segunda
    cópia desta função que esquecesse essa chamada escreveria milhares de
    linhas invisíveis e pareceria um sucesso.

    NUNCA LEVANTA. É trabalho de fundo; uma falha custa um canal, não a
    requisição de alguém.
    """
```

```
# (linha 855)
        # ⚠️ COLHE LARGO E GUARDA O QUE PRESTA. A enumeração é barata (1 unidade
        # por 50 ids, do pool de 10.000 que a busca nunca toca), então o custo
        # de olhar mais uploads é irrisório — o que era caro é GRAVAR os 200 em
        # ordem cronológica, porque é o índice que a estação lê depois.
```

```
# (linha 872)
        # DEVOLVE A RECLAMAÇÃO. Manter depois de render zero aposentaria o
        # canal PERMANENTEMENTE — a linha não tem TTL. E render zero não é raro
        # nem definitivo: um canal cujos uploads recentes são posts sociais
        # rende zero hoje e pode render trinta no mês que vem.
```

```
# (linha 879)
    # CONCORRENTE, E O NÚMERO VEM DE UMA MEDIÇÃO.
    #
    # Uma faixa custa ~1,5s de `upsert` (leitura-modificação-escrita com
    # repetição) mais ~0,7s de `remember_attribution` (que escreve cinco
    # chaves). Em série, as 108 faixas de um canal grande levam ~237 segundos —
    # sozinhas já perto do teto de 300s do Lambda, antes mesmo de colher.
    #
    # Doze de cada vez porque cada faixa é uma chave DIFERENTE: não há
    # contenção entre elas, e o limite existe só para não abrir uma conexão por
    # faixa. `_HARVEST_SEMAPHORE` em `radio.py` usa a mesma disciplina para
    # limitar canais concorrentes.
```

### _bank_one

```
# (linha 896)
        # ⚠️ A CHAVE DEGENERADA — `artista|artista` — E POR QUE O PORTÃO NÃO É
        # COMPARAÇÃO DE STRING.
        #
        # Quando o título do upload É o nome do artista, `clean_title` subtrai o
        # artista e sobra o artista: a chave vira `s1|x|x`, e TODA faixa daquele
        # canal empilha na mesma linha. MEDIDO no índice vivo: 323 linhas assim,
        # 2.419 candidatos presos dentro, e a cunhagem continua — 13 linhas novas
        # nos últimos 7 dias, todas reproduzíveis a partir da própria faixa.
        #
        # ⚠️ RECUSAR POR `title_key == artist_key` APAGARIA CATÁLOGO REAL. Medido:
        # `Back in Black` (o canal é "Back in Black - Topic") e `Radiohead —
        # Radiohead` produzem exatamente a mesma forma de chave que o lixo, e
        # `test_song_key.py` já prende que a homônima DEVE ganhar chave.
        #
        # Então quem decide é a mesma pergunta que o portão deste arquivo já faz
        # — "este artista TOCA esta faixa?" (`_julgadas`/`performs_track`), que é
        # existência e não popularidade. O Last.fm confirma AC/DC em "Back in
        # Black" e não confirma "Filadelfia Roots". Custa ZERO cota de YouTube, e
        # só é perguntado no caso degenerado: 13 vezes por semana, não por faixa.
```


---

## `home/ordenacao.py`

### (módulo)

```
# (linha 1)
"""Em que ORDEM as músicas tocam — e quais das candidatas chegam à fila.

⚠️ A PERGUNTA É UMA SÓ, e é o critério que fez este arquivo existir: pontuar a
fama, criar as bandas, rodar por artista, espalhar as repetições e cortar o que
o ouvinte acabou de escutar. Quem DESCOBRE as faixas é `discovery/`; quem MONTA
e espaça a fila é `home/fila.py`; quem orquestra o lote inteiro é `home/radio.py`.

⚠️ AUTOCONTIDO POR MEDIÇÃO, não por intenção. Antes de cortar, a varredura por
`symtable` disse: destas dez funções, ZERO precisa de qualquer função de
`radio.py` em tempo de execução. O que elas usam são os módulos de `discovery/`
(a camada de baixo), `home/fila.py` e a biblioteca padrão. `radio` importa os
nomes de volta — direção legal, sem ciclo.

⚠️ `_ordered` NÃO VEIO JUNTO, e a razão é comportamento, não preguiça. Ela
termina em `return await _completa_a_fila(...)` — uma cauda que PARECE livre
para mover, e não é: `_do_pool_guardado` faz 56 linhas depois dela, e a
primeira é a escrita do pool cross-user, cujo comentário registra o incidente
de quando rodava cedo demais (MEDIDO em 7 dias: 51 contra ZERO, custando The
Cure em `new wave` e Evidências em `sertanejo`). `_completa_a_fila` chama
`_from_fanout`, que alimenta `b.shareable`; içar a chamada faria o `save` rodar
antes dessa contribuição. Quem decide se uma cauda é livre é o que o CHAMADOR
faz depois.

⚠️ E OS DOIS ALIASES DE IDENTIDADE VÊM JUNTO COMO ALIASES. Ver o comentário
deles: existem porque `station_pool` (L0) precisa das duas perguntas e importar
`radio` de lá violaria as camadas.
"""
```

### _rng_da_ordenacao

```
# (linha 60)
    """O acaso que decide DENTRO da banda de qualidade.

    ⚠️ DEVOLVE `None` DE PROPÓSITO, e a decisão custou três tentativas erradas.

    O plano pede quatro camadas de aleatoriedade e atribui a derivação por
    `(user_sub, seed, dia)` à camada 1 — a JANELA DE ARTISTAS, onde ela separa
    dois ouvintes e sobrevive aos refis. A camada 4 pede outra coisa: "`rng`
    semeado em `round_robin_by_key`", cujo papel é decidir qual grupo abre a
    fila e qual faixa sai de cada grupo.

    Semear ISSO por ouvinte parece simétrico e destrói o requisito principal:
    o mesmo ouvinte, no mesmo dia, pedindo "rock clássico" duas vezes recebe a
    MESMA fila para sempre — o oposto de "dois cliques têm de diferir".
    `test_the_same_seed_twice_does_not_give_the_same_order` prende exatamente
    isso, com doze chamadas do mesmo usuário, e o docstring da classe explica
    por quê: "a qualidade decide QUAL banda, o acaso decide dentro dela".

    Tentei um `nonce` derivado de `page` + tamanho do histórico. Não serve: nos
    cinco pontos de partida do app `page` é 0, e um segundo clique imediato tem
    o mesmo histórico — o nonce fica constante e a fila congela de novo.

    E a reprodutibilidade que importa não se perde: um lote é investigável pelo
    POOL que o gerou, que é persistido, e pelas SEMENTES, que são derivadas e
    logadas. O que varia aqui é a ordem dentro de um empate de qualidade —
    justamente o que não muda a resposta, só a apresentação.
    """
```

### _ranked

```
# (linha 97)
    """Score the pool, ask the model about the best of it, then band it.

    THE KARAOKE IDLE PLAYLIST'S SHAPE, reused: score every candidate, judge a
    shortlist with ONE batched model call, re-rank, then band so quality leads
    and chance decides within a band (`jukebox.build_pool`, `:378-512`). Music
    ranked by nothing before this — `find_all`'s own order, and then a binary
    keep/demote partition that never compared a fan-out track to a catalogue
    one.

    WHY A MODEL AND NOT A RULE. Measured live on a station seeded "Queen", the
    batch contained "Top 10 Famous Songs by Queen", "Freddie Mercury's Most
    Iconic Interview Moments" and "Queen - Bohemian Rhapsody [Tradução/Letra]".
    No structural signal sees those: they are normal-length, not live, and
    genuinely about the artist. Only MEANING separates them from a record — and
    a keyword list is what this codebase deleted for being blind in two of
    eight locales (`classify.py`: "do not reintroduce a word list").

    OS SINAIS. A posição no pool, que é a confiança do próprio ranqueador, e
    quão reconhecida é a MÚSICA — os ouvintes dela, do banco. Sem medida a
    pontuação é NEUTRA, nunca zero: o provedor se cala mais justamente na
    música que este produto existe para alcançar.

    DEMOTES, NEVER DELETES, and BANDS rather than strictly sorts. A strict sort
    would serve the same tracks in the same order on every visit, which is the
    loop this exists to avoid.

    FAILS OPEN. A model outage costs ranking quality, never the music.
    """
```

```
# (linha 137)
    # ⚠️ O VEREDITO GUARDADO, LIDO UMA VEZ para o lote inteiro. Este é O
    # caminho quente — a fila que sai do pool guardado — e era exatamente ele
    # que servia no escuro: a fama era perguntada só na ESCRITA do pool, então
    # a leitura ordenava 71% de faixa funda sem saber disso.
```

```
# (linha 149)
        # O VEREDITO MANDA MAIS QUE O RANK onde os dois discordam: o rank vem
        # da contagem de ouvintes, que é ZERO justamente nos maiores sucessos
        # ("Fever" é a #1 de Peggy Lee e vale zero em `track.getInfo`). Ver
        # `_fame_score_of._com_veredito`, que aplica a MESMA correção no outro
        # caminho — uma régua, dois leitores. A audiência é zero em parte dos
        # maiores sucessos porque o provedor não reconhece a grafia do upload.
```

```
# (linha 163)
    # JUDGE THE WHOLE POOL, never a prefix of it.
    #
    # `limit * 3` was inherited from the jukebox, where it is right because the
    # rotation draws from the FRONT of a ranked list. Here the batch is drawn
    # from the whole pool after banding, so anything past the shortlist reaches
    # a listener unjudged. Measured on a live "Guns N' Roses" station: pool 84,
    # judged 24 (29%), and "Top 10 Best Guns N' Roses Songs" — sitting past
    # index 24 — played.
    #
    # This then said "`_MAX_BATCH` is what one call holds" and sliced to it,
    # which reintroduced the same bug at a higher bound. `not_the_record_indexes`
    # now CHUNKS internally, so handing it the whole pool judges the whole pool
    # for the same total tokens. Nothing here should know the batch size.
    # THE POOL SAVE ALREADY JUDGED THESE. `station_pool.save` runs first on the
    # fan-out path and judges the same titles, so re-asking here would be two
    # model calls for one answer. When it ran, its verdicts are authoritative
    # and this call is skipped entirely; when it did not (a genre station whose
    # tracks were all excluded, a failed write), we ask as before.
```

```
# (linha 182)
        # The save judged `shareable`, which is the fan-out's tracks. Catalogue
        # rows reach `b.pool` WITHOUT ever entering `shareable` (writing them to
        # the cross-user pool would publish a single-artist station), so on an
        # artist station they would arrive here unjudged. Judge exactly that
        # remainder — usually a handful of rows, often none, never the whole
        # pool a second time.
```

```
# (linha 219)
    # ⚠️ QUAIS, E NÃO SÓ QUANTAS. `demoted=3` não diz nada sobre o veredito do
    # modelo — e o modo de falha de uma estação ruim é justamente um juiz que
    # responde ERRADO, que hoje é indistinguível de um que acerta. Um modelo
    # que rebaixa "Cartola / O Sol Nascerá" e outro que rebaixa três covers
    # produzem o MESMO log.
    #
    # Amostra curta e agregado completo: `demoted` continua sendo a contagem
    # inteira; `rebaixadas` é só o suficiente para reconhecer o padrão.
```

### _quantas_famosas

```
# (linha 244)
    """Quantas destas o banco SABE que são famosas.

    ⚠️ NÃO É `len(servidas)`, e a troca custou a regra inteira: enquanto a
    decisão recebia o tamanho da fila, uma fila de 20 faixas desconhecidas
    reportava "20 famosas" e nunca pedia colheita. A regra do produto —
    "quando o banco não tem famoso suficiente, deixe as vagas para a
    colheita" — jamais executou, em nenhum caminho.

    Este arquivo já registra a mesma troca duas vezes (`_seeds_do_gap` e
    `plan_for` avisam que alguém usou tamanho de pool no lugar de cobertura).
    Foi a terceira.

    ⚠️ ABSTENÇÃO NÃO CONTA COMO FAMOSA NEM COMO FUNDA — ela só não soma. Uma
    fila de enka com 19 abstenções dá zero, pede colheita, e sem cota serve as
    20 assim mesmo. O número só decide se vale ESPERAR; nunca remove faixa.
    """
```

### _banda_da_fama

```
# (linha 272)
    """A banda que `_spaced` ordena: o VEREDITO manda, o score desempata.

    ⚠️ A FAMA É O DEGRAU DE FORA, e era aqui que ela se perdia. `_spaced`
    ordena grupos por `band_of(score)`, e o score trazia o veredito como uma
    parcela de 0,5 somada a audiência e POSIÇÃO no pool — depois colapsada em
    5 bandas. Uma `famosa` e uma `funda` caíam na MESMA banda com frequência,
    e o sorteio decidia.

    MEDIDO no funil, quantas famosas sobrevivem a cada degrau:

        forró   pool 21 -> dedupe 19 -> sorteio 14 -> _spaced  8
        samba   pool 43 -> dedupe 43 -> sorteio 34 -> _spaced 18

    `_spaced` cortava metade das famosas porque o rodízio dá vez a cada
    artista novo: um desconhecido com uma faixa ganhava da segunda famosa de
    um artista já colocado.

    Agora a banda é `(tier do veredito, banda do score)` achatada num número:
    toda `famosa` vem antes de toda abstenção, que vem antes de toda `funda`.
    Dentro de cada tier o comportamento é o de antes — banda por qualidade e
    sorteio no empate, que é o que mantém a variedade entre duas visitas.

    ⚠️ ABSTENÇÃO FICA NO MEIO, NUNCA JUNTO DA FUNDA. "Não sei" não é "não é
    famosa": é o estado normal de enka, qawwali e fado enquanto a varredura
    não chegou neles, e rebaixá-las ao fundo apagaria essas cenas da fila.
    """
```

### _degrau_do_rank

```
# (linha 308)
        """Quão perto do topo do PRÓPRIO artista, em três degraus.

        ⚠️ AQUI, E NÃO NO SCORE — e a diferença é aritmética, não estilo. O
        score satura: `fama_da_musica` já dá 1.0 para audiência alta, o
        veredito soma +0.5, e `band_of` CLAMPA em 1.0. MEDIDO no pool vivo de
        `classic rock`: 99 das 168 faixas caíam na mesma banda do topo, com e
        sem o rank — idêntico, porque ele era esmagado antes de chegar aqui.

        Na banda do topo conviviam 16 faixas de cauda:

            Day Tripper (2023 Mix)      53ª dos Beatles
            Somebody To Love            13ª do Queen
            Have a Cigar                13ª do Pink Floyd
            Free Fallin'                 7ª de Tom Petty

        A composição por INTEIROS não satura: o degrau multiplica antes de
        somar, como o `tier` já faz.

        ⚠️ TRÊS DEGRAUS, E A REGRA DO FUNDADOR É A CALIBRAÇÃO: *"o normal é 1
        ou 2 músicas famosas por artista, mais que isso é quase impossível"*.
        Rank 0-1 é o que ele chama de famosa; o resto do catálogo desce.

        ⚠️ E A ABSTENÇÃO FICA NO MEIO, nunca no fundo. Sem rank (`None`) o
        Last.fm não cataloga o artista — é o caso de Amália Rodrigues, Nusrat e
        Genival Lacerda. Rebaixá-las apagaria essas cenas da fila; elas
        empatam com a segunda faixa de quem tem tabela, que é o honesto.
        """
```

```
# (linha 343)
        # ⚠️ CONHECER NUNCA PODE SER PIOR QUE NÃO SABER, e era — MEDIDO.
        #
        # A cauda conhecida (rank 2+) devolvia 0, o MESMO degrau de
        # `MISSING_FROM_TABLE`, enquanto `None` devolvia 1. Então saber que a
        # faixa é a 3ª do próprio artista a punha ABAIXO de uma faixa sobre a
        # qual nada se sabe:
        #
        #     rank 0-1   banda 27      SEM rank   banda 17
        #     rank 2-9   banda  7      MISSING    banda  7
        #
        # No índice vivo isso atinge 2.602 linhas — 1.412 com veredito `funda`,
        # 718 `famosa`, 472 abstenção — e o topo delas não é marginal:
        # "About a Girl" (3ª do Nirvana, 2,66M ouvintes), "Let Down" (3ª do
        # Radiohead, 2,63M), "Helena" (2ª do My Chemical Romance, 2,00M).
        #
        # É o defeito que o docstring acima já proíbe em prosa — "a abstenção
        # fica no meio, nunca no fundo" — e que `track_quality` registra ter
        # consertado no SCORE para o C418: *"being KNOWN made a track rank worse
        # than being unknown"*. O degrau repetia o mesmo erro um nível acima.
        #
        # ⚠️ E A CALIBRAÇÃO DO FUNDADOR NÃO MUDA. Só rank 0-1 é "o que o mundo
        # canta" (degrau 2); a cauda continua FORA da banda do topo, porque
        # 1 ≠ 2. "Somebody To Love" (13ª), "Free Fallin'" (7ª) e "Day Tripper"
        # (53ª) seguem exatamente onde o docstring acima as pôs — fora do topo,
        # agora empatadas com a abstenção em vez de abaixo dela.
        #
        # Nenhum limiar novo: `HITS_ATE = 10` de `coverage` foi considerado e
        # RECUSADO — importar um teto de outra pergunta é o defeito "dois tetos,
        # duas razões" que este repositório já registra.
```

### _degrau_da_evidencia

```
# (linha 375)
        """O provedor mediu ZERO ouvinte para esta faixa?

        ⚠️ DOIS SILÊNCIOS DIFERENTES, e é a mesma distinção do rank. `None`
        significa que o Last.fm não cataloga a faixa — o caso normal de enka,
        qawwali e frevo — e fica NEUTRO. Zero significa que ele catalogou e
        respondeu que ninguém ouve, e isso é evidência.

        ⚠️ E PRECISA SER DEGRAU, NÃO SCORE. Corrigir só a raiz
        (`fama_da_musica`) é inerte aqui: o `+0.5` do veredito e o clamp de
        `band_of` saturam antes de a audiência pesar — MEDIDO, o topo de
        `forró`, `bossa nova` e `classic rock` não mexeu um envelope. É o mesmo
        achatamento que tornou o rank inerte quando o liguei ao score.

        MEDIDO com o degrau: `qawwali` topo 4 → 1 com zeros 3 → 0, `pagode`
        5 → 4 com zeros 1 → 0. Onde o pool inteiro é zero (`frevo`) nada muda —
        não há alternativa para promover, e rebaixar todos seria o mesmo que
        não rebaixar ninguém. Nunca piora: é ganho ou é inerte.

        ⚠️ NENHUMA CENA ESVAZIA. Contra-teste: `frevo` mantém 16 de 41 faixas
        com evidência, `enka` 25 de 57, `qawwali` 16 de 37, `maracatu` 36 de
        62, `chorinho` 11 de 14. O zero é minoria em toda cena medida.
        """
```

### _banda

```
# (linha 406)
        # ⚠️ A HIERARQUIA, de fora para dentro: o VEREDITO manda mais que a
        # posição no catálogo, que manda mais que ter evidência de audiência,
        # que manda mais que o score. Cada degrau multiplica o produto dos
        # internos, senão um degrau de fora empata com dois de dentro.
```

### ordena_a_fila

```
# (linha 425)
    """Uma lista de candidatas vira uma ESTAÇÃO: uma vaga por música, os três
    sinais de fama lidos uma vez, e o rodízio por artista sobre a banda.

    ⚠️ ESTA SEQUÊNCIA RODAVA EM DOIS LUGARES, IDÊNTICA. Provado por AST com os
    identificadores normalizados (`IDENTICOS: True`) — nove chamadas na mesma
    ordem, diferindo só na lista, no destino e na chave do log:

        _cached_fame_tables -> _uma_vaga_por_musica -> _sinais_da_fama
          -> _fame_score_of -> ordem_da_cena -> _spaced -> _com_reserva
          -> _banda_da_fama -> _rng_da_ordenacao

    `_completa_do_indice` (o índice completa a fila curta) e o degrau da busca
    extra em `_ordered` faziam exatamente isto, lado a lado, e `_ordered`
    trocava de conceito 18 vezes em 23 chamadas porque este bloco estava
    trançado com as outras decisões.

    ⚠️ DEVOLVE SEM TRUNCAR, e é de propósito. Quem chama corta em `limit` —
    assim a folga de `_com_reserva` chega intacta ao filtro de `exclude`, que é
    o que impede "35 candidatos viraram uma fila de 16".

    ⚠️ E OS EFEITOS COLATERAIS FICAM COM QUEM CHAMA. `b.funil.anota` e os dois
    `log.info` usam locais do chamador (`novas`, `antes_da_busca`) que não
    existem aqui; trazê-los para dentro exigiria parâmetros que só serviriam
    ao log.

    ⚠️ E `_publica_as_famosas` NÃO USA ESTA FUNÇÃO. Ela pontua com
    `_so_a_fama` — só o veredito, 0,29s medidos — porque publica dentro do
    prazo de 2,5s do `/play`. Trazê-la para cá acrescentaria
    `_cached_fame_tables` e a audiência ao caminho rápido, e
    `test_a_slow_refresh_cannot_delay_the_music` existe para impedir isso.
    """
```

```
# (linha 458)
    # ⚠️ UMA LEITURA POR SINAL, e antes eram DUAS em cada sítio. Os mesmos três
    # sinais alimentavam `_fame_score_of` e `_banda_da_fama` poucas linhas
    # abaixo, cada um com o seu próprio `await` sobre a MESMA lista — seis
    # BatchGets onde bastam três. Ver `_sinais_da_fama`.
```

```
# (linha 473)
        # ⚠️ O RANK E A EVIDÊNCIA CHEGAM À BANDA, e é aqui que decidem. Passá-los
        # só ao score não basta: `band_of` clampa em 1.0 e toda `famosa` de
        # audiência alta satura — MEDIDO, 99 das 168 faixas na mesma banda do
        # topo com e sem o rank, 16 delas cauda (rank 5 a 53).
```

### (módulo)

```
# (linha 482)
#: Quantos candidatos entram no sorteio, como múltiplo do pedido.
#:
#: ⚠️ ESTREITO ESCOLHE, LARGO NÃO — e o sentido é o INVERSO da intuição, que me
#: custou uma passagem errada. Sortear 100 candidatos de um lote de 103 não
#: escolhe nada: sobra o mesmo conjunto e a fila não muda. Quem cria variação é
#: o sorteio ser MENOR que o lote.
#:
#: ⚠️ E O TRADE-OFF NÃO É FAMA CONTRA ACASO, que era a leitura óbvia e errada.
#: Medido nos pools vivos, `fora-da-tabela = 0` em TODA largura: nenhuma
#: escolha admite faixa não-famosa, porque o passo 16 do plano já limpou a
#: ENTRADA. O que a largura decide é QUÃO FUNDO na tabela do próprio artista a
#: fila vai:
#:
#:     largura   forró            samba
#:       1.0x    79% | rank 97    74% | rank 24
#:       1.5x    76% | rank 23    66% | rank 19     <- aqui
#:       2.0x    65% | rank  8    60% | rank  3
#:       5.0x     9% | rank  0    12% | rank  1
#:
#: A 5× a fila é sempre os primeiros hits — 9% de variação, a estação congelada.
#: A 1× ela desce ao rank 97 sem ganhar variação que importe. 1,5 entrega os
#: >70% do plano com o rank mediano no MEIO da tabela, que é repertório: é onde
#: vivem `Simone / Tô Voltando` (55) e `Marcelo D2 / Desabafo` (9), faixas que a
#: ordenação escondia para sempre.
#:
#: ⚠️ E O TETO REAL É O LOTE, nunca esta constante. Medido: `sertanejo` tem 31
#: candidatos e `classic rock` tem 28 — com tão pouco material a variação fica
#: em 10-26% em qualquer largura. Isso está CERTO e é escassez de BANCO, que a
#: colheita resolve; nenhum número aqui inventa catálogo que não existe.
```

### _quem_toca_hoje

```
# (linha 518)
    #: Quantos candidatos admitir. `None` = a largura padrão (`_RESERVA`).
    #:
    #: ⚠️ SÓ-POR-PALAVRA-CHAVE E NO FIM, e as duas coisas são obrigatórias:
    #: `rng` é passado POSICIONALMENTE em teste
    #: (`_quem_toca_hoje(lote, 20, random.Random(7))`) e `why_station`
    #: substitui esta função por uma lambda de DOIS argumentos. Inserir o
    #: parâmetro antes, ou sem `*`, quebraria as duas.
    #:
    #: ⚠️ O DEFAULT PRESERVA O COMPORTAMENTO DE HOJE, byte a byte, e a largura
    #: derivada é decisão do CHAMADOR — este parâmetro é só a costura.
    #:
    #: ⚠️ E DERIVAR A LARGURA DA OFERTA DE FAMOSAS JÁ FOI MEDIDO E RECUSADO:
    #: entrega 20/20 de fama no forró e derruba os artistas alcançados em 20
    #: visitas de 108 para 32 — a estação passa a repetir as mesmas famosas.
    #: A alavanca certa é o `plan_for`, que decide quanto YouTube usar.
```

```
# (linha 535)
    """Sorteia QUEM concorre às vagas. A ordenação depois decide a ordem.

    O DEFEITO QUE ISTO CONSERTA, e ele é de FORMA, não de calibragem
    =================================================================
    A randomicidade é uma das cinco asserções do plano — "dois cliques diferem
    em >70% das faixas" — e media 0-15%. A causa não era o embaralhamento estar
    desligado; ele roda. É que `round_robin_by_key` ORDENA os artistas pelo seu
    melhor score e o `[:limit]` corta o topo, então **quem está bem ranqueado
    entra sempre**. Medido no pool vivo de `forró`:

        67 artistas no lote | 20 na fila | 15 GARANTIDOS pela banda
                            -> 5 vagas em disputa = no máximo 25% de variação

    ⚠️ E AS BANDAS NÃO CONSERTAM ISSO — medi as duas hipóteses antes de
    escolher, e a intuição estava invertida:

        bandas      2     3     5     8    12    20
        forró      40%    8%    8%    0%    2%    2%

    Mais bandas é PIOR: mais bandas são menos empates, e sem empate a ordem é
    total. Nem o melhor caso (2 bandas, 40%) chega aos 70% — nenhuma calibragem
    de `_BANDS` resolve, porque o problema é ordenar-e-cortar.

    A INVERSÃO
    ==========
    Hoje: ordena os 103 candidatos por qualidade, serve os 20 primeiros.
    Aqui: sorteia 100 dos 103, e ordena por qualidade os sorteados.

    A qualidade continua mandando na ORDEM — o sorteio não deixa faixa ruim
    passar na frente de faixa boa, porque `round_robin_by_key` roda depois,
    intacto, com o mesmo `score_of`. O que muda é que "as 15 melhores" deixam de
    ser as mesmas 15 todo dia.

    ⚠️ E A FAMA NÃO É O PREÇO DISTO, que era a leitura óbvia e errada. Medido
    nos pools vivos, em TODA largura testada: **`fora-da-tabela = 0`**. Nenhum
    sorteio admite faixa não-famosa, porque o passo 16 do plano já limpou a
    ENTRADA — não há não-famoso no lote para o acaso encontrar.

        pedido    largura 1,5x     o que muda
        forró     76% | rank 23    a fila deixa de ser só os 7 primeiros hits
        samba     66% | rank 19    e passa a alcançar o MEIO da tabela

    O que a ordenação escondia não era lixo: `Simone / Tô Voltando` (rank 55),
    `Marcelo D2 / Desabafo` (9), `Jorge Ben Jr / Take It Easy My Brother
    Charlie` (15) — repertório que o ouvinte nunca ouviria.

    ⚠️ MEDI A MÉTRICA ERRADA PRIMEIRO, e vale o registro: contei "quantas no
    top-50" e li uma queda de 20/20 para 7/20 como perda de fama. Não é — o
    plano pede que a faixa venha "do topo da tabela do PRÓPRIO artista", e a
    tabela tem 200. A métrica que responde isso é o VEREDICTO (está na tabela?),
    não um corte que eu inventei.

    ⚠️ POR QUE NÃO FILTRAR POR BANDA ANTES DE SORTEAR. Tentei, e é o overfit:
    "banda > 0" é um limiar sobre um score derivado, e um limiar precisa de
    recalibragem sempre que a tabela muda de tamanho — foi exatamente o defeito
    do `_FAME_SPAN`. O lote que chega aqui já passou pelo filtro de fama e pela
    dobra; sortear DENTRO dele não admite nada que aquelas regras rejeitaram.

    ⚠️ A MELHOR BANDA NÃO VAI A SORTEIO, e isto NÃO é exceção para agradar
    teste — é que um sorteio CEGO descarta evidência. Duas coisas chegam aqui
    por terem sido ESCOLHIDAS, não por acaso:

      * o VENCEDOR do fan-out — é o que `find_all` devolvendo `(winner,
        candidates)` significa;
      * o CATÁLOGO já bancado, grátis e verificado por artista.

    `TestTheSourcesAreBlendedNotConcatenated` pegou os dois sendo perdidos, de
    forma INTERMITENTE — que é exatamente como um defeito de amostragem se
    manifesta, e a razão de ele não aparecer numa execução só.

    ⚠️ E PROTEGER POR POSIÇÃO NÃO FUNCIONA, medido antes de escolher: o lote
    chega ao sorteio JÁ EMBARALHADO (`Deep Cut 1` antes de `Deep Cut 0`, o
    vencedor ora no índice 0, ora no 1, ora no 4). "As duas primeiras posições"
    protege posições arbitrárias, e o teste seguia vermelho em 2 de 6 execuções.

    O que identifica evidência é o SCORE, que o chamador já calculou — e
    colapsado à BANDA, que é a mesma unidade que a ordenação usa logo depois.
    Sem `score_of` o comportamento é o sorteio simples, que é o certo para o
    caminho do pool: lá o lote inteiro já passou pelo filtro de fama.

    ⚠️ CADA ARTISTA ENTRA COM UMA FAIXA, e isso não é uma preferência — é o que
    impede o sorteio de destruir a coisa que a ordenação depois faz.

    `round_robin_by_key` roda a seguir e é o que torna um lote uma ESTAÇÃO em
    vez de uma discografia; ele só pode espalhar entre os artistas que RECEBE.
    Um sorteio cego pode não trazer nenhum. Medido no caso extremo que
    `test_one_artist_does_not_take_the_whole_batch` guarda — 10 faixas do Queen
    e 2 do Bowie, pedindo 6:

        sorteia 9 de 12  ->  P(nenhum Bowie) = 4,5%

    Uma em vinte e duas estações do Queen vinha só de Queen. O teste é de 2024
    e estava certo; foi o sorteio, novo, que passou a poder violá-lo.

    ⚠️ E NÃO CUSTA A RANDOMICIDADE, medido nos pools vivos: `samba` tem 56
    artistas para 30 vagas de sorteio e `forró` 67 — a garantia já consome a
    largura inteira, então o resultado é o mesmo de antes. Onde ela age é
    justamente onde o lote é pequeno, que é onde perder um artista dói.

    ⚠️ NUNCA ENCURTA A FILA: com menos candidatos que a largura, devolve o lote
    inteiro. `random.sample` levantaria `ValueError` — e uma fila curta é o
    defeito que o fundador reportou ("a fila nunca deveria ser menos que 20").
    """
```

```
# (linha 645)
    # 1. UMA FAIXA POR ARTISTA — mas SÓ QUANDO OS ARTISTAS SÃO POUCOS.
    #
    # ⚠️ A DIVISÃO DE TRABALHO, e ela decide o desenho: `round_robin_by_key`
    # roda LOGO DEPOIS deste sorteio (`_spaced`, na linha seguinte dos dois
    # chamadores) e já é o mecanismo que dá uma vaga por artista. A variedade
    # tem um segundo guardião; a evidência do ranqueador NÃO tem nada que a
    # recupere depois.
    #
    # Então o sorteio protege a evidência, e deixa a variedade para o rodízio —
    # EXCETO quando o rodízio não teria material: com poucos artistas, perder
    # um no sorteio é perdê-lo de vez. Medido no caso que
    # `test_one_artist_does_not_take_the_whole_batch` guarda (10 Queen + 2
    # Bowie, pedindo 6): sortear 9 de 12 deixa 4,5% de chance de a estação sair
    # só com Queen.
    #
    # ⚠️ E GARANTIR SEMPRE FOI PIOR, medido: com 20 artistas de vizinhos contra
    # 3 faixas de catálogo do MESMO artista, a garantia dá 20 vagas aos
    # vizinhos e 1 ao catálogo — `test_the_catalogue_still_reaches_the_batch`
    # ficou vermelho na maioria das execuções. Poucos artistas é exatamente o
    # caso em que a garantia ajuda sem competir.
```

```
# (linha 675)
    # ⚠️ A EVIDÊNCIA ENTRA PRIMEIRO, e só quando é ESCASSA.
    #
    # Com muitos artistas os representantes sozinhos enchem a largura, e o
    # vencedor da busca — que pode não ser o primeiro do seu artista — ficaria
    # de fora; foi assim que `TestTheSourcesAreBlendedNotConcatenated` quebrou.
    #
    # ⚠️ A GUARDA É "SOBRA ESCOLHA?", e não um limiar arbitrário.
    #
    # A proteção só pode virar o defeito que conserta se ela cobrir TUDO: com
    # o lote inteiro na banda de topo, "proteger a banda" congela a fila. O que
    # importa não é a banda ser pequena — é sobrar candidato para o acaso.
    #
    # Um limiar inventado erra por um: `< quantos // 2` com `quantos=9` dá 4, e
    # o caso real do fan-out tem exatamente 4 faixas na banda de topo — a
    # evidência ficava desprotegida por uma unidade, e
    # `test_a_fan_out_winner_is_not_buried_by_the_catalogue` piscava vermelho.
```

```
# (linha 718)
    # ⚠️ SEM SEGUNDA PROTEÇÃO DE BANDA AQUI. Ela já correu na entrada, sobre o
    # lote INTEIRO, que é onde a evidência do ranqueador vive. Repetir sobre o
    # que sobrou protegia a SEGUNDA banda também — e um teste desta suíte pegou
    # o efeito: com 20 faixas na segunda banda e 26 vagas, as 20 passavam
    # inteiras em 40 de 40 sorteios, e o acaso perdia dois terços do material
    # que deveria escolher (medido no forró: 22% -> 6% de variação).
```

### _completa_repetindo

```
# (linha 732)
    """Completa a fila repetindo o MAIS ANTIGO, em vez de entregar fila curta.

    A REGRA É HIERÁRQUICA, e o código tratava as duas metades como uma só:

        1. nunca repetir dentro da MESMA fila          PROIBIÇÃO (absoluta)
        2. preferir o que o ouvinte não ouviu          PREFERÊNCIA (cede)
        3. faltando, repetir o MAIS ANTIGO primeiro    renovação decrescente

    Nas palavras do fundador: *"em 20 resultados (uma única playlist) repetição
    não pode acontecer, mas em várias pesquisas não tem problema — música boa a
    gente não se importa de escutar várias vezes em dias diferentes."*

    O QUE ISTO CONSERTA. `excluded` fundia a fila atual com 30 dias de histórico
    num `set` só, então a preferência ganhava força de proibição. A aritmética
    era inescapável — um pool serve `úteis` faixas e o ouvinte consome 20 por
    volta:

        forro          125 úteis  ->  6 voltas, depois SECA por 30 dias
        festa junina    74 úteis  ->  3 voltas
        classic rock   116 úteis  ->  5 voltas

    Medido: `forro [20, 20, 20, 20, 20, 1, 0]`.

    ⚠️ E FAZER O POOL CRESCER NÃO RESOLVE SOZINHO. Ele cresce (medido, 160 ->
    171), mas `_MAX_POOL` é 200 e dez voltas esgotam qualquer pool que caiba num
    item do DynamoDB. Para um pedido específico o universo de música FAMOSA é
    finito — chegar ao limite é normal; entregar fila curta é que não é.

    ⚠️ A ORDEM DA REPETIÇÃO É O QUE A TORNA INVISÍVEL. Repetir o que tocou há
    três semanas ninguém nota; repetir o que acabou de tocar soa como defeito.
    Por isso `ouvidas_recentes` chega do mais ANTIGO para o mais recente.
    """
```

```
# (linha 768)
    # A PROIBIÇÃO NUNCA CEDE: o que já está nesta fila não entra de novo, ainda
    # que isso signifique devolver menos de `limit`. Um pedido cujo universo
    # inteiro tem 5 faixas recebe 5 — repetir para "completar" seria o defeito
    # que a regra 1 existe para impedir.
    #
    # ⚠️ PELO `videoId`, NUNCA POR `id(env)`. A guarda era a identidade do
    # OBJETO Python, e duas linhas com o MESMO vídeo vindas de listas
    # diferentes são objetos distintos — passavam as duas. MEDIDO numa fila
    # real de `musica pra correr`:
    #
    #     yt-btPJPFnesV4  "Survivor - Eye Of The Tiger"   2x
    #     yt-khTFWdcBiOs  "Myke Towers - Hora Cero"       2x
    #
    # Não são versões diferentes da mesma música (que `_uma_vaga_por_musica`
    # trata): é a MESMA linha, duas vezes, na mesma fila de 20. O comentário
    # do laço final diz "já está deduplicado por id em `por_id`" e isso vale
    # só para `todas` — as que vieram em `disponiveis` são outros objetos.
```

```
# (linha 803)
    # ⚠️ E O QUE O OUVINTE NUNCA OUVIU TAMBÉM ENTRA — sem isto a rede de
    # segurança só protegia quem já tinha histórico.
    #
    # O laço acima percorre `ouvidas_recentes`, que é a ORDEM em que renovar
    # (mais antigo primeiro). Para um ouvinte NOVO essa lista é vazia, então
    # nada era acrescentado e a fila voltava vazia com o pool na mão. Medido:
    #
    #     7 guardadas, ouvinte com histórico -> 7
    #     7 guardadas, ouvinte NOVO          -> 0
    #
    # É o pior caso possível — a primeira estação que alguém abre. `todas` já
    # está deduplicado por id em `por_id`, e a proibição de repetir dentro da
    # mesma fila continua absoluta (`ja`).
```

### (módulo)

```
# (linha 824)
#: Quantas gravacoes DIFERENTES da mesma musica cabem numa fila.
#:
#: "duas gravacoes diferentes e repertorio, mantenha as duas, desde que sejam
#: famosas" — e a regra foi validada com DUAS. A fila real de `festa junina`
#: mostrou o que acontece sem teto:
#:
#:     espumas ao vento     Flavio Jose / Mariana Aydar / Fagner & Renato
#:     numa sala de reboco  Luiz Gonzaga & Dominguinhos / Dominguinhos & Quinteto
#:
#: Cada uma e um interprete diferente, entao a dobra por artista as aceita
#: corretamente. Mas o ouvinte nao ouve "tres interpretes" — ouve a mesma musica
#: tres vezes em vinte faixas.
#:
#: DOIS porque e o numero que o caso citado tem: "Pixinguinha e Jacob do
#: Bandolim tocando Ingenuo sao duas gravacoes historicas".
```

### _uma_vaga_por_musica

```
# (linha 845)
    """O lote sem a mesma música repetida em embalagens diferentes.

    A ORDEM É PRESERVADA e a PRIMEIRA ocorrência vence — o lote chega aqui já
    ranqueado, então a primeira é a melhor versão que o ranqueador achou.

    ⚠️ SÓ SE SOBRAR LOTE, exatamente como as duas linhas vizinhas fazem com as
    rebaixadas e com as sem público. Numa estação de catálogo raso, cinco
    embalagens podem ser tudo o que existe, e uma fila curta é pior que uma
    fila com uma repetição.
    """
```

```
# (linha 858)
    # DOIS NOMES, UMA PESSOA — e ela levava duas vagas.
    #
    # A dobra guarda um título por CHAVE DE ARTISTA, e `fagner` e
    # `raimundo fagner` são chaves diferentes. Visto na fila de `festa junina`:
    #
    #     canteiros   Raimundo Fagner
    #     canteiros   Fagner            <- a MESMA pessoa, a MESMA gravação
    #     canteiros   Canindé           <- essa é repertório, e fica
    #
    # O SINAL É O REPERTÓRIO, e não o nome: quando dois nomes são a mesma
    # pessoa, o Last.fm devolve a MESMA tabela de hits. Medido:
    #
    #     Fagner              vs Raimundo Fagner      100%
    #     Jackson Do Pandeiro vs Jackson do Pandeiro  100%
    #     Zeca                vs Zeca Pagodinho         7%
    #
    # ⚠️ A ÚLTIMA LINHA É O MOTIVO DE NÃO SER UMA REGRA DE NOME. `Zeca` está
    # contido em `Zeca Pagodinho` e é outro artista; um prefixo os fundiria e
    # apagaria um artista real da fila. É o mesmo erro que `_dono_da_gravacao`
    # documenta ter rejeitado — partir nomes quebra `Earth, Wind & Fire`.
    #
    # A tabela é uma medição independente (quem canta o quê), não um palpite
    # sobre grafia. Tabelas VAZIAS nunca fundem: duas ausências não provam
    # identidade, e `set() == set()` seria exatamente esse engano.
    # ⚠️ E O REPERTÓRIO PRECISA SER GRANDE PARA IDENTIFICAR ALGUÉM. Duas
    # tabelas de UMA música coincidem por acaso — Ivete e Silvanno Salles têm
    # ambos "Quando a Chuva Passar", e fundi-los apagaria uma gravação legítima.
    # Medido nos pools reais: as 8 colisões que existem são todas a mesma
    # pessoa, e todas têm de 156 a 186 faixas.
    #
    #     calcinha preta / banda calcinha preta      171
    #     fagner / raimundo fagner                   185
    #     elizete cardoso / elizeth cardoso          173
    #     jorge ben / jorge ben jor                  156
    #
    # Vinte é folgado abaixo disso e muito acima de uma coincidência.
```

```
# (linha 906)
            # CRÉDITO SEM TABELA — quase sempre uma colaboração, que o Last.fm
            # indexa por artista e não por encontro. O LOTE costuma saber quem
            # é: outra faixa trouxe o mesmo artista sozinho. Ver
            # `_dono_da_gravacao` para por que nenhum nome é partido aqui.
```

```
# (linha 930)
    # TUDO OU NADA ERA O DEFEITO, e ele explica as filas ruins desta sessão.
    #
    # A guarda dizia: se a dobra não produz `limit` faixas, devolva o pool
    # INTEIRO sem dobrar. A intenção era boa — "cinco embalagens podem ser tudo
    # o que existe, e uma fila curta é pior que uma com repetição" — mas o
    # remédio é desproporcional: basta faltar UMA faixa para todas as
    # duplicatas voltarem.
    #
    # Medido nos pools vivos, com 25 faixas na entrada: a guarda DISPARA em
    # `sertanejo`, `forro` e `samba`, e é por isso que o app mostrou seis
    # "Confidências" e sete "Não Aprendi a Dizer Adeus" enquanto a dobra,
    # testada isoladamente, fazia o trabalho certo.
    #
    # A regra proporcional dá o mesmo que a guarda queria — nunca entregar
    # menos que o pool tem — sem jogar fora o que já foi decidido: as faixas
    # dobradas voltam na ORDEM ORIGINAL, só as necessárias, e as melhores
    # primeiro (o lote chega ranqueado).
```

```
# (linha 950)
        # AS MENOS REPETIDAS PRIMEIRO. Repor na ordem do pool traz de volta as
        # seis embalagens do mesmo hit, que é o que a dobra acabou de recusar.
        # Ordenar pelo que já entrou faz a reposição preferir uma música nova a
        # uma sétima cópia — e só cai na cópia quando não há mais nada.
```

### (módulo)

```
# (linha 976)
# AS DUAS PERGUNTAS DE IDENTIDADE VIVEM EM `identity` (L0), nao aqui (L2).
# `station_pool` (L0) precisa das duas para nao gravar faixa que nao e hit
# do proprio artista, e importar `radio` de la violaria as camadas — o
# `test_module_layering` pegou exatamente isso. Sao identidade pura (qual
# musica esta contida neste titulo; de quem e esta gravacao), a mesma
# familia de `artist_of` e `clean_title`, que ja moram la.
```

```
# (linha 984)
#: Até que posição no catálogo do próprio artista uma música é "a que todo
#: mundo canta".
#:
#: ⚠️ A REGRA DO FUNDADOR É A CALIBRAÇÃO, não um número escolhido: *"o normal é
#: 1 ou 2 músicas famosas por artista, mais que isso é quase impossível"*. Ele
#: apontou "Hold the Line" (2ª do Toto, que só tem Africa) e "Mary Jane's Last
#: Dance" (21ª de Tom Petty) como não-famosas, e aceitou "Hey Jude" (2ª dos
#: Beatles).
#:
#: ⚠️ E NÃO SEPARA OS DOIS CASOS DE 2ª COLOCADA — é o limite conhecido desta
#: régua. Hey Jude e Hold the Line ocupam a mesma posição nos seus catálogos, e
#: nenhum dos dez sinais medidos nesta sessão (audiência, fração dentro do
#: artista, posição na cena, contagem acima de patamar, e cinco formulações do
#: juiz) separou os dois. O que esta régua resolve é a CAUDA: rank 7, 13, 21,
#: 53 sai da banda do topo.
```

```
# (linha 1000)
#: Quantos degraus o rank cria dentro de cada tier do veredito.
#:
#: Três: o topo do artista (0-1), o meio (abstenção — sem tabela, o provedor
#: não conhece o artista), e a cauda (resto da tabela, ou fora dela).
```

```
# (linha 1005)
#: Quantos degraus a EVIDÊNCIA DE AUDIÊNCIA cria dentro de cada degrau do rank.
#:
#: Dois, e só dois: o provedor mediu ZERO ouvinte (evidência de que ninguém
#: ouve), ou não mediu / mediu algum (tudo o mais). Não é uma escala — a escala
#: já está no score, via `fama_da_musica`. Aqui só se separa o fato de que a
#: fonte respondeu "nenhum".
```

### _das_famosas_do_banco

```
# (linha 1013)
    """As músicas que a flag já marcou como famosas, prontas para tocar.

    ⚠️ COMEÇA PELO QUE JÁ SE SABE BOM, em vez de descobrir e julgar depois. A
    cadeia inteira estava invertida: montava candidatos por outro critério e só
    então perguntava a fama, com 1.152 músicas famosas paradas no banco.

    ⚠️ E SÓ AS TOCÁVEIS. Uma faixa famosa sem vídeo no índice não vira fila —
    medido, 704 das 1.152 estão nesse estado. `song_store.get_many` resolve as
    duas coisas: confirma que existe vídeo e devolve o candidato.

    Devolve o mesmo `Yield` de `_from_banked_names`, para o chamador não
    precisar saber de onde veio.
    """
```

### _drop_unheard

```
# (linha 1052)
    """Tira do lote as faixas que NINGUÉM escuta. Zero unidades do YouTube.

    A REGRA É "só música famosa e de boa qualidade", e o caso que a violava
    era "Come On Summer (It's Party Time)" do Roger Taylor numa estação do
    Queen. Ele é integrante e o Last.fm o devolve como artista similar — isso
    está certo. A faixa é que tem ZERO ouvintes.

    ⚠️ O SINAL É OUVINTES, NUNCA "está na tabela de top tracks", e a diferença
    é a distância entre um filtro e um desastre. Medido: 15 das 17 faixas de
    uma fila do Queen caem como `MISSING_FROM_TABLE`, porque o `clean_title`
    dos dois lados não casa — Bohemian Rhapsody, Radio Ga Ga, A Kind of Magic
    e Under Pressure inclusive. Filtrar por isso apagaria o Queen inteiro. Por
    OUVINTES a separação é limpa e sem zona cinzenta:

        Bohemian Rhapsody   2.293.890      Let Me Entertain You  116.082
        Under Pressure      1.090.920      Father To Son          88.219
        Radio Ga Ga           711.399      Come On Summer              0

    CORTA MESMO DEIXANDO A FILA CURTA, e é aqui que ele difere do descarte das
    rebaixadas logo acima dele. Uma faixa rebaixada ainda é a música pedida,
    só numa versão pior; zero ouvintes não é versão pior, é faixa que ninguém
    escuta. A regra do produto é "sempre 20, e se não há 20 BOAS, procure
    mais" — quem completa é o refil do cliente, com outra rodada de fan-out.
    Aceitar lixo aqui tiraria dele a razão de rodar.

    ⚠️ APLICADO NOS DOIS RETORNOS. A primeira versão vivia só no fim de
    `build_radio_batch`, e o caminho do pool em cache retorna ~250 linhas
    antes — então numa estação já gravada, que é o caso comum, ele nunca
    rodava. É a mesma armadilha que `_POOL_VERSION` documenta: "um pool em
    cache é retornado ANTES do ranqueamento".

    Nunca levanta: uma dica indisponível não pode custar a estação.
    """
```

```
# (linha 1098)
    # ⚠️ O ARTISTA É O CONTEXTO, e sem ele este filtro PENALIZA MÚSICA NÃO
    # ANGLÓFONA — o oposto do que o produto quer.
    #
    # A base do Last.fm é majoritariamente anglófona, então "zero ouvintes"
    # significa duas coisas muito diferentes conforme quem canta. Medido:
    #
    #     Queen / Bohemian Rhapsody ........  2.293.890
    #     Jorge & Mateus / Logo Eu .........    168.161
    #     Marília Mendonça / Infiel ........     11.615
    #     Marília Mendonça / Fuscão Preto ..         27
    #
    # Marília Mendonça é uma das maiores artistas do Brasil e o Last.fm
    # praticamente não a conhece. Um piso absoluto de ouvintes tirava 8 das 20
    # faixas de uma estação de sertanejo, "Fuscão Preto" e "Infiel" entre
    # elas — sucessos enormes.
    #
    # A REGRA: a faixa sai quando o artista TEM tabela de top-tracks, ela não
    # está nessa tabela, E ninguém a escuta. Os três juntos, e cada um está
    # ali por um motivo:
    #
    #   tem tabela      o Last.fm conhece o artista, então o silêncio sobre a
    #                   FAIXA é informação e não ignorância
    #   fora da tabela  não é uma das principais dele
    #   zero ouvintes   e ninguém a escuta mesmo assim
    #
    # Verificado nos seis casos que importam:
    #
    #     Roger Taylor / Come On Summer ....  fora, 0        -> CORTA
    #     Marília Mendonça / Fuscão Preto ..  fora, 27       -> mantém
    #     Marília Mendonça / Infiel ........  fora, 11.615   -> mantém
    #     Queen / Bohemian Rhapsody ........  na tabela      -> mantém
    #     Queen / Brighton Rock ............  fora, 159.547  -> mantém
    #     Queen / Under Pressure ...........  na tabela      -> mantém
    #
    # ⚠️ NUNCA CORTE SÓ POR "fora da tabela". Medido: 15 das 17 faixas de uma
    # fila do Queen caem fora dela, porque o `clean_title` dos dois lados
    # diverge — Bohemian Rhapsody inclusive. É por isso que os ouvintes são o
    # segundo teste, e não o único.
```

```
# (linha 1148)
        # ⚠️ POR CONTEÚDO, e este teste era o motivo de sambas famosos saírem.
        #
        # `clean_title` remove o que CONHECE — parênteses, colchetes, a lista
        # de decoração. O que sobra é resíduo que lista nenhuma alcança, e ele
        # quebra a igualdade exata. Medido nos cortes reais de `samba`:
        #
        #     a loba aᑭ                       -> contém "a loba"
        #     sou mais o samba composta pelo  -> contém "sou mais o samba"
        #     meu bem querer 1 minuto 60fps   -> contém "meu bem querer"
        #     interpretes da mangueira ...    -> contém "mangueira"
        #
        # Oito faixas saíam de uma fila de 20 — Alcione, Arlindo Cruz, Olodum,
        # Toquinho & Vinícius — e a assercão "fila cheia" do plano falhava com
        # 12 de 20. Todas eram hits do próprio artista.
        #
        # ⚠️ E O QUEEN NUNCA SOFREU, o que é o problema e não o consolo: título
        # anglófono chega limpo, então o filtro funcionava para quem já
        # funcionava. É a mesma assimetria contra música não anglófona que o
        # comentário acima adverte sobre o piso de ouvintes.
```


---

## `home/discovery/fame.py`

### (módulo)

```
# (linha 1)
"""Esta MÚSICA é reconhecida?

QUEM DECIDE É `_pelo_reconhecimento`: uma pessoa da cultura DESTA música a
reconheceria? Ver `shared/reconhecimento.py`, e a medição que o substituiu.

A contagem de cenas (`em_quantas_cenas`) sobrou como PISO DE ABSTENÇÃO, para
as faixas que o juiz não conhece — nunca como a régua. Ela media quanto o
intérprete é taggeado, não se alguém canta a música, e MEDIDO num corpus de
18 (12 que todo mundo canta, 6 cauda dos MESMOS artistas) acertava 4 de 18:
reprovava "Asa Branca" e "Uma Casa Portuguesa" como FUNDAS e aprovava
"Have a Cigar" como FAMOSA.

⚠️ ZERO CENAS É `None`, JAMAIS `False`. A tag encontra 4 de 9 hits de nicho, e
大月みやこ "白い海峡" e Umm Kulthum são famosas sem estar em cena alguma.
Reprovar por ausência apagaria enka, qawwali e fado. Quem se cala é a fonte,
nunca o app.

O artista aparece na chave por IDENTIDADE — para casar "Hells Bells (fantastic
version)" com "Hells Bells", e para provar que "Fagner" e "Raimundo Fagner" são
a mesma pessoa. Isso é dizer QUEM é quem, e nunca quanto alguém vale.


POR QUE ISTO É UM MÓDULO, E POR QUE NA CAMADA L0
================================================
Isto nasceu dentro de `radio.py` (L2), onde só a ordenação precisava.
Depois `station_pool` (L0) passou a precisar da MESMA resposta, e importar
`radio` de lá violaria as camadas — `test_module_layering` pegou na hora. O
teste diz literalmente "mova a FUNÇÃO para baixo, não o import para dentro de
uma função".
"""
```

```
# (linha 51)
#: Quantos artistas distintos de um lote ganham tabela. DERIVADO DO POOL.
#:
#: Era 12 e fixo, herdado de `_GENRE_ARTIST_WINDOW` — "todo artista que o LOTE
#: pode conter ganha uma". Isso era verdade e deixou de ser quando `_MAX_POOL`
#: foi de 60 para 200: a tabela é consultada contra o POOL, não contra o lote.
#: Medido no pool vivo, com o teto ainda em 12:
#:
#:     classic rock   pool=119   artistas= 52   tabelas=12
#:     samba          pool=147   artistas=107   tabelas=12
#:
#: ⚠️ E O EFEITO ERA O OPOSTO DE UM CORTE: sem tabela a faixa pontua NEUTRO, e
#: os 95 artistas não perguntados entravam SEM VERIFICAÇÃO. Eric Clapton,
#: Buffalo Springfield e Cyro Monteiro têm 200 hits cada e chegavam vazios.
#:
#: Derivar impede a próxima defasagem silenciosa. Alargar é seguro porque a
#: fonte é Last.fm cacheada — o teto nunca protegeu cota, e as chamadas correm
#: em paralelo.
```

### nomes_de

```
# (linha 74)
    """`{artist_key: nome de exibição}` para este lote.

    ⚠️ UMA REGRA, DOIS LEITORES. `tables_for` monta este mapa para perguntar as
    tabelas, e `proporcoes_de` precisa do MESMO mapa para perguntar as
    contagens — o provedor quer o nome como ele o escreve, não a chave dobrada.
    Duplicar a montagem é como duas regras para a mesma pergunta divergem, que
    é o defeito que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) existe para impedir.
    """
```

### tables_for

```
# (linha 111)
        # ⚠️ O PRIMEIRO VENCE, E ISTO ERA UMA COMPREENSÃO DE DICIONÁRIO.
        #
        # A tabela vem ORDENADA por audiência, então a primeira ocorrência de
        # uma chave é sempre a melhor colocada. Um `{k: i for ...}` deixa a
        # ÚLTIMA sobrescrever — e a última é, por construção, a pior.
        #
        # Não era um caso de borda: `normalise` dobra "- 2011 Remaster" e
        # "- Remastered 2003" corretamente (de propósito, ver `_NOISE_PATTERNS`),
        # e é justamente por dobrar bem que as duas grafias colidem aqui. Medido
        # na API viva, 26% das 200 entradas são a mesma música repetida — 51%
        # no caso dos Smiths — e o rank que sobrevivia era o do fundo:
        #
        #     Every Breath You Take   guardava 193   melhor possível 0
        #     Psycho Killer                   199                    0
        #     Bohemian Rhapsody                94                    0
        #     This Charming Man               150                    2
        #
        # Com `_FAME_SPAN = 200`, rank 193 pontua o piso. O efeito não era
        # "ignorar a fama": era INVERTÊ-LA. Numa estação de new wave o lado B
        # "Until I Drown" (rank 22, banda 2) vencia "Everybody Wants to Rule
        # the World" (banda 0), e o sorteio dentro da banda escolhia entre
        # lados B. Relatado assim: "isso não é nem perto de famoso no new wave,
        # é música B".
        #
        # `_sem_grafias_repetidas` NÃO salvava: quando ele roda, o rank bom já
        # foi perdido — ele colapsa grafias PARECIDAS mantendo o melhor rank de
        # cada uma, e aqui as duas grafias já haviam virado uma chave só.
        #
        # ⚠️ E ISTO NÃO ABRE PORTA PARA KARAOKE/INSTRUMENTAL, que é o risco
        # óbvio: promover o melhor rank também promoveria "… - Karaoke", porque
        # `musica_do_titulo` casa por conteúdo. A tranca não é esta camada — é
        # `recording_judge`, que roda nos DOIS caminhos de escrita
        # (`song_store` e `station_pool`) antes de qualquer nota de fama.
        # Medido: 6/6 nesses casos, e 0 de 66 faixas indexadas destes artistas
        # são karaoke/instrumental/sped-up. A fama só ORDENA o que já passou.
        #
        # Medido em 14 artistas de 8 idiomas: 6 sobem, 8 iguais, 0 descem — e
        # 0 colisões suspeitas em 1.400 entradas, incluindo japonês e árabe.
```

### _sem_grafias_repetidas

```
# (linha 158)
    """A mesma tabela, com as grafias duplicadas de um hit colapsadas em uma.

    ⚠️ A DUPLICATA NASCE AQUI, e não no título do upload. A tabela do Last.fm
    lista a MESMA música com duas grafias, dentro das mesmas 185 faixas:

        nao aprendi a dizer adeus
        nao aprendi dizer adeus

    Consertar do lado do TÍTULO não resolve — foi a primeira tentativa e falhou
    em produção. `musica_do_titulo` procura o hit que o título contém, e cada
    grafia contém a si mesma: as duas casam, cada uma vira uma "música", e a
    dobra dá a cada uma o seu teto de versões. Medido: "Não Aprendi a Dizer
    Adeus" saiu CINCO vezes numa fila de 20.

    ⚠️ O MELHOR RANQUEADO VENCE. A tabela vem ordenada por audiência, então a
    grafia mais bem colocada é a que os uploads mais usam — e é a que sobrevive
    para todo mundo que consulte esta tabela depois.

    ⚠️ CUSTA UM LAÇO LOCAL, sem rede e sem modelo. Medido nos pools vivos:
    30-108 variantes por requisição, em ~500ms. É a razão de isto existir em
    vez de `sem_variantes`, que faz a mesma pergunta ao modelo e custaria 8.572
    chamadas na mesma requisição.
    """
```

```
# (linha 187)
        # ⚠️ SÓ A REGRA DE GRAFIA, e NUNCA `musica_do_titulo`.
        #
        # Aquela casa por "conter", que é a pergunta certa para um TÍTULO DE
        # UPLOAD ("mr roboto full version" contém o hit) e a errada para uma
        # TABELA: `asa branca` está contida em `a volta da asa branca`, e são
        # músicas DIFERENTES. Usá-la aqui apagou a segunda no primeiro teste.
        #
        # A regra de palavra curta não tem esse alcance — `volta` não é curta —
        # e é exatamente a diferença entre remover ruído de grafia e opinar
        # sobre significado, que continua sendo do modelo.
```

### (módulo)

```
# (linha 210)
#: Quanta palavra dois títulos precisam compartilhar para valer uma pergunta.
#:
#: Não é a resposta — é só quem entra na fila de perguntas. Calibrado nos casos
#: reais (ver `sem_variantes`): variantes ficam em 0.50-0.80 e músicas
#: diferentes que se citam em 0.33-0.40.
```

### sem_variantes

```
# (linha 225)
    """A mesma tabela, com as grafias duplicadas de um hit colapsadas em uma.

    O CASO, medido na fila de `sertanejo`: "Não Aprendi a Dizer Adeus" SETE
    vezes numa playlist de 20. Nenhuma correção do app resolveria — a tabela do
    Last.fm de `Leandro & Leonardo` lista a música com DOIS títulos, dentro das
    mesmas 185 faixas:

        'nao aprendi a dizer adeus'
        'nao aprendi dizer adeus'

    A dobra usa o título como chave, então vê duas músicas e cada uma ganha o
    teto de versões — quatro vagas onde deveriam existir duas.

    ⚠️ ESTRUTURAL, e medido antes de escolher: em 8 artistas anglófonos e
    brasileiros, 1.600 títulos, **684 pares onde um título está contido no
    outro** (Queen 118, Jorge Aragão 117, Luiz Gonzaga 106).

    ⚠️ A PERGUNTA É DO MODELO porque nenhuma regra de string a responde:

        'asa branca'        DENTRO DE 'a volta da asa branca'  DIFERENTES
        'bohemian rhapsody' DENTRO DE 'bohemian rhapsody live aid'  a mesma

    Esta sessão já produziu três regras de grafia (`&`/`e`,
    `Fagner`/`Raimundo Fagner`, o maior hit contido) e cada uma deixou o próximo
    caso. A diferença aqui é de SIGNIFICADO — a fronteira que este projeto já
    registra.

    ⚠️ O CUSTO É POR PAR CANDIDATO, não por título: só pares onde um está
    CONTIDO no outro chegam ao modelo. Medido nos pools vivos, **3,3 pares por
    pool** — uma tabela de 200 faixas sem variantes custa zero chamadas. E a
    tabela é cacheada 7 dias, então a resposta serve todo ouvinte seguinte.

    ⚠️ ABSTENÇÃO MANTÉM A TABELA. `None` do modelo — provedor fora, resposta
    ilegível — não pode virar nenhuma das duas respostas: `True` funde músicas
    distintas, `False` é o defeito de hoje. Sem veredicto, a regra de sempre.

    O MELHOR RANQUEADO VENCE: a tabela vem ordenada por audiência, então o
    título mais bem colocado é o que os uploads mais usam.
    """
```

```
# (linha 277)
            # SÓ PARES CANDIDATOS, e o filtro é SOBREPOSIÇÃO DE PALAVRAS.
            #
            # "contido em" parecia natural e erra nos dois sentidos: `"nao
            # aprendi dizer adeus"` NÃO está contido em `"nao aprendi a dizer
            # adeus"` (o "a" fica no meio), e `"musica 1"` ESTÁ contido em
            # `"musica 10"` — 20 perguntas para uma tabela sem variante alguma.
            #
            # Calibrado nos casos reais:
            #
            #     0.80  nao aprendi a dizer adeus / nao aprendi dizer adeus
            #     0.60  chora me liga / chora me liga ao vivo
            #     0.50  bohemian rhapsody / bohemian rhapsody live aid
            #     0.40  asa branca / a volta da asa branca      <- fica de fora
            #     0.33  musica 1 / musica 10                    <- fica de fora
            #
            # O limiar só escolhe QUEM PERGUNTAR; quem responde é o modelo.
```

### _pelo_reconhecimento

```
# (linha 312)
    """`{índice: reconhecida}` — só para as que o juiz soube responder.

    ⚠️ A RÉGUA QUE DECIDE, e ela substitui a contagem de cenas porque a
    contagem media a coisa errada. MEDIDO num corpus de 18 (12 que todo mundo
    canta, 6 cauda dos MESMOS artistas, para que a régua não possa acertar
    pelo intérprete):

        contagem de cenas    4/18
        reconhecimento      18/18, três rodadas

    A contagem reprovava "Asa Branca", "Uma Casa Portuguesa", "Por una
    Cabeza" e "Libertango" como FUNDAS, e aprovava "Have a Cigar" e "What
    Goes On" como FAMOSAS — invertida exatamente onde importa.

    ⚠️ VALIDADO FORA DA CALIBRAGEM, que é o que separa uma régua de um
    overfit: 26 casos de mercados que o prompt não menciona (Alemanha,
    Espanha, Itália, França, Argentina, Suécia, República Dominicana), metade
    deles a cauda dos mesmos artistas. 24/26, 22/26, 22/26 — e **zero cauda
    promovida** nas três rodadas. Todo erro foi abstenção sobre cânone
    ("As Rosas Não Falam"), que é o lado seguro: a música fica na fila sem o
    empurrão, e nada é apagado.

    ⚠️ SÓ PROMOVE E SÓ RECUSA O QUE CONHECE. Um índice ausente aqui não é
    "funda" — é "não sei", e o chamador cai na contagem de cenas. É a mesma
    abstenção que preserva enka, qawwali e fado.
    """
```

```
# (linha 348)
        # ⚠️ QUEDA NÃO É VEREDITO — mas VAZIO TAMBÉM NÃO É QUEDA, e confundir
        # os dois era o defeito. Este bloco testava `if not vistas`, então
        # "nenhuma destas é famosa" (uma resposta) era descartado igual a "o
        # modelo não respondeu" (nenhuma). MEDIDO no pool de `forro`: 31
        # faixas, 0 reconhecidas, 31 abstenções — e as 31 recusas estavam
        # CERTAS ("Manim Vaqueiro — Forró e Desmantelo", "Alemão do Forró —
        # Fica Amor"). O pool inteiro empatava em 0,50 e a fila saía na ordem
        # de gravação.
        #
        # `julga_todas_ou_queda` separa os dois fatos na fonte, que é o único
        # lugar onde a diferença ainda existe: lá dentro a queda passa pelo
        # `except`, e daqui as duas chegariam como o mesmo conjunto vazio.
```

### (módulo)

```
# (linha 365)
#: A VERSÃO DA RÉGUA. Suba isto sempre que `e_conhecida` mudar de decisão:
#: linhas julgadas por uma régua anterior param de responder e são
#: re-perguntadas sozinhas, então uma régua melhor CORRIGE o banco em vez de
#: conviver com ele.
```

### chave_de

```
# (linha 377)
    """A chave desta faixa — a MESMA identidade que o índice usa.

    ⚠️ UMA REGRA, UM LEITOR. `identity.artist_of` já decide quem é o artista de
    um envelope (o canal NÃO é o artista) e `song_key.parts` já produz a chave.
    Reimplementar qualquer um dos dois criaria a segunda regra para a mesma
    pergunta que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) existe para impedir.
    """
```

### ainda_vale

```
# (linha 390)
    """Este veredito guardado ainda responde?

    Não responde quando veio de uma régua anterior, quando venceu, ou quando a
    linha nunca foi julgada. Nos três casos a música volta para a fila de
    perguntas — que é o que faz uma régua nova se propagar sozinha.
    """
```

```
# (linha 396)
    # ⚠️ `julgadaEm` É O QUE DIZ SE ALGUÉM PERGUNTOU, e não `verdict`: uma
    # abstenção grava `verdict: None` e É uma resposta. Exigir o veredito aqui
    # faria toda música que a fonte não sabe julgar ser re-perguntada para
    # sempre.
```

### _como_o_catalogo_chama

```
# (linha 411)
    """`[(artista, título)]` como um catálogo de música os escreve.

    ⚠️ O MODELO PROPÕE, A FONTE CONFIRMA. Ele acerta o que nenhuma regra de
    string alcança — "chitaozinho xororo" vira "Chitãozinho & Xororó", que sai
    de ZERO para 229.602 ouvintes — e erra o que só o catálogo sabe: devolveu
    "Victor Leo" onde o correto é "Victor & Leo" (0 contra 20.352). Por isso o
    nome proposto só substitui o nosso quando a FONTE o reconhece melhor.

    Sem modelo, o caminho é o de sempre: `nome_da_musica`, que tira a
    decoração do upload sem entender o que ela significa.
    """
```

### grava_o_rank_que_falta

```
# (linha 472)
    """Grava `rankNoArtista` nas linhas que já têm veredito e ainda não o têm.

    ⚠️ SEM ISTO O CONSERTO É INERTE. `julga` roda uma vez na vida da faixa, no
    caminho do juiz; quem já tem veredito válido nunca passa por lá. MEDIDO:
    14.473 de 14.785 linhas (98%) têm veredito válido, então o rank chegaria a
    312 linhas e as outras esperariam sete dias por um dado já em mãos.

    ⚠️ O VEREDITO ATUAL É REPASSADO, NUNCA `None`. `julga` sempre escreve o
    campo `verdict`; omiti-lo aqui apagaria o veredito de milhares de linhas
    boas. E `carimba=False` preserva `julgadaEm`/`regua`: isto não é uma
    resposta nova, é um fato medido que faltava.

    ⚠️ SÓ O QUE FALTA. Uma linha que já tem rank não é reescrita — a tabela do
    Last.fm muda devagar e uma escrita por faixa por leitura seria caro sem
    mudar nada.

    Best-effort e silenciosa: sem rank a fila fica como está.
    """
```

### _rank_na_tabela

```
# (linha 527)
    """A posição desta música no catálogo do PRÓPRIO artista.

    ⚠️ É O SINAL QUE SEPARA HIT DE CAUDA DENTRO DE UM ARTISTA, e nenhum outro
    faz isso. MEDIDO contra os julgamentos do fundador:

        Hey Jude        2ª dos Beatles   1.422.804 ouvintes   é famosa
        Hold the Line   2ª do Toto       1.499.705 ouvintes   NÃO é famosa

    A audiência não as distingue (as duas passam de 1,4 milhão) e o juiz de
    reconhecimento aprova as duas — medido, 0 de 6 pares hit/cauda separados,
    porque ele reconhece qualquer faixa de artista conhecido. A posição no
    catálogo é o que resta, e ela responde: Mary Jane's é a 21ª de Tom Petty,
    Radio Ga Ga a 24ª do Queen.

    ⚠️ DUAS AUSÊNCIAS DIFERENTES, e colapsá-las já custou caro aqui (ver
    `track_quality.fame_score`, que pontua uma 0.5 e a outra 0.15):

        sem tabela           `None`  o Last.fm não conhece o artista. É
                                     ABSTENÇÃO e pontua NEUTRO — é o que
                                     preserva enka, qawwali e fado, cujos
                                     artistas o provedor não cataloga.
        tabela sem a faixa   `-1`    o artista TEM tabela e esta música não
                                     está nela. É evidência, não silêncio: uma
                                     cauda que afunda sem nunca ser apagada.

    Sem `tabelas` devolve `None` para tudo — o comportamento de antes. O rank é
    um ganho, jamais um portão.
    """
```

```
# (linha 560)
    # ⚠️ O MESMO CASAMENTO DA ESCRITA, e não igualdade exata. O título do
    # upload traz decoração e o catálogo não — `musica_do_titulo` é quem já
    # resolve isso em todo o resto do pipeline. Uma segunda grafia da regra
    # aqui é o defeito que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) existe para impedir.
```

### vereditos_de

```
# (linha 574)
    """`{sk: veredito}` para um lote — O BANCO PRIMEIRO, o provedor só no que falta.

    É a função que torna "servir só música boa" barato o bastante para rodar no
    caminho quente. Antes, julgar uma fila custava uma rodada de Last.fm por
    artista; agora custa UM BatchGet, e só o que o banco ainda não sabe vai ao
    provedor.

    ⚠️ E O QUE FOR PERGUNTADO É GRAVADO, inclusive a abstenção. Sem isso o banco
    nunca aprende e toda fila re-paga a mesma pergunta — "a cache that drops
    negatives", que este projeto já pagou uma vez.

    `julgar_faltantes=False` responde só com o que já está guardado, a custo
    ZERO de provedor. É o modo que a ferramenta de investigação usa.

    ⚠️ ESTA FUNÇÃO MORA AQUI, e não na loja. `song_store` é L0 — ela guarda e
    devolve — e a régua (`e_conhecida`) é L1. Pôr a orquestração lá dentro
    invertia a camada, e a catraca `test_module_layering` pega: a mensagem
    dela é literal, "mova a FUNÇÃO para baixo, não o import para dentro de uma
    função".

    """
```

```
# (linha 613)
    # ⚠️ O RANK NÃO ESPERA O VEREDITO VENCER, e sem isto o conserto é inerte.
    #
    # Rank e veredito são fatos INDEPENDENTES: um diz onde a música fica no
    # catálogo de quem a canta, o outro se uma pessoa a reconheceria. Só que
    # `julga` é chamado uma vez na vida da faixa, no laço lá embaixo — e quem
    # já tem veredito válido volta aqui em cima, sem nunca passar por ele.
    #
    # MEDIDO no índice vivo: 14.473 de 14.785 linhas (98%) têm veredito válido.
    # Gravar o rank só no caminho do juiz o deixaria em 312 linhas, e as outras
    # esperariam `VALIDADE_S` (sete dias) por um dado que já está em mãos.
    #
    # ⚠️ E O VEREDITO ATUAL É REPASSADO, nunca `None`. `julga` sempre escreve o
    # campo `verdict` (ver o `sets` inicial dela), então omiti-lo aqui apagaria
    # o veredito de milhares de linhas boas. `carimba=False` mantém `julgadaEm`
    # e `regua` intactos: isto não é uma resposta nova, é um fato medido que
    # faltava na linha.
```

```
# (linha 645)
        # ⚠️ O TÍTULO LIMPO, e a diferença é enorme. O título do YouTube não
        # é o nome da música: "Cazuza - Exagerado (Clipe Oficial)" devolve
        # ZERO ouvintes e "Exagerado" devolve 455.810. Perguntar com o cru
        # enterra a música famosa em qualquer ordenação por audiência.
```

```
# (linha 654)
    # ⚠️ A PERGUNTA QUE DECIDE, e ela é sobre a música — não sobre o número.
    #
    # `_pelo_reconhecimento` devolve `{indice: True/False}` só para as faixas
    # que o juiz reconheceu ou recusou; quem ele não conhece fica de fora e
    # cai na contagem de cenas, que continua servindo de abstenção.
    #
    # UM LOTE, não uma chamada por faixa: o juiz quebra em blocos de 25 e o
    # veredito é GRAVADO, então uma faixa é julgada uma vez na vida.
    # ⚠️ O NOME DO CATÁLOGO, NUNCA A CHAVE DOBRADA. `clean_title` produz a
    # forma de IDENTIDADE — minúscula e sem acento — e o juiz de
    # reconhecimento lê SIGNIFICADO, não chave. MEDIDO nas mesmas 7 músicas,
    # 2 rodadas cada:
    #
    #     "titas — epitafio", "barao vermelho — por voce"    2/7 e 3/7
    #     "Titãs — Epitáfio", "Barão Vermelho — Por Você"    7/7 e 5/7
    #
    # Ou seja: o fallback marcava música famosa como desconhecida por causa da
    # grafia. `_como_o_catalogo_chama` já devolve o nome que um catálogo usa —
    # e quando ele falha, `nome_da_musica` tira a decoração do upload SEM
    # dobrar o nome, que é o mais próximo disso que resta.
```

```
# (linha 691)
        # ⚠️ A MESMA REGRA DE CASAMENTO QUE A ESCRITA, e não `clean_title`
        # sozinho. A escrita do pool procurava o hit CONTIDO no
        # título antes de julgar; julgar aqui pela igualdade exata fazia os
        # dois caminhos darem vereditos DIFERENTES para a mesma faixa — duas
        # regras para a mesma pergunta, que é o defeito que
        # `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) existe para impedir.
        #
        # MEDIDO, o custo é a música mundialmente famosa: o Last.fm lista
        # "Lag Ja Gale Se Phir" e o pool guarda "Lag Ja Gale"; lista
        # "Le Beirut" e a faixa é "Li Beirut". Sem casar por conteúdo, o maior
        # sucesso de Lata Mangeshkar e de Fairuz era reprovado como faixa funda
        # — e são exatamente as cenas que este app não pode tratar pior.
```

```
# (linha 716)
        # ⚠️ O SILÊNCIO DO LAST.FM SÓ CALA O LAST.FM, nunca o juiz — e por
        # anos calou os dois. Esta guarda existe porque a tabela de cenas
        # vazia significa duas coisas ao mesmo tempo ("nenhuma cena reconhece"
        # e "o provedor recusou agora"), então gravar `e_conhecida` a partir
        # dela envenenaria o banco com um "não sei" que ninguém disse. Isso
        # continua certo, e é por isso que a guarda continua aqui.
        #
        # O QUE ESTAVA ERRADO é que ela também descartava o veredito do JUIZ,
        # que não depende de cena nenhuma. MEDIDO no pool de `forro`, 27
        # linhas gravadas, sem uma única exceção:
        #
        #     cenas=1      veredito gravado    (7 linhas)
        #     cenas=None   veredito None      (20 linhas)
        #
        # A tabela de cenas decidia quem tinha veredito. E ela falha por
        # ACENTO — `forró` devolve 3 faixas e `forro` devolve 100, o defeito
        # que este projeto registra em `accented-tags-are-dead-on-lastfm` —
        # ou seja, a guarda apagava o juiz exatamente nas cenas não
        # anglófonas, que são as que o app não pode tratar pior.
        #
        # `r` é a resposta do juiz para ESTA faixa: quando ele respondeu, a
        # cena não tem voto e o veredito é gravado.
```

```
# (linha 741)
        # ⚠️ O NOME QUE O OUVINTE VAI LER, guardado no mesmo passo. Ele já foi
        # calculado para perguntar ao provedor; jogá-lo fora obrigaria a
        # perguntar de novo depois, e é o que fazia o app mostrar
        # "Jackson do Pandeiro canta 'Sebastiana' TVE 1979".
```

```
# (linha 754)
            # ⚠️ ONDE ESTA MÚSICA FICA NO CATÁLOGO DO PRÓPRIO ARTISTA.
            #
            # É o sinal que separa hit de cauda DENTRO de um artista, e nenhum
            # outro faz isso: "Hold the Line" e "Hey Jude" são ambas a 2ª do
            # seu artista, com 1,49M e 1,42M de ouvintes — a audiência não as
            # distingue, e o juiz de reconhecimento aprova as duas (MEDIDO,
            # 0 de 6 pares hit/cauda separados).
            #
            # ⚠️ E É GRAVADO AQUI PORQUE A TABELA JÁ ESTÁ PAGA. `station_pool`
            # monta `tables_for` para decidir identidade e nos passa o mesmo
            # dicionário; calcular na LEITURA custaria 1,25s dos 2,5s da fila.
            #
            # ⚠️ TRÊS ESTADOS, e colapsar dois já custou caro a este projeto
            # (ver `track_quality.fame_score`): `None` = sem tabela, abstenção
            # que pontua NEUTRO e preserva enka, qawwali e fado; `-1` = tem
            # tabela e a faixa não está nela, uma cauda que afunda sem ser
            # apagada; `0..N` = a posição real.
```

```
# (linha 772)
            # ⚠️ O JUIZ CAIU? ENTÃO NINGUÉM RESPONDEU — e a linha não pode sair
            # daqui parecendo respondida.
            #
            # `reconhecidas == {}` É a queda, e não precisa de bandeira nova:
            # `_pelo_reconhecimento` só devolve vazio em três casos — lote
            # vazio, exceção e `not respondeu` — e o lote vazio nunca chega
            # aqui, porque `vereditos_de` já retornou em `if not faltam`. Um
            # juiz que RESPONDE "nenhuma é famosa" devolve `{i: False}`, nunca
            # `{}`. Verificado rodando os três caminhos.
            #
            # ⚠️ E OS NÚMEROS SÃO GRAVADOS DO MESMO JEITO: `cenas` e
            # `listeners` são fatos medidos sobre a música, não vereditos. É
            # também o que mantém observável o casamento de título que
            # `test_o_PIPELINE_usa_a_contencao_inversa` prende — ele lê o
            # `cenas` estampado.
            #
            # ⚠️ POR FAIXA, NÃO POR LOTE — e era `bool(reconhecidas)`, que é a
            # pergunta errada. O juiz responde por ÍNDICE: um lote de 25 pode
            # voltar com 20 respostas e 5 silêncios. `bool(reconhecidas)` é
            # verdadeiro se QUALQUER uma respondeu, então as 5 mudas saíam
            # carimbadas — `verdict=None`, `julgadaEm=agora`, `regua=6` — e
            # `ainda_vale` passava a tratá-las como perguntadas por 7 dias.
            #
            # MEDIDO no índice vivo: 14.372 das 14.780 linhas foram julgadas
            # numa janela de DUAS HORAS (11/09 22h-23h), a mesma em que o
            # provedor caiu 39 de 40 vezes. Dentro dela, 4.108 abstenções
            # carimbadas. O efeito chega à fila: "Tin Man" (428.406),
            # "Don't Let Me Wait Too Long" (52.538) e "Why Can't This Be Love"
            # (397.741) entraram na estação de `classic rock` como abstenção
            # carimbada, à frente de `funda`, ocupando vaga do cânone.
            #
            # `v` é a resposta para ESTA faixa: `None` é silêncio, e silêncio
            # não carimba. `True`/`False` são resposta e carimbam.
```

### (módulo)

```
# (linha 815)
# ─────────────────────────────────────────────────────────────────────────────
# OS SINAIS DA FAMA DE UM LOTE
#
# Vieram de `radio.py`, onde eram privados e alcançados por proximidade. Eles
# respondem "quão famosa é esta faixa?" — a mesma pergunta que este módulo já
# responde por MÚSICA — só que sobre um lote inteiro, lendo do banco.
#
# ⚠️ ESTA É A CASA, e criar um módulo novo teria sido a quinta cópia da mesma
# pergunta neste repositório: `CLAUDE.md` já aponta `discovery/fame.py` como
# quem responde "esta música é famosa?", e estes leitores já chamavam
# `fame.chave_de`, `fame.tables_for` e `fame.vereditos_de` o tempo todo.
#
# ⚠️ DOIS CONSUMIDORES, e é por isso que são públicos: a ORDENAÇÃO da fila e o
# POOL GUARDADO precisam dos mesmos números. Enquanto moravam em `radio.py`,
# extrair a ordenação criaria um ciclo — o módulo novo importaria de volta o
# orquestrador.
# ─────────────────────────────────────────────────────────────────────────────
```

### vereditos_do_banco

```
# (linha 834)
    """`{sk: veredito}` do banco de fama, para o score usar. NUNCA pergunta ao
    provedor: no caminho quente o ouvinte está esperando.

    O BURACO QUE ISTO FECHA
    =======================
    `radio.py` monta a fila que o ouvinte escuta e NÃO CONSULTAVA FAMA — a
    pergunta era feita em exatamente um lugar do sistema, a escrita do pool.
    Como o pool guardado é 71% faixa funda e o índice 86%, a fila tirava 20 de
    um material ruim sem nada que preferisse o bom.
    """
```

```
# (linha 847)
        # ⚠️ `julgar_faltantes=False` — SÓ O QUE O BANCO JÁ SABE.
        #
        # Perguntar ao provedor aqui custa uma chamada por artista COM O
        # OUVINTE ESPERANDO: medido, 20 faixas desconhecidas somaram 1,7s a uma
        # rota que tem 2,5s para a fila inteira, e a catraca
        # `test_a_slow_refresh_cannot_delay_the_music` reprovou — corretamente.
        #
        # É a mesma regra que este arquivo já aplica ao refil do pool: o
        # caminho quente LÊ, e quem PAGA a pergunta é a escrita
        # (`station_pool.save`, que já julga e agora grava). Uma fila cujo
        # material ainda não foi julgado sai na ordem de antes — nunca mais
        # lenta.
```

### cached_fame_tables

```
# (linha 870)
    """Delegado para `discovery.fame`, que e onde isto pertence (L0).

    `station_pool` (L0) precisa da MESMA tabela para nao gravar faixa que
    que nenhuma cena reconhece, e importar `radio` (L2) de la violaria as
    camadas. A funcao nunca dependeu de `radio` — so morava aqui.
    """
```

### (módulo)

```
# (linha 877)
#: Quanto a POSIÇÃO DO ARTISTA NA CENA pesa, contra a audiência da MÚSICA. Os dois sinais respondem perguntas diferentes e uma estação
#: precisa dos dois.
#:
#: ⚠️ O DEFEITO QUE ISTO CONSERTA, medido nos pools vivos. O score era só a
#: fama DENTRO do artista, então uma faixa obscura de um nome obscuro empatava
#: com um clássico de quem define o gênero — e a rotação por artista, que dá
#: uma vaga a cada um, transformava isso numa fila sem o cânone:
#:
#:     estacao        canone na fila   canone NO POOL
#:     forro               0.08             6/12
#:     samba               0.00             6/12
#:     classic rock        0.33            12/12
#:
#: `classic rock` tinha os DOZE guardados e servia quatro. Não era falta de
#: catálogo: era a seleção não saber que Luiz Gonzaga vale mais que o 88º nome
#: da tag.
#:
#: ⚠️ E É RELATIVO À CENA, não a um gosto: a tag do Last.fm já vem ordenada por
#: popularidade DENTRO do gênero, então "o topo" é o topo daquele mundo — de
#: Mozart a Khaled a Marília Mendonça. Nenhuma lista escrita à mão, que
#: envelheceria e codificaria a preferência de uma pessoa.
#:
#: MEIO A MEIO porque os dois erram sozinhos: só cena serve a pior música do
#: melhor artista; só fama serve o hit de quem não pertence ao gênero.
```

### ordem_da_cena

```
# (linha 903)
    """`{chave_do_artista: posição}` a partir das sementes JÁ escolhidas.

    ⚠️ SEM CHAMADA NOVA. `_build_seed_set` já pediu `tag_top_artists` e as
    devolveu NA ORDEM da tag — que é a ordem de popularidade dentro da cena.
    Reaproveitar é grátis; pedir de novo seria uma segunda leitura da mesma
    resposta cacheada.

    `None` fora de gênero: numa estação de ARTISTA as sementes são vizinhos, e
    tratá-los como "o cânone da cena" inverteria o sentido — quem foi pedido
    deve mandar, não os parecidos.
    """
```

### _cena_score_of

```
# (linha 923)
    """Quanto o ARTISTA desta faixa pertence ao topo da cena pedida.

    1.0 para o primeiro nome da tag, decaindo até 0.0 no fim da janela. Quem
    não está na tag pontua 0.0 — não é punição, é ausência de evidência, e o
    peso do outro fator continua valendo.

    ⚠️ ABSTÉM INTEIRO quando não há tag: `None` devolve 0.0 para todos, o que
    faz o score cair de volta na fama pura — o comportamento de antes. Uma cena
    que o Last.fm não cataloga não pode ser pior servida por causa disso.
    """
```

### (módulo)

```
# (linha 942)
#: Quanto o VEREDITO GUARDADO desloca o score, para cima ou para baixo.
#:
#: ⚠️ É UM DESEMPATE FORTE, NÃO UM CORTE. O fundador é explícito: "20 é
#: inegociável, assim como a qualidade das 20". Zerar a faixa funda esvaziaria
#: a fila numa cena rasa; deslocá-la faz a boa ganhar sempre que existir boa, e
#: a funda ainda entrar quando não houver 20 melhores.
#:
#: ⚠️ E A ABSTENÇÃO NÃO MEXE NO SCORE (zero). "Não sei" não é "é ruim" — punir
#: a abstenção empurraria qawwali, enka e fado para o fundo de toda fila, que é
#: o viés que este projeto vigia a cada mudança de régua.
```

```
# (linha 953)
#: Quanto a POSIÇÃO NO CATÁLOGO DO PRÓPRIO ARTISTA pesa contra a audiência.
#:
#: ⚠️ NÃO É UM NÚMERO NOVO: sai do precedente já medido em
#: `track_quality.combine`, onde `_POSITION_WEIGHT 0.4 / _FAME_WEIGHT 0.6` foi
#: calibrado contra um lote de 12 faixas — 0.6/0.4 dava rank médio 9.0 com 3
#: faixas sem posição, 0.4/0.6 dava 7.8 com 1, e 0.35/0.65 PIOROU para 9.2. A
#: medida da música manda; a posição corrige.
#:
#: ⚠️ E É UM FATOR, NUNCA UMA PORTA. A posição sozinha é a régua de ARTISTA que
#: `9aa994de` removeu com razão — o maior sucesso de um desconhecido é a 1ª
#: dele, igual à de Queen. Ponderada contra a audiência, ela responde a outra
#: pergunta: entre duas faixas de audiência parecida, qual é o hit do artista e
#: qual é a cauda.
```

```
# (linha 967)
#: Acima deste score de audiência, o veredito não REBAIXA a faixa.
#:
#: ⚠️ 0,70 É ~100 MIL OUVINTES, e o número sai da curva de `fama_da_musica`:
#: 160.886 marca 0.736 e 222.660 marca 0.783, enquanto 20.635 marca 0.438. É
#: alto de propósito — a guarda existe para o caso em que a evidência é
#: ESMAGADORA e o juiz oscilou, nunca para desligar o veredito.
#:
#: ⚠️ E NÃO É UM PISO DE OUVINTES. Abstenção (`None`) pontua 0.5 e nunca
#: alcança este valor, então enka e qawwali continuam decididos pelo juiz —
#: que é o único que os conhece. Um piso absoluto de audiência é o filtro de
#: idioma que este projeto recusa desde sempre.
```

### fame_score_of

```
# (linha 986)
    """A `score_of` para `_spaced` — quão reconhecida é cada MÚSICA.

    ⚠️ A MEDIDA É DA MÚSICA, comparável entre intérpretes. Antes disto a
    pontuação era a posição da faixa no catálogo do PRÓPRIO artista, que não
    responde a pergunta do produto: o maior sucesso de um desconhecido ocupa a
    mesma posição que o de Queen no catálogo de cada um.

    `audiencia` é `{sk: ouvintes}`, do banco. Sem medida, `fama_da_musica`
    devolve NEUTRO — nunca zero, porque o provedor se cala mais justamente na
    música que este produto existe para alcançar.

    ⚠️ E A CENA ENTRA COMO SEGUNDO FATOR quando conhecida — ver `_PESO_DA_CENA`.
    """
```

### _com_o_rank

```
# (linha 1011)
        """A posição no catálogo do próprio artista, como SEGUNDO fator.

        ⚠️ NUNCA SOZINHA, e é essa a diferença que `9aa994de` não tinha. Aquele
        commit trocou a posição pela audiência com razão — sozinha, a posição
        diz que o maior sucesso de um desconhecido vale o mesmo que o de Queen.
        Mas a audiência sozinha também erra, e o fundador apontou onde:

            Hey Jude        2ª dos Beatles   1.422.804 ouvintes   é famosa
            Hold the Line   2ª do Toto       1.499.705 ouvintes   não é

        As duas juntas respondem o que nenhuma responde só: a audiência separa
        desconhecido de famoso ENTRE artistas, a posição separa hit de cauda
        DENTRO de um. MEDIDO no pool vivo de `classic rock`, ordenar por rank
        põe Paint It Black, Bohemian Rhapsody, More Than a Feeling, Sultans of
        Swing e Highway to Hell nas primeiras vagas, e tira Mary Jane's (21ª de
        Tom Petty) e Radio Ga Ga (24ª do Queen).

        ⚠️ ABSTENÇÃO PONTUA NEUTRO. `fame_score(None)` devolve 0.5 — o Last.fm
        não cataloga Amália Rodrigues, Nusrat nem Genival Lacerda, e punir o
        silêncio do provedor apagaria exatamente o catálogo que este app existe
        para alcançar. Sem rank, o score é o de antes, intacto.

        O peso vem do precedente medido em `track_quality.combine`
        (`_POSITION_WEIGHT 0.4 / _FAME_WEIGHT 0.6`): a medida da música manda, a
        posição corrige.
        """
```

### _com_veredito

```
# (linha 1049)
        """O veredito corrige a audiência onde os dois discordam.

        A audiência é zero em parte dos maiores sucessos — o provedor não
        reconhece a grafia do upload. O veredito já respondeu com evidência
        melhor (quantas cenas reconhecem a música), e ele manda.
        """
```

```
# (linha 1063)
            # ⚠️ O VEREDITO NÃO REBAIXA O QUE A AUDIÊNCIA MEDIDA DEFENDE.
            #
            # O juiz oscila em cena regional — MEDIDO, duas rodadas seguidas
            # com o mesmo nome limpo: "Cómo Te Voy A Olvidar" saiu `funda`
            # numa e `famosa` na outra. Com 222.660 ouvintes (score 0.783),
            # o `-0.5` a jogava para 0.28 e ela caía atrás de "Grupo Saya -
            # La Cumbia Francesa", que tem ZERO ouvintes e foi marcada
            # `famosa` no mesmo lote.
            #
            # ⚠️ E A GUARDA É A EVIDÊNCIA, NÃO UM PISO DE IDIOMA. `ouvintes`
            # é abstenção quando o provedor se cala (score neutro 0.5), e
            # nesse caso o veredito manda como antes — é o que preserva enka
            # e qawwali, onde o número não existe. A guarda só age onde há
            # medida FORTE contradizendo o juiz.
```

### audiencia_do_banco

```
# (linha 1084)
    """`{sk: ouvintes}` das músicas deste lote. Uma leitura, zero provedor.

    Silenciosa: sem números a fila fica na ordem que já tinha.
    """
```

### _rank_do_banco

```
# (linha 1100)
    """`{sk: posição no catálogo do próprio artista}`. Uma leitura, zero provedor.

    ⚠️ A PERGUNTA QUE A AUDIÊNCIA NÃO RESPONDE. Duas faixas podem ter a mesma
    audiência e uma ser o hit e a outra a cauda do mesmo artista:

        Hey Jude        2ª dos Beatles   1.422.804 ouvintes
        Hold the Line   2ª do Toto       1.499.705 ouvintes

    O que as separa é quantas famosas o artista tem — e isso aparece na posição
    quando ela é lida junto da audiência, nunca sozinha. Sozinha ela é a régua
    de ARTISTA que `9aa994de` removeu com razão: o maior sucesso de um
    desconhecido também é a 1ª dele.

    ⚠️ GRAVADO NA ESCRITA (`vereditos_de`), LIDO AQUI DE GRAÇA. Montar as
    tabelas custa 1,25s medidos mesmo cacheadas, contra os 2,5s que a fila tem
    para tudo. É a mesma leitura de `audiencia_do_banco` — `fatos_de` traz os
    dois campos da mesma linha.

    Silenciosa: sem rank a fila fica na ordem que já tinha.
    """
```

### sinais_da_fama

```
# (linha 1134)
    """Os TRÊS sinais de fama deste lote, numa leitura por sinal.

    ⚠️ A MESMA TRINCA ERA LIDA DUAS VEZES NO MESMO BLOCO, e são BatchGets de
    verdade: `fatos_de` pagina um `get_items` e NÃO tem cache, e
    `vereditos_de` chama `fatos_de` por conta própria. Medido no disco, antes
    disto:

        _completa_do_indice   6 leituras sobre `juntas`  (bastavam 3)
        _ordered, busca extra 6 leituras sobre `juntas`  (bastavam 3)
        _ordered, corpo       `audiencia_do_banco(b.pool)` DUAS vezes

    O primeiro par montava `fame_score_of`; o segundo, idêntico, montava
    `_banda_da_fama` três linhas abaixo. Doze idas ao banco viram nove, no
    ramo que só roda quando a fila já saiu curta — exatamente quando o ouvinte
    está esperando.

    ⚠️ SEM MEMOIZAÇÃO, e é deliberado. Os chamadores leem listas DIFERENTES
    (`b.pool`, `juntas`, `fresh`), e `_ordered` ainda reatribui `b.pool` entre
    duas leituras. Guardar a resposta no lote — como `_Batch.fame_tables` faz,
    corretamente, para uma tabela que não muda — serviria aqui o sinal da
    lista errada. Quem quiser memoizar tem de mostrar que a lista é a mesma.

    ⚠️ E CADA SINAL SE CALA SOZINHO. As três leituras já devolvem `{}` quando
    o banco não sabe ou a leitura falha; compor não acrescenta nenhum caminho
    de erro novo, e a fila degrada exatamente como degradava.
    """
```

### (módulo)

```
# (linha 1178)
    # ⚠️ PÚBLICAS PORQUE TÊM CHAMADOR DE FORA, e o `_` mentia. `ainda_vale` é
    # lida por `radio` (que a passa a `song_store.famosas_de`) e por duas
    # decisões de `fama_sweep`; `grava_o_rank_que_falta` é chamada por
    # `fama_sweep._carimba_o_rank`. Um nome privado com quatro chamadores
    # externos esconde a dependência de quem lê o módulo, e foi o que fez
    # procurar o dono desta regra terminar em `song_store` três vezes.
```


---

## `home/discovery/station_pool.py`

### (módulo)

```
# (linha 1)
"""Permanent station pools — the fix for the quota ceiling.

THE PROBLEM
===========
The YouTube Data API grants 10,000 units/day, and a search costs 100. That is
**100 searches per day for the entire user base**, and a single radio refill
fans out 4-8 of them. So roughly 12-25 station starts exhaust the product for
everyone, for the rest of the day. One user listening for an evening can
consume the global quota.

Measured in production before this module existed: 11 rows in the permanent
resolution index after months of traffic. That index only records a track
resolved from a NAMED song ask, and station seeds are open-ended by
construction ("top hits", "best rock songs"), so the biggest consumer of
quota cached nothing at all and re-paid full price on every refill, forever.

THE INSIGHT
===========
**The seed space is small and bounded.** A station is built from ~4 seed
strings, and the product serves on the order of 50 genres — so roughly 200
distinct seed strings cover every station it will ever play. Resolving all of
them costs ~20,000 units: two days of quota, ONCE. After that a station start
is a DynamoDB read.

    PK = HOME#STATION   SK = <normalised seed>|<country>|<lang>
        → { envelopes: [...], resolvedAt, refreshedAt }

Storage for the whole catalogue is ~2 MB (under a cent a month), and a station
start costs ~1 RRU. That is the trade this codebase already makes deliberately
elsewhere: spend DynamoDB, which is ~1000x cheaper, to buy back the resource
that actually caps the product.

WHY NOT JUST A LONGER TTL ON search_cache
=========================================
Different jobs, and the distinction matters. `search_cache` stores a ranked
fan-out for ONE query and must expire, because ranking changes and new
releases appear. A station pool is a *playlist* — a set of tracks that are
still good tomorrow. Stretching the search TTL would also keep serving stale
RANKINGS for named song asks, which is the thing that TTL protects against.

STALENESS
=========
Pools are served immediately and refreshed in the BACKGROUND once past
`_REFRESH_AFTER_SECONDS`. The user never waits on quota, and quota never gates
a play. A pool that cannot be refreshed (quota tripped, API down) keeps
serving — a slightly stale station is enormously better than a silent one,
which is exactly what users get today when the quota runs out.

LIVENESS
========
A pooled video can die after it is stored — deleted, made private, or its embed
blocked — and this store has no TTL, so nothing here expires it.

An earlier version of this docstring claimed "liveness is handled separately and
for free by `youtube_oembed.filter_embeddable`". It was not: that function runs
inside `find_all` and appears nowhere in this module or in `radio.py`. A comment
described a protection that did not exist, which is worse than no comment,
because it stops the next reader looking.

What actually handles it is `forget()` below, driven by the client's
playback-failure report. That is the honest signal — a video id does not expire
on a clock, it stops working when the upload goes away, and the listener who
hits it is the only one who knows.
"""
```

```
# (linha 86)
# Bump when the shape of a stored pool changes, or when the ranker changes
# enough that previously-selected tracks would no longer be chosen.
#
# s2: the genre seed window went from 4 artists to 12 (index-first), and a
# per-artist admission cap landed. Every `s1` pool was BUILT from four artists,
# and pools are served preferentially with no TTL — so without this bump the
# fix would have been invisible on exactly the popular seeds people actually
# tap, and would have looked like it did nothing.
#
# s3: genre stations gained a per-artist FAME ranking, so the same pool now
# orders famous songs ahead of deep cuts. A cached pool is returned BEFORE the
# ranking runs (`radio.py` returns the cached batch ~80 lines above where fame
# is applied), so every s2 pool would keep serving "Earth Song" and "Lost In
# France" forever. Verified by reading the early return, not assumed.
# s4: an early version of the local-artist blend used an artist COUNT as its
# quality gate, and `american rock` / `dutch rock` return ten self-published
# strangers apiece — so a development run banked Chuxx Morris and Max Navarro
# into the shared `rock|us|en` pool. Pools are cross-user and never expire, so
# that junk would have been served to every US listener forever. The gate is
# now a listener count; this bump discards what the bad gate wrote.
#
# A POISONED UNION CACHE CANNOT HEAL ITSELF — fixing the writer does nothing
# for rows already written. Bump whenever the SELECTION rule changes, not only
# when the row shape does.
#
# s5: `artist_of` stopped reading a SONG title as an artist name, and compound
# tags like "rock anos 80" stopped falling through to the junk variation path.
# Both change WHAT GETS BANKED, and the s4 rows were written under the old
# rules — measured, they still hold "Milton Cardoso" and "Norte das Geraes
# Cultura" on the Milton pool, "Pele de Verão" and "Linda Juventude" on 14 Bis.
# s6: o mercado saiu da chave de um seed de ARTISTA (ver `pool_key`). Não é
# uma mudança de regra de seleção — é uma mudança de ENDEREÇO, e por isso o
# bump é obrigatório de um jeito diferente dos anteriores: as linhas antigas
# não estão erradas, estão inalcançáveis. `s5|metallica|||bg` tinha 19 faixas
# boas que nenhuma requisição do app pedia, porque o app pede `br|pt`.
#
# O que o bump custa: os pools de artista voltam a ser reconstruídos uma vez,
# pelo fan-out normal. O que ele evita é pior — deixar as `s5` no lugar faria o
# primeiro save gravar em `s6` enquanto o `purge_old_versions` recolheria as
# `s5`, e uma leitura no meio disso serviria o pool antigo de gênero por
# engano. Uma geração por vez é a única configuração que se lê com confiança.
#: s8: o ARTISTA passou a ser o artista, e não o canal.
#:
#: `_cap_por_artista` agrupava por `env.subtitle`, que no YouTube é o nome do
#: CANAL. Medido no pool de produção `s7|classic rock` (60 faixas):
#:
#:     contando por subtitle:   32 "artistas", máximo 6
#:     contando por artist_of:  16 artistas,   máximo 13
#:
#: Metade dos nomes era o MESMO artista sob rótulos diferentes, cada um com seu
#: próprio orçamento de 6 — o teto existia e não via o que contar.
#:
#: A CONTAMINAÇÃO É SISTÊMICA: 10 de 10 pools medidos têm canal-como-artista
#: (samba com 20, `pink floyd` repetindo 24x). E reescrever no lugar não basta
#: — a correção da rota de gênero trouxe Fleetwood Mac, Beatles, Queen e Stones
#: para dentro, e eles NUNCA entraram nos pools antigos. Só descartar e
#: reconstruir traz o cânone que sempre esteve no índice.
#:
#: Custo medido: `classic rock` = 0 buscas (20/20 do top já bancados); samba 2,
#: sertanejo 3, hip hop 13 — ~18 das 100 diárias, e só para estações ouvidas.
#:
#: s7: o teto por artista em pools de GÊNERO (`_MAX_POR_ARTISTA_GENERO`).
#: Sem o bump, os 8 pools dominados medidos em produção continuariam servindo —
#: uma poda no `save` corrige a ESCRITA, e um pool que ninguém reescreve nunca
#: passa por ela. E nem uma reescrita bastaria: quando o pool inteiro tem 2
#: artistas (flamenco) ou 3 (anos 90), nenhuma poda inventa variedade que não
#: está lá. Só descartar e reconstruir resolve.
```

```
# (linha 160)
# Cap the stored pool.
#
# DUZENTOS, E O NÚMERO É O ALVO DO PLANO, não um palpite sobre armazenamento.
# `plan.OVERSHOOT` diz que uma fila de 20 precisa de ~200 candidatos para
# sobreviver ao histórico, ao juiz e à deduplicação E ainda variar; guardar
# menos que isso torna a variação impossível por aritmética, não por falta de
# mecanismo.
#
# MEDIDO, e é o que mostra que o teto era o gargalo: com 39 faixas guardadas e
# 18 artistas distintos, `round_robin_by_key` pega ~1 faixa por artista e 18
# das 20 vagas ficam FORÇADAS — dois cliques do mesmo ouvinte compartilham 18
# faixas por construção, com qualquer semente e qualquer embaralhamento.
#
# CUSTO: ~401 bytes por faixa medidos numa linha real, então 200 são ~78 KB
# contra o limite de 400 KB por item do DynamoDB. O comentário anterior dizia
# "bounded so one row stays small" e escolhia 60 — folga que não estava sendo
# usada para nada.
```

```
# (linha 179)
#: Que FRAÇÃO do pool precisa ser da cena para a régua da posição média poder
#: aprovar uma escrita que perdeu cabeças.
#:
#: ⚠️ É O PISO QUE IMPEDE A RÉGUA NOVA DE VIRAR O DEFEITO QUE A ANTIGA EVITAVA.
#: Sem ele, "melhorou a posição média" aprovaria um pool de um artista só —
#: `s1|elvis presley|us|` com 39 faixas de UM nome já aconteceu neste produto.
#:
#: ⚠️ E É RELATIVO PORQUE UM PISO ABSOLUTO É OVERFIT À CENA GRANDE. A primeira
#: versão exigia DOZE faixas da cena, copiando `scorecard._CANONE`, e medido
#: contra os pools reais isso BLOQUEAVA `qawwali`, que tem 8 — a régua nunca
#: aprovaria uma escrita ali, por melhor que fosse. Uma cena pequena não é uma
#: cena ruim, e é exatamente o repertório que este produto existe para alcançar.
#:
#: Um décimo: samba precisa de 20 de 200, qawwali de 3 de 37. A mesma regra,
#: proporcional ao que cada cena tem.
```

```
# (linha 196)
#: Fração do elenco que uma escrita pode custar mesmo melhorando a cena.
#:
#: Aprofundar um canônico empurra alguns artistas de UMA faixa para fora do
#: teto — medido em `samba`, 155 para 147, ou 5%. Isso é o preço esperado. Um
#: terço do elenco não é: seria a concentração que a guarda existe para evitar.
#: DEZ = até 10% do elenco por escrita.
```

```
# (linha 204)
# JUDGE ON WRITE, NOT ON READ. Measured over 48h in production: 46% of stations
# (38 of 81) were served straight from a pool, and the pool path never reached
# `radio._ranked` — so the model that exists to keep countdown videos and
# interviews out of a station never saw the tracks that reach listeners MOST
# often. The live `s1|queen||` pool held "Top 10 Famous Songs by Queen",
# "EVERY QUEEN SONG RANKED!" and "Freddie Mercury's Most Iconic Interview
# Moments", served on every visit, because they were banked before the judge
# existed and nothing re-examined them.
#
# A track enters a pool ONCE and is read many times, so this is also the
# cheaper place: 33 saves vs 44 judge runs per 48h, and the read path stops
# calling a model at all. One batched call is ~$0.000024 per 50 titles.
#
# The verdict is stored beside the envelopes rather than ON them: `MediaEnvelope`
# is the public API response model, and an internal quality verdict has no
# business on the wire.
```

```
# (linha 222)
# WHICH IDS HAVE A VERDICT AT ALL — not the same as which were rejected.
# Storing only the rejects makes every ACCEPTED track look unjudged, so each
# save re-judges the whole pool and the cost never converges. Caught by a
# re-save assertion: the second save of an unchanged pool re-judged 2 of 4.
```

### pool_key

```
# (linha 236)
    """Key for one station pool.

    `country` and `lang` are in the key **only for a GENRE seed**, and that
    asymmetry is the whole point — the docstring used to justify them with a
    genre example ("a Brazilian sertanejo station and a US one are different
    stations") while applying them to every seed, including artists.

    AN ARTIST IS NOT MARKET-SPECIFIC. Metallica's catalogue is the same band
    in Brazil and in the US. Keying an artist pool by market does not describe
    a different station; it just splits one station into as many empty copies
    as there are markets. Measured in production, and it is why the founder
    kept reporting short queues:

        seed              pedido br/pt    o que existia
        metallica              0               19
        iron maiden            0               17
        raul seixas            0               26
        the cranberries        0               34
        pagode                43                0   <- gênero, e o único que servia

    Every artist pool held 17-34 tracks under a key **no app request ever
    asked for**, so a queue that should have been 20 came back 0-7 and always
    from a single artist. `pagode` worked precisely because a genre pool KEEPS
    the market, and the app asks for it with one.

    ⚠️ `background_capable` SAIU DA CHAVE, e o custo de ter ficado foi grande.
    O texto anterior dizia que ela "tem de" ficar, e o argumento era bom
    enquanto a flag era uma ESCOLHA do ouvinte: sem a variante, quem pediu áudio
    licenciado ou lia um pool só-YouTube (a escolha não fazia nada) ou escrevia
    um pool licenciado servido a quem não pediu.

    Só que o cliente passou a mandar `true` FIXO — `api.ts` explica por quê,
    "nobody would knowingly choose the version that STOPS when the phone locks".
    Sem escolha não há ninguém a proteger, e a variante virou só uma divisão.

    E ela não filtrava nada. Medido nos pools vivos:

        s8|forro|br|pt         200 faixas | 200 youtube (100%)
        s8|samba|br|pt         200 faixas | 200 youtube (100%)
        s8|classic rock||en    186 faixas | 186 youtube (100%)

    586 de 586 — o mesmo que `api.ts` já media ("6,762 of 6,762 stored
    candidates are YouTube"). Dois universos, zero faixas de diferença.

    O QUE ISSO CUSTAVA AO OUVINTE, visto no app: `forró` tinha 200 faixas no
    pool normal e 28 no `|bg`. O app web lê o `|bg`, então a fila vinha com 15
    faixas, seis "Confidências" e quatro "Quando a Chuva Passar" — enquanto
    três correções recém-publicadas davam 20 sem repetição no pool grande. As
    correções estavam certas; não tinham material.

    E a assimetria era pior que a divisão: o default do backend é `False`, então
    `/play`, a Alexa e a TV liam o pool GRANDE e o app de música lia o pequeno.
    Duas superfícies do mesmo produto com catálogos diferentes, sem que ninguém
    tivesse escolhido isso.

    A FLAG CONTINUA VIVA onde faz sentido: ela ainda relaxa o filtro de adapter
    em `radio.py`, então onde existir áudio licenciado ele sobrevive ao
    ranqueador. O que era errado era guardar essa preferência numa gaveta
    separada do catálogo.
    """
```

```
# (linha 296)
    # ⚠️ A LÍNGUA DA INTERFACE NÃO ENTRA NA CHAVE. NENHUMA.
    #
    # `lang` chega do cliente, e no app de música ele nasce em
    # `navigator.language` — a língua em que o TELEFONE está configurado. Isso
    # não descreve uma estação: `maracatu` é a mesma cena para quem tem o
    # aparelho em português e para quem tem em inglês. O que ela fazia era
    # partir o catálogo, e a metade errada era PIOR, não menor. Medido:
    #
    #     maracatu|br|pt            Chico Science & Nação Zumbi   (o cânone)
    #     maracatu|br|en            'Arrasta Ilha 2014'           (vídeo amador)
    #
    #     chanson francaise|br|pt   Aznavour, Gainsbourg
    #     chanson francaise|br|en   Aldebert, 'b0rdasse'
    #
    # A sobreposição entre as linhas partidas era de 0% a 8% dos artistas: a
    # língua não dividia o mesmo catálogo em dois, ela produzia uma BUSCA PIOR
    # e guardava o resultado para sempre. E o pool é cross-user, então o
    # telefone em inglês de uma pessoa passava a servir `Arrasta Ilha` a todo
    # aquele mercado.
    #
    # ⚠️ E POR QUE NÃO `stations.lang_for(country)`, que foi a minha primeira
    # correção e era OVERFIT: aquela tabela conhece 24 países, então a correção
    # valia no Brasil e desligava na Islândia, na Tailândia e em ~170 outros —
    # onde `lang_for` devolve `None` e a língua do navegador voltava a partir a
    # chave em quatro. Uma correção que funciona no mercado do fundador e falha
    # no resto do mundo é exatamente o overfit que este projeto recusa.
    #
    # O MERCADO FICA, porque ele descreve mesmo a estação: `sertanejo` no
    # Brasil e em Portugal são catálogos diferentes. A língua da interface,
    # não — e tirá-la vale para todo país sem precisar conhecer nenhum.
    #
    # ⚠️ ISTO NÃO É O MESMO QUE A CHAVE DO `search_cache`, que mantém `lang`
    # com razão: lá a resposta É a ordenação enviesada pela língua, e misturar
    # `pt` com `en` contaminaria buscas de música nomeada. O pool é outra
    # coisa — uma PLAYLIST de faixas boas amanhã — e o próprio `radio.py` já
    # diz que "relevanceLanguage is only a SOFT bias", com um fallback que
    # refaz a busca sem língua nenhuma.
```

### _judge

```
# (linha 340)
    """`(rejected_ids, answered_ids)` — which uploads are not a track a station
    can play, and which ones the model actually ANSWERED for.

    DUAS PERGUNTAS, e elas não são a mesma:

        `classify.non_song_indexes`   "isto é uma MÚSICA?"
        `recording_judge`             "é a gravação do PRÓPRIO artista?"

    ⚠️ A PRIMEIRA FALTAVA AQUI, e era por onde entrava o vídeo de compilação.
    Ela só rodava na COLHEITA, então tudo que chegava pela BUSCA nunca a
    encontrava — e buscar a frase do pedido no YouTube devolve exatamente
    isso. MEDIDO em `hits de 2010`, a fila inteira:

        Top 100 Songs From 2010 To 2020            610s
        DECADE OF POP • 100 Song Mashup            180s
        Guess The Popular Song from 2010 to 2020   472s   (um QUIZ)

    Nenhum sinal estrutural as vê: têm duração normal, não são livestream, e
    estão em canais de nome comum. `is_low_quality_track` corta em 45 min por
    uma razão medida (um teto de 15 apagava metade do repertório de khyal e
    qawwali), e essas passam folgadas por baixo dele. Só o SENTIDO as separa —
    é o que o próprio `search.py` já dizia.

    MEDIDO em 18 títulos, `non_song_indexes` acerta 18: marca as 10
    compilações e mantém as 8 músicas, incluindo 石川さゆり, Nusrat Fateh Ali
    Khan e Luiz Gonzaga. A regra vale em qualquer idioma, que é a propriedade
    que este projeto exige e que uma lista de palavras não tem.

    ⚠️ E O VEREDITO É GRAVADO, então isto não custa nada na LEITURA: uma faixa
    é julgada uma vez na vida. As duas perguntas entram no mesmo conjunto de
    rejeitados porque a fila trata as duas igual — não toca.

    RETURNING WHAT WAS ANSWERED IS NOT OPTIONAL. A failed chunk returns no
    rejects, so treating "no rejects" as "judged and clean" would record those
    tracks as permanently examined and never look at them again — a model
    outage would silently whitelist junk forever. Measured for real: a Groq 429
    (daily token cap, 99,840 of 100,000) returned empty for an hour, which is
    indistinguishable from a clean pool unless the caller is told.

    FAILS OPEN, like every other model call in this codebase. An outage that
    rejected tracks would silently narrow every station it touched; one that
    accepts them costs a few countdown videos in a pool that a later save
    re-judges. Same direction as `recording_judge` and `classify`.

    DELEGATES THE CHUNKING. `judge_titles` splits the list into batches the
    model is accurate at and reports which indexes it actually answered for —
    this used to duplicate that loop, and duplicated loops drift.
    """
```

```
# (linha 389)
        # ARTIST INCLUDED. A `- Topic` upload's title is the bare song name
        # ("TEA", "Terminator"), which the judge cannot tell from any other
        # video of that name — measured, it rejected 4 of 10 real songs that
        # way and 0 of 10 once the artist was attached.
```

```
# (linha 396)
        # WARNING, not info. `judge_titles` fails open per chunk, so "the model
        # is down" and "nothing to flag" look identical from here — and that is
        # not hypothetical: a Groq 429 (daily token cap) made this return
        # nothing for an hour while reading exactly like a clean pool.
```

```
# (linha 409)
    # ⚠️ "ISTO É UMA MÚSICA?" — a pergunta que faltava. Ver a docstring.
    #
    # FALHA ABERTA como todo o resto: `non_song_indexes` devolve conjunto
    # vazio em QUALQUER erro, então uma queda do modelo não estreita a
    # estação. E ela não marca nada como `respondido`, porque uma queda não é
    # um veredito — a próxima escrita re-pergunta.
```

### _decode

```
# (linha 438)
    """One stored row -> (envelopes, rejected ids, examined ids).

    THE ONLY DECODER. `load` and `save` need different VIEWS of the same row —
    load hides rejected tracks, save must still see them or its merge re-adds
    them forever — but they must not disagree about what the row SAYS. Two
    decoders is how this codebase previously ended up with two `_fold`s that
    disagreed on 28% of the index.
    """
```

### load

```
# (linha 479)
    """Return `(envelopes, is_stale)` for a station, or None when unknown.

    `is_stale` tells the caller a background refresh is worthwhile. It is
    never a reason to withhold the pool: serving a two-week-old station
    beats serving nothing, and "nothing" is what the user gets today once
    the shared quota trips.

    Never raises — a storage failure degrades to a cache miss, which costs
    quota but keeps the station playing.
    """
```

```
# (linha 502)
    # DROP WHAT THE JUDGE ALREADY REJECTED. Pure set membership — no model call
    # on the read path, which is the whole point of judging at write time.
    #
    # A row written before this existed has no verdict list, so nothing is
    # dropped and the pool behaves exactly as it did; its next `save` judges it.
    # That is deliberate: the alternative, treating "unknown" as "junk", would
    # empty every existing station on deploy.
```

```
# (linha 511)
        # ⚠️ O VEREDITO VALE MESMO QUANDO ELE REPROVA TUDO, e o `if kept:` que
        # morava aqui dizia o contrário: com o juiz reprovando 100% do pool, o
        # descarte era PULADO e as 13 faixas reprovadas eram servidas inteiras.
        #
        # MEDIDO na linha viva de `hits de 2010` — 13 envelopes, 13 em
        # `notTheRecord`, e a fila saía com vídeo de compilação do começo ao
        # fim ("Top 100 Songs From 2010 To 2020", "Guess The Popular Song",
        # "DECADE OF POP • 100 Song Mashup"). O juiz acerta esses títulos 5 de
        # 5 e acerta "Asa Branca" e "Eye Of The Tiger" 3 de 3: a inteligência
        # existia, estava gravada, e o ramo do "tudo reprovado" a ignorava.
        #
        # O comentário antigo — "um pool mal julgado ainda é melhor que
        # silêncio" — vale para um pool PARCIALMENTE ruim, e se inverte quando
        # ele é 100% lixo: aí servir é pior que não servir. E não há silêncio
        # nenhum, como o próprio comentário dizia sem tirar a conclusão: o
        # chamador lê `None` como "gaste cota", que é a resposta certa.
```

```
# (linha 532)
    # HOW MANY THE JUDGE REMOVED, reported so the caller can tell a genuinely
    # NICHE pool from a GUTTED one. `radio` serves a pool when it holds
    # "everything this seed will ever yield" (`len(fresh) >= len(stored)`),
    # which was right before verdicts existed — and became a trap after. A
    # `jazz|br` pool of 3 livestreams minus 2 rejections is 1 track, and that
    # 1 satisfied the check, so a one-track station was served as complete and
    # the pool could never grow. Measured live: `stored: 1, usable: 1`.
    # ⚠️ E O QUE O ÍNDICE REPROVOU TAMBÉM SAI, não só o veredito desta linha.
    #
    # São DOIS livros e eles não se falavam: acima filtra-se o `notTheRecord`
    # do próprio pool; o índice guarda o dele em `HOME#SONG`. Uma faixa que o
    # juiz reprovou lá continuava tocando aqui, porque o pool congela o
    # envelope no dia em que foi escrito e nunca mais pergunta ao banco.
    #
    # MEDIDO nos 74 pools vivos: 430 de 3.241 envelopes (13,3%) já estavam
    # reprovados no índice — "ANOS 80 | 100 MÚSICAS ROMÂNTICAS" servindo em
    # `anos 80 internacional`, Madonna duplicada em `anos 80`, e o
    # "Martin Garrix - Animals" que abriu uma estação de `classic rock`.
    #
    # CUSTA 0,13s para 115 chaves (medido), contra os 2,5s do `/play` — e o
    # `load` já gasta 0,59s. Uma falha de leitura devolve conjunto vazio e o
    # pool sai como antes: o filtro é um ganho, nunca um portão.
```

### (módulo)

```
# (linha 586)
# WHY THERE IS NO SIZE FLOOR HERE ANY MORE
# ========================================
# There was one: `_MIN_POOL_SIZE = 30`, rejecting a thinner pool on load AND
# refusing to write one on save. Both directions together made it a trap — a
# seed yielding 21 could never reach 30, and the 21 already stored could never
# be read. Measured on the live table, SIX of sixteen pools were discarded on
# every single request:
#
#     DISCARDED  sertanejo|br|      21 tracks / 13 artists
#     DISCARDED  pagode|br|         23 tracks / 17 artists
#     DISCARDED  rock classics|br|  17 tracks / 10 artists
#     served     rock classics|us|  37 tracks /  6 artists
#
# `save`'s docstring called `sertanejo|br` "a healthy pool" nine lines above
# the check that rejected it, which is how long a wrong constant can sit next
# to the evidence against it.
#
# Size was also the wrong QUESTION. `rock classics|us|en` passed with 37 tracks
# while holding 6 distinct artists — 24 of them Red Hot Chili Peppers — which
# is far less of a station than sertanejo's 21/13. Variety is what "station"
# means; length is not.
#
# The caller already decides this better, and knew how all along:
# `build_radio_batch` filters the pool against THIS user's exclusions and then
# asks `len(fresh) >= limit or len(fresh) >= len(stored)` — consumption-aware,
# and it already handles a pool that is small because the seed is genuinely
# niche rather than because a fan-out failed.
#
# What replaces the floor is `_at_least_as_varied` on the write path: refuse a
# capture that would leave the pool with FEWER distinct artists than it already
# has. That catches the failure the floor was reaching for (a degraded fan-out
# freezing into a permanent station) without also catching healthy small pools.
```

```
# (linha 629)
#: Quantos uploads da MESMA música do MESMO artista o pool guarda.
#:
#: Dois, e não um: uma gravação de estúdio e uma ao vivo do mesmo artista são
#: registros diferentes, e o pool é a fonte de onde a fila escolhe — cortar
#: para um aqui tiraria da fila uma escolha que ela sabe fazer.
#:
#: Mais que isso é desperdício de vaga: medido, o pool de `jazz` guardava NOVE
#: "Spanish Flea" em 29 faixas.
```

### _cap_por_artista

```
# (linha 643)
    """Nenhum artista passa de `cap` faixas, preservando a ordem recebida.

    A ordem importa: `_merge` devolve o mais novo primeiro, então quem é
    cortado é a cauda antiga do artista dominante, não a descoberta recente.
    """
```

```
# (linha 651)
        # O ARTISTA, NUNCA O CANAL — segunda ocorrência do mesmo bug que
        # `radio._dup_song` tinha, e a razão de um teto de 6 deixar passar 13.
        #
        # MEDIDO no pool de produção `s7|classic rock` (60 faixas):
        #
        #     contando por `subtitle`:   32 "artistas", máximo 6
        #     contando por `artist_of`:  16 artistas,   máximo 13
        #
        # Metade dos nomes era o MESMO artista sob rótulos diferentes
        # (`The Beach Boys`, `TheBeachBoysVEVO`, `ClassicVideos80s`,
        # `The Beach Boys - Topic`), então cada um tinha seu próprio orçamento
        # de 6 e ninguém somava. O teto existia e não via o que contar.
```

```
# (linha 665)
            # SEM ARTISTA NÃO HÁ COMO AGRUPAR, e descartar seria pior: perderia
            # material bom por falta de metadado. Uma única saída para os dois
            # ramos — a versão anterior testava `chave` duas vezes, e a segunda
            # tornava a primeira inócua (um mutante equivalente que a mutação
            # revelou).
```

```
# (linha 672)
        # ⚠️ O MESMO ATO, E NÃO SÓ A MESMA GRAFIA — a correção anterior parou
        # no meio do caminho.
        #
        # O comentário acima descreve este bug e diz tê-lo consertado com
        # `artist_key`, que dobra acento e caixa. Mas ele NÃO funde nome
        # contido, e é aí que a maior parte escapa:
        #
        #     Eurythmics / Eurythmics - Topic   `artist_key` ja fundia
        #     Buggles    / The Buggles          `artist_key` NÃO funde
        #
        # MEDIDO nas linhas guardadas: `new wave` tem 39 nomes distintos e 11
        # PARES que `identity.mesmo_ato` reconhece como o mesmo ato; `samba`
        # tem 162 nomes e 78 pares. Cada nome ganhava seu próprio orçamento de
        # `cap` faixas e nenhum somava, então o pool ficava raso — 28 dos 38
        # artistas de `new wave` com 1-2 faixas, média 2,1 — enquanto o ÍNDICE
        # tinha 208 faixas dos MESMOS artistas contra 56 no pool.
        #
        # E a fila herdava o defeito: `round_robin_by_key` dá uma vaga por
        # NOME, então cada duplicata roubava uma vaga de material real.
        #
        # `mesmo_ato` é a mesma regra que `_dup_song` e
        # `_uma_musica_por_artista` já usam — ela NÃO funde intérpretes
        # diferentes (`Grupo 5`/`Américo` continuam separados).
```

### _merge

```
# (linha 707)
    """Union of what is known and what was just found, newest first.

    NEWEST FIRST so a refresh surfaces new material rather than burying it
    under a pool that is already deep.

    Deduped on `song_key` as well as id, because the official video and the
    `- Topic` audio of one recording are two ids and one song — an id-only
    union would let a pool fill with the same recording and present it as
    variety, which is the exact thing this pool exists to provide.
    """
```

```
# (linha 717)
    # ⚠️ O GUARDADO PASSA PELO PORTÃO ESTRUTURAL, e é isto que deixa um pool se
    # CURAR. Um filtro novo só valia para o que chegava: o que já estava
    # gravado atravessava toda escrita futura intacto, para sempre, num pool
    # que é permanente e compartilhado por todos os usuários.
    #
    # MEDIDO em `hits de 2010`, cujo pool tinha 10 de 10 faixas assim:
    #
    #     Top 100 Songs From 2010 To 2020            610s
    #     Guess The Popular Song from 2010 to 2020   472s   (um QUIZ)
    #     2010s Summer Mix ~Nostalgia Playlist     2.074s
    #
    # A escrita da vez trazia 1 faixa boa e `_merge` devolvia as 10 velhas
    # junto — `entraram: 1, apos_merge: 10`.
    #
    # ⚠️ E SÓ O PORTÃO ESTRUTURAL, nunca um juízo de conteúdo. `isLive` e
    # duração são universais; re-julgar aqui apagaria o que o modelo já
    # aprovou e devolveria o problema de sempre — abstenção virando rejeição.
```

### _corta_preservando_artistas

```
# (linha 759)
    """As `teto` faixas que cabem, SEM perder artista enquanto houver vaga.

    ⚠️ O CORTE POR POSIÇÃO ERA O QUE CONGELAVA O POOL. `merged[:_MAX_POOL]`
    cortava a cauda, e como `_merge` ordena do mais NOVO para o mais velho, os
    artistas descobertos primeiro — que numa cena madura são os canônicos —
    eram os primeiros a sair. Aí a guarda de variedade logo abaixo via a queda
    de artistas e RECUSAVA a escrita inteira, culpando quem estava entrando.

    MEDIDO em `samba`: pool em 200/200 com 128 artistas, e as quatro escritas
    de Seu Jorge (27 faixas no índice), Martinho da Vila (28), Adoniran (25) e
    Beth Carvalho (15) foram todas recusadas — `merged_artists=125` contra
    `stored_artists=128`. Um pool cheio nunca mais aceitava um canônico.

    ⚠️ A ORDEM É POR RODÍZIO DE ARTISTA, e isso não é preferência estética: é o
    que faz o corte deixar de escolher POR IDADE e passar a escolher POR
    COBERTURA. Primeiro uma faixa de cada artista, depois a segunda de cada, e
    assim por diante — então o que sai é sempre a N-ésima faixa de alguém que
    já tem N-1, nunca o único registro de um artista.

    Sem constante de estilo: o rodízio usa o número de artistas que a cena
    trouxe, seja 1 (catira) ou 128 (samba). Uma cena de um artista só continua
    cabendo inteira, porque não há outro artista para revezar.
    """
```

### _so_o_que_falta_resolver

```
# (linha 811)
    """As faixas com o artista resolvido, PAGANDO SÓ PELAS NOVAS.

    `_com_artista_resolvido` é uma chamada de modelo POR FAIXA (o lote foi
    medido e recusado: ver o cabeçalho de `artist_of_upload`), e era o degrau
    mais caro do refresh — 5,7s dos 8,9s medidos em forró, contra 0,9s de
    busca. Um terço das faixas de um fan-out já está no pool (medido: 24 de
    73), e a resolução é propriedade do UPLOAD, não deste save.

    ⚠️ E O NOME JÁ RESOLVIDO É REAPLICADO, não apenas preservado. O `subtitle`
    que chega do fan-out é o nome do CANAL, então deixar a faixa como veio
    desfaria a resolução paga num save anterior e devolveria `Indie Records`
    ao lugar do artista — invisível para a fama e contado como um artista
    distinto que não existe.
    """
```

### _com_artista_resolvido

```
# (linha 845)
    """As mesmas faixas, com `subtitle` trocado pelo ARTISTA quando se sabe.

    ABSTENÇÃO MANTÉM O ORIGINAL. Um `None` do resolvedor cobre dois casos que
    devem ser tratados igual — o modelo falhou, ou o modelo não soube dizer — e
    em ambos escrever um palpite num índice compartilhado é pior que manter o
    nome do canal, que ao menos é verdadeiro sobre quem publicou.

    NUNCA LEVANTA: sem resolvedor, o pool grava como gravava hoje.
    """
```

```
# (linha 864)
    # ⚠️ A RESPOSTA DO MODELO PASSA PELO LAST.FM ANTES DE VIRAR VERDADE.
    #
    # O modelo lê `(título, canal)` e nomeia o artista. Mas em português as
    # duas ordens de título convivem — "ARTISTA - MÚSICA" e "MÚSICA - ARTISTA"
    # — e sem o canal no título não há desempate. MEDIDO nesta base:
    #
    #     ("Xangai - Pequenina", "Kuarup Produtora")  -> 'Pequenina'
    #     ("Xangai – Kukukaya",  "Kuarup Produtora")  -> 'Kukukaya'
    #
    # O nome da MÚSICA gravado como artista, e o índice não tem TTL: ficou
    # `s1|pequenina|xangai` para sempre, para todos os usuários.
    #
    # ⚠️ A PERGUNTA É LOCAL, NUNCA DE POPULARIDADE. `performs_track` responde
    # "esta gravação existe neste catálogo?" — 14/14 genuínos e 10/10
    # impostores num holdout de 28, e deliberadamente nada sobre audiência. Um
    # piso de ouvintes aqui seria o filtro de idioma que a invariante 2 proíbe.
    # MEDIDO, incluindo não-anglófono:
    #
    #     performs_track('Pequenina','Xangai')        False  <- a inversão
    #     performs_track('Xangai','Pequenina')        True
    #     performs_track('石川さゆり','津軽海峡冬景色')       True
    #
    # ⚠️ DUAS AFIRMAÇÕES POSITIVAS PARA TROCAR, e é isso que protege a cauda:
    # só inverte quando o Last.fm diz que a ordem do modelo NÃO existe E que a
    # invertida existe. Silêncio, erro ou dúvida mantêm o que o modelo disse —
    # a mesma regra de abstenção do docstring acima.
    #
    # Custo: zero cota do YouTube (Last.fm, cache de 7 dias) e roda na ESCRITA,
    # que não tem o prazo de 2,5s da fila.
```

```
# (linha 902)
            # ⚠️ SOBRESCREVER UM NOME EXIGE CORROBORAÇÃO; MANTER NÃO.
            #
            # `_ordem_confirmada` só pergunta pela INVERSÃO (A↔B). Ela não
            # pergunta se a resposta do modelo tem qualquer apoio no catálogo,
            # e MEDI o custo disso rodando `repair_artists` contra o pool vivo:
            # três nomes trocados, e o catálogo não confirmava NENHUM dos três:
            #
            #     'Lukkas'  -> 'Luiz Gonzaga'   (faixa é "Lukkas, Luiz Gonzaga")
            #     'Piseiro' -> 'Gustavo'        <- o primeiro nome de um remixer
            #     'EUCALOL' -> 'Estampas'       <- um PEDAÇO do título da música
            #
            # As duas últimas são piores que o que havia antes, e iam para um
            # índice sem TTL, compartilhado por todos os usuários.
            #
            # ⚠️ E A REGRA É ASSIMÉTRICA DE PROPÓSITO — exigir corroboração
            # para MANTER apagaria mais verdade que ruído. MEDIDO no mesmo
            # pool: só 19 de 45 atribuições são corroboradas, e entre as 26
            # restantes estão `Falamansa`, `Marina Elali`, `Clara Nunes &
            # Sivuca` e `Humberto e Ronaldo` — todas CERTAS. O Last.fm não
            # cataloga ao vivo, medley, remix nem dupla. Um gate simétrico
            # seria a régua de catálogo que a invariante 2 proíbe.
            #
            # Então: sem apoio para o novo nome, o que já estava fica. O
            # modelo precisa de uma segunda fonte para REESCREVER identidade,
            # nunca para confirmá-la.
```

### _com_a_ordem_do_gravado

```
# (linha 956)
    """As mesmas faixas, com a ordem do `subtitle` JÁ GRAVADO conferida.

    O passo de resolução por modelo só confere a ordem quando o modelo propõe
    nome diferente do gravado — e numa linha já invertida ele ECOA o nome
    errado, então aquele ramo nunca corre. Esta função faz a pergunta sobre o
    que está no disco, que é o único jeito de uma linha velha se curar.

    ⚠️ RODA SÓ NO REPARO, nunca na escrita quente. Na escrita o `subtitle` que
    chega é o nome do CANAL (`Kuarup Produtora`), e perguntar "este canal canta
    esta música?" é outra pergunta — a que `_com_artista_resolvido` já faz com
    o modelo. Aqui o `subtitle` já passou por aquilo e é um nome de artista.

    NUNCA LEVANTA: `_ordem_confirmada` devolve o nome gravado em qualquer
    dúvida, erro ou silêncio do provedor.

    ⚠️ ISTO MUDA A CHAVE DA FAIXA, E ISSO É O GANHO — não um efeito colateral.
    `fame.chave_de` deriva a chave do artista, então curar o nome faz o pool
    pedir `s1|xangai|pequenina` onde o índice guarda `s1|pequenina|xangai`.
    MEDIDO nas 4 linhas reais: a chave VELHA guardava `verdict: 'funda'` —
    a faixa estava rebaixada para sempre sob um artista que não existe. Sem a
    linha nova, `fame.ainda_vale` devolve `False` e a música volta para a fila
    de perguntas, agora julgada como `Xangai`, que é um cantor de verdade.

    As linhas velhas ficam ÓRFÃS no índice (verificado: nenhuma faixa do pool
    produz mais aquelas chaves) e são deixadas de propósito: o índice não tem
    TTL, apagar veredito guardado não se desfaz, e órfã inerte custa bytes.
    """
```

### _o_catalogo_apoia

```
# (linha 1005)
    """O catálogo confirma que ESTE artista tem ESTA gravação?

    ⚠️ ABSTENÇÃO É `False` AQUI, e isso só é seguro porque quem chama usa a
    resposta para decidir se SOBRESCREVE um nome que já existe — nunca para
    apagar um. Um erro de rede, uma cena mal catalogada ou um silêncio do
    provedor fazem a identidade gravada ficar como está, que é o lado certo
    de errar num índice sem TTL e compartilhado.
    """
```

### _ordem_confirmada

```
# (linha 1026)
    """`artista`, ou o título se o Last.fm disser que a ordem está invertida.

    Ver o bloco de comentário em `_com_artista_resolvido`, que mede o defeito.
    Devolve `artista` em qualquer dúvida — abstenção nunca inverte.
    """
```

```
# (linha 1034)
    # ⚠️ A GRAFIA DO TÍTULO, não a dobrada. `clean_title` normaliza para
    # comparar (minúsculas, acento dobrado) e gravar isso trocaria
    # "Xangai" por "xangai" no índice compartilhado — o nome do artista é
    # para ser lido por gente. Recupera a forma original do título cru.
```

### _mede_a_cena

```
# (linha 1060)
    """`(quantas FAIXAS da cena, posição média delas)` — a régua do pool.

    ⚠️ CONTAR ARTISTAS DISTINTOS TRATA "TROCAR UM OBSCURO POR PROFUNDIDADE DE UM
    CANÔNICO" COMO PERDA, e é por isso que a guarda de variedade precisa de
    outra régua.

    MEDIDO num refresh REAL de `samba` com quatro sementes canônicas: 103
    faixas buscadas e ZERO entraram. As quatro escritas recusadas com
    `merged_artists=148` contra `stored_artists=155` — porque aprofundar
    Cartola empurra para fora da cauda os artistas de UMA faixa, e a contagem
    lê isso como perda de variedade.

    Com o pool cheio, aprofundar quem já está lá é aritmeticamente incompatível
    com uma guarda que só conta cabeças. Só passa quem traz artista INÉDITO —
    exatamente o oposto do que uma estação madura precisa.

    A posição na cena é o sinal que o produto JÁ usa para ordenar a fila
    (`radio.ordem_da_cena`), e ela responde a pergunta certa: trocar o artista
    da posição 90 por mais uma faixa de Cartola melhora o pool.

    ⚠️ E A CONTAGEM NÃO SOME — ela vira a segunda metade da regra. Um pool de 39
    faixas de UM artista já aconteceu neste produto, e a guarda existe por causa
    dele; a régua nova precisa recusar isso também.
    """
```

```
# (linha 1086)
        # ⚠️ POR FAIXA (gerador), NÃO POR ARTISTA (conjunto) — a primeira versão
        # errou aqui. Com o conjunto, aprofundar Cartola não muda nada: os
        # mesmos 59 atos e a mesma média 41.0 dos dois lados, porque a mudança
        # está em QUANTAS faixas cada um tem. Por faixa a diferença aparece:
        # 101 faixas da cena a 37.4 viram 102 a 37.0.
```

### _uma_musica_por_artista

```
# (linha 1103)
    """O pool sem a mesma música do mesmo artista ocupando várias vagas.

    O CASO, medido logo após um refil real de `jazz`:

        pool = 29 faixas | músicas distintas = 9

            9x  spanish flea       8x  my eyes adored you
            5x  this will be

    `save` filtrava por FAMA e limitava por ARTISTA — nunca por MÚSICA. Nove
    "Spanish Flea" do Herb Alpert passam pelos dois: todas famosas, todas do
    mesmo artista dentro do teto de 6.

    ⚠️ E ISSO SOBREVIVE A TUDO QUE VEM DEPOIS. A dobra na fila é a última
    defesa e não inventa variedade que o pool não tem: um pool de 9 músicas
    serve no máximo 9 distintas. Medido, a fila de `jazz` saiu com 20 faixas e
    SEIS cópias da mesma.

    ⚠️ NA ESCRITA, e não só na leitura: o pool é cross-user e sem TTL, então
    uma duplicata guardada hoje é servida a todo ouvinte seguinte para sempre —
    e as 20 vagas que ela ocupa são catálogo real que não entrou.

    ⚠️ O REPERTÓRIO CONTINUA VALENDO. O teto é por (artista, música): duas
    gravações de INTÉRPRETES diferentes são repertório legítimo, e a
    discografia de um artista passa inteira. O que não pode é o mesmo artista
    ocupar nove vagas com uma música só.

    ABSTENÇÃO PASSA INTACTA: sem tabela não há como saber qual é a música, e um
    palpite apagaria catálogo que o Last.fm não conhece.
    """
```

```
# (linha 1150)
            # ⚠️ A ABSTENÇÃO NÃO PODE SER CEGA AO MESMO ATO. Sem tabela o
            # Last.fm não sabe qual é a música, e essa abstenção está CERTA —
            # é o que protege catálogo que ele não conhece. Mas ela deixava
            # passar `Los Ecos de Beto Cuestas` E `Los Ecos` com o MESMO
            # título, e o pool é cross-user e sem TTL: a duplicata guardada
            # hoje é servida a todo ouvinte seguinte para sempre.
            #
            # Medido nos pools reais: samba 8 pares, forró 4, jazz 3, cumbia 2.
            #
            # `identity.mesmo_ato` sem tabela cai na prova por TOKENS, que é
            # justamente a que funciona quando o provedor não sabe — e ela não
            # funde intérpretes diferentes (`Grupo 5`/`Américo` passam).
```

```
# (linha 1173)
        # ⚠️ O MESMO ATO, PELA MESMA REGRA DOS DOIS LADOS.
        #
        # Este ramo chaveava por `(chave, musica)`, e `chave` vem de um
        # DICIONÁRIO (`nomes_canonicos`): ele só funde as grafias que o
        # Last.fm por acaso lista. O ramo da abstenção, logo acima, já usa
        # `identity.mesmo_ato`, que funde por TOKENS — e era o único a
        # enxergar `Nara Leão` e `Nara Leão, Chico Buarque` como um ato só.
        #
        # O EFEITO, contado nos 54 pools de produção: 289 de 2.878 vagas (10%)
        # são a mesma música repetida sob nomes de canal diferentes, e o ramo
        # com tabela via quase nenhuma — `bossa nova` tinha 64 de 71 faixas
        # aqui e o filtro cortava UMA.
        #
        # ⚠️ E O REPERTÓRIO CONTINUA PASSANDO, que é a razão de não usar um
        # teto por TÍTULO. Separando as 289 vagas: 88 são o mesmo ato (Nara
        # Leão 4x "João e Maria", Tom Petty 3x "Free Fallin'") e 201 são
        # intérpretes diferentes — "Windows" por Chick Corea, Gary Burton e
        # Joe Pass; "Espumas ao Vento" por Fagner, Ney Matogrosso e Marisa
        # Monte. Cortar por título apagaria as 201.
        #
        # Medido em 16 pares reais: `mesmo_ato` acerta 7 de 8 duplicatas e
        # 8 de 8 repertórios — ele erra para MENOS, nunca fundindo dois
        # intérpretes, que é o lado seguro de errar.
```

### _garante_linha_no_indice

```
# (linha 1212)
    """Toda faixa que entra no pool ganha LINHA no índice. Nunca levanta.

    ⚠️ O DEFEITO QUE ISTO FECHA — 72% DO QUE O APP SERVE NÃO EXISTIA NO ÍNDICE.
    MEDIDO nos pools vivos: 683 de 948 faixas eram ÓRFÃS, com envelope
    congelado e nenhuma linha atrás.

    Sem linha, a faixa não tem `listeners`, não tem veredito de fama e não tem
    nome real — e são exatamente os três que `_fame_score_of` lê. O ranking
    recebia `None` para todas e a fila saía NA ORDEM EM QUE O POOL FOI
    GRAVADO. Foi assim que uma estação de `cumbia` serviu "El Camarón Pelao"
    em quatro gravações (3, 54, 105 e 46 ouvintes) enquanto "Cómo Te Voy A
    Olvidar" faltava: nada dizia que uma valia mais que a outra.

    ⚠️ AS ÓRFÃS NASCEM DO DESENHO DA BUSCA, e ele está certo:
    `_dual_write_song` grava UMA chave por consulta com N candidatos dentro —
    "qual o melhor vídeo de X". Mas o pool guarda vários desses candidatos
    como faixas DISTINTAS, e as que não são a chave da busca nunca ganhavam
    linha. Quem conhece as duas visões é esta escrita.

    ⚠️ E É AQUI, NÃO NA LEITURA. O pool é cross-user e sem TTL: escrever uma
    vez serve todo ouvinte seguinte. A leitura tem 2,5s para a fila inteira e
    já recusa pagar por menos que isto.

    Custo: uma escrita por faixa NOVA, no mesmo lote em que o pool já grava.
    Zero cota do YouTube — nada aqui pergunta nada ao provedor.
    """
```

```
# (linha 1269)
        # ⚠️ O TÍTULO VAI CRU, e o contrato de `song_store.upsert` diz por quê:
        # *"artistRaw/titleRaw are stored verbatim so the row can be RE-KEYED if
        # the rule ever changes again."* É essa promessa que torna a chave
        # DERIVADA segura — ela permite reescrever a regra da chave sem orfanar
        # linha nenhuma, e foi o que fez a migração anterior custar zero unidade
        # de YouTube.
        #
        # Guardar aqui o título já dobrado fechava essa saída. MEDIDO no índice
        # vivo antes da correção: 3.283 linhas (19%) com `titleRaw` dobrado,
        # **2.742 delas escritas nos últimos 7 dias** contra 905 cruas na mesma
        # janela — 75% da escrita recente violava o contrato, e 190 linhas já
        # eram irrecuperáveis porque o `refresh_sweep` apagou a última cópia do
        # nome verdadeiro.
        #
        # A chave não perde nada: `song_key.parts` dobra internamente. Dobrar de
        # novo aqui era a dobra-dos-dois-lados que `song_key` existe para impedir.
```

```
# (linha 1301)
    # ⚠️ E AGORA A FAMA — A ÚNICA PERGUNTA QUE SOBROU, e ela é sobre a MÚSICA.
    #
    # As duas réguas que ficavam aqui mediam o artista ("é hit do PRÓPRIO
    # artista dela?", "é das mais conhecidas DESTE artista?") e foram apagadas:
    # MEDIDO, a razão entre a 10ª e a 1ª música do MESMO artista vai de 0,9%
    # (Vanilla Ice) a 67% (Beatles), então nenhum corte separa quem tem UMA
    # famosa de quem tem dezenas.
    #
    # Quem responde é `reconhecimento`, e a pergunta não menciona intérprete:
    # "uma pessoa da cultura desta música a reconheceria?".
    #
    # ⚠️ AQUI, E NÃO NA LEITURA. Uma faixa é julgada UMA VEZ NA VIDA: o
    # veredito vai para a linha da música e toda fila seguinte o lê de graça.
    # A leitura tem 2,5s para a fila inteira e não pode pagar isto — é a mesma
    # razão que já põe `_judge` e `_garante_linha_no_indice` nesta escrita.
    #
    # ⚠️ E `vereditos_de` É QUEM SABE PERGUNTAR. Reimplementar o julgamento
    # aqui criaria a segunda grafia da mesma regra — o defeito que este projeto
    # registra em `one-rule-per-question` e que acabou de custar duas réguas.
    # Ela lê o que já está julgado, pergunta só o que falta, e GRAVA.
    #
    # ⚠️ FALHA ABERTA: sem veredito a faixa fica no pool sem o empurrão, nunca
    # apagada. Abstenção jamais vira reprovação — é o que preserva enka,
    # qawwali e fado quando o juiz cai.
```

```
# (linha 1328)
        # ⚠️ AS TABELAS VÃO JUNTO, e é o que torna o rank grátis. Elas já foram
        # montadas nesta escrita para decidir IDENTIDADE (dois nomes, um
        # artista); passá-las adiante grava, na linha da música, onde ela fica
        # no catálogo de quem a canta. Sem isto a fila teria de montá-las de
        # novo — 1,25s medidos contra os 2,5s que ela tem para tudo.
```

### save

```
# (linha 1356)
    """Persist a station pool. Returns `(rejected_ids, examined_ids, resolvidos)`.

    ⚠️ A ANOTAÇÃO DIZIA 2-TUPLA E OS TRÊS `return` DEVOLVEM 3. Só
    `radio.py` desempacota os três (`prejudged, judged_ids, resolvidos`); os
    outros três chamadores descartam o resultado, então a mentira não quebrava
    nada — ela só enganava quem lesse a assinatura para saber o que a função
    dá. `resolvidos` são os envelopes com o artista REAL já resolvido, que o
    chamador remapeia no pool para não reescrever o nome do canal.

    RETURNS THE VERDICTS so the caller does not pay for them twice. On the
    fan-out path `shareable` and the batch pool are nearly the same tracks, so
    judging here and again while ranking would be two calls for one answer.

    `examined_ids` is what a verdict is KNOWN for — a track absent from it was
    never judged, which is not the same as judged-and-kept. The caller needs
    that distinction to judge the remainder (catalogue rows never enter
    `shareable`) without re-judging everything.

    Best-effort — a failed write costs quota on the next refill, never
    correctness.

    MERGES rather than overwrites. Overwriting meant a refill that happened to
    return less REPLACED a richer pool, so a pool could shrink but never
    accumulate: `jazz|br` sat at 4 tracks indefinitely because every attempt to
    grow it either overwrote it or was refused outright. Union is how 21
    becomes 27 becomes 33.

    REFUSES A WRITE THAT REDUCES VARIETY. An earlier catalogue-only batch wrote
    `elvis presley|us|` with 39 tracks by ONE artist, and every later listener
    of that station read it instead of doing a real fan-out. No size check can
    catch that — 39 passes any floor — so the guard is on distinct artists.
    Because the merge is a union, this can only trigger when the incoming
    capture would dominate a pool that was previously more varied.
    """
```

```
# (linha 1396)
    # Read-modify-write. A concurrent refill can lose this race and overwrite
    # with its own union; that costs one refill's worth of newly-found tracks,
    # never correctness, and the next save merges them back in.
    #
    # READS THE RAW ROW, NOT `load`. `load` now hides tracks the judge rejected,
    # and a merge that cannot see them would treat every one as new, re-add it,
    # and re-judge it on every save — the pool would never converge and the
    # junk would reappear in the stored row forever.
```

```
# (linha 1412)
    # O ARTISTA, ANTES DE QUALQUER DECISÃO QUE DEPENDA DELE.
    #
    # O `subtitle` que chega aqui é o nome do CANAL, e três coisas logo abaixo
    # o leem como se fosse o artista: o cap por artista, a guarda de variedade,
    # e — depois, na leitura — a ordenação por fama e a rotação entre artistas.
    #
    # MEDIDO no pool de samba gravado em produção, o canal falha de dois jeitos:
    #
    #     ClaraNunes / BezerraDaSilva / johnlennon   o nome existe, colado
    #     Indie Records / Cleo Costa / Laura Manuel  o canal não é o artista
    #
    # Nos dois casos `performs_track` não confirma e `artist_top_tracks` não
    # acha a tabela, então a faixa é invisível para a fama e conta como um
    # "artista distinto" que não existe. Resolvido: 43 de 45 faixas ganharam
    # nome, e o número de artistas distintos caiu de 24 para 20 em samba — a
    # variedade que o pool reportava era em parte contagem de canais.
    #
    # AQUI E NÃO NA LEITURA porque o pool é cross-user e sem TTL: resolver uma
    # vez na escrita serve todo ouvinte seguinte de graça.
    # ⚠️ OS PASSOS SÃO O ÚNICO RASTRO DA ESCRITA. Sem eles o diagnóstico via
    # "entraram 60, guardaram 20" e a causa tinha de ser ADIVINHADA — que foi
    # como cinco diagnósticos errados nasceram numa sessão, todos inferindo
    # processo a partir de estado.
    #
    # Os dois degraus que mais cortavam eram as réguas de ARTISTA, e foram
    # REMOVIDAS: a escrita não julga mais fama. Ver o bloco em `fame.tables_for`
    # abaixo. Quem julga é `reconhecimento`, na linha da música.
    #
    # ⚠️ E `entraram` É CONTADO ANTES DOS FILTROS. A declaração ficava depois
    # deles, então o número já vinha filtrado e a primeira queda do funil era
    # invisível — o degrau some e a soma parece fechar.
```

```
# (linha 1449)
        # ⚠️ AQUI NÃO SE PERGUNTA MAIS FAMA, E A REMOÇÃO É O CONSERTO.
        #
        # Este bloco tinha dois portões, e os DOIS mediam o artista:
        #
        #     `_so_os_famosos`    "é um hit do PRÓPRIO artista dela?"
        #     `_so_as_conhecidas` "é das mais conhecidas DESTE artista?"
        #
        # A regra do produto é a oposta — *"artista nesse app não vale nada, a
        # gente pesquisa música famosa, não artista famoso"* — e nenhuma
        # posição dentro do catálogo de alguém responde isso. MEDIDO, a razão
        # entre a 10ª e a 1ª música do mesmo artista:
        #
        #     Cutting Crew    1,1%      Luiz Gonzaga   31,3%
        #     Vanilla Ice     0,9%      Queen          56,4%
        #
        # Não existe corte que aceite a 10ª do Queen e recuse a 10ª do Cutting
        # Crew: as populações se sobrepõem. Um artista de uma música só e um de
        # dezenas não cabem na mesma régua, e foi por isso que "Overture" (327
        # ouvintes) chegou a uma fila enquanto cânone era cortado.
        #
        # ⚠️ E O SEGUNDO PORTÃO ERA UM FILTRO ANGLÓFONO MEDIDO. Ele lia
        # `em_quantas_cenas`, e `fame._EM_QUANTAS_CENAS = 2` zera mercados
        # inteiros — Luiz Gonzaga 0, Amália Rodrigues 0, Fairuz 0 — enquanto os
        # Beatles guardam 95. Contagem de cenas mede quanto uma cena é
        # TAGGEADA no Last.fm, nunca o que as pessoas conhecem.
        #
        # Quem responde fama é `reconhecimento`, na linha da música, gravado
        # por `fame.vereditos_de` e lido pela fila. O pool guarda o ESTOQUE.
        #
        # ⚠️ E ISTO DEVOLVE 67 CHAMADAS AO LAST.FM POR ESCRITA: `em_quantas_cenas`
        # varre as 67 cenas do mundo para montar uma tabela usada num só corte.
```

```
# (linha 1486)
        # ⚠️ SEM ISTO O NOME NÃO EXISTE quando o lote chega vazio, e os dois
        # leitores abaixo (`_uma_musica_por_artista` e `_garante_linha_no_indice`)
        # quebram a escrita inteira. Um lote vazio é rotina: todo refil cujo
        # material já está no pool passa por aqui.
```

```
# (linha 1492)
    # ⚠️ O FUNIL DA ESCRITA, e ele é o que faltava para diagnosticar samba e
    # forró. São SETE filtros em sequência, todos rebindando o mesmo nome: uma
    # faixa que some entre o primeiro e o último não deixava registro nenhum de
    # qual a levou. Medido com `--funil`, `samba` tem o cânone 12/12 no ÍNDICE
    # e 8/12 no POOL — quatro canônicos se perdem AQUI, e até agora era preciso
    # simular o funil à mão para descobrir em qual degrau.
    #
    # Contagens, nunca decisões: nenhum filtro muda por causa deste dicionário.
```

```
# (linha 1540)
    # ⚠️ PERDER CABEÇA SÓ É PERDA SE A CENA NÃO MELHOROU.
    #
    # Aprofundar um canônico empurra para fora da cauda os artistas de UMA
    # faixa, e a contagem lê isso como regressão — medido, um refresh de
    # `samba` com 4 sementes canônicas buscou 103 faixas e ZERO entraram.
    #
    # A régua nova é a posição média na cena, que é o mesmo sinal com que a
    # fila já é ordenada: trocar o artista da posição 90 por mais uma faixa de
    # Cartola melhora o pool, e a contagem não vê isso.
    #
    # ⚠️ SEM A ORDEM, O COMPORTAMENTO É O ANTIGO. Sem `ordem_da_cena` (estação
    # de artista, ou chamador que não a tem) a contagem decide sozinha — a
    # guarda nunca fica mais frouxa do que era por falta de informação.
```

```
# (linha 1556)
        # ⚠️ E A CONTAGEM NÃO SOME: um pool de 39 faixas de UM artista já
        # aconteceu aqui, e a guarda existe por causa dele. `n_depois` é o piso
        # que impede a régua da cena de aprovar um pool concentrado demais.
        # ⚠️ TRÊS CONDIÇÕES, e a terceira é a que impede a régua nova de virar
        # o defeito que a antiga evitava. Verificado: um pool de 39 faixas de
        # UM artista entrando num pool de 20 tem média ÓTIMA (9.5 -> 3.3) e não
        # derruba a contagem — a régua sozinha o aprovaria.
        #
        # O teto por artista já barra esse caso hoje, mas depender disso é
        # depender de um filtro anterior continuar existindo. O limite de
        # perda declara a regra aqui: aprofundar o cânone custa poucas cabeças,
        # nunca um terço delas.
```

```
# (linha 1610)
    # ⚠️ TODA FAIXA QUE O POOL SERVE TEM DE TER LINHA NO ÍNDICE — sem ela não
    # há `listeners`, veredito de fama nem nome real, e são os três que
    # ordenam a fila. MEDIDO: 683 de 948 faixas nos pools eram órfãs (72%).
    #
    # ⚠️ DEPOIS DO JUÍZO E SÓ O QUE SOBREVIVEU. Gravar o rejeitado seria pagar
    # escrita para indexar compilação e cover — o pool já sabe quais são, e
    # esta é a primeira vez que essa informação existe no fluxo.
    # ⚠️ AS TABELAS VÃO JUNTO. Elas já foram montadas nesta escrita para decidir
    # IDENTIDADE, e `vereditos_de` as usa para gravar, na linha da música, onde
    # ela fica no catálogo de quem a canta — o sinal que separa hit de cauda
    # dentro de um artista. Montá-las na LEITURA custaria 1,25s dos 2,5s da fila.
```

```
# (linha 1633)
                    # OS COMPONENTES DA PRÓPRIA CHAVE, para que mudá-la seja um
                    # REWRITE e não um orfanamento.
                    #
                    # É a doutrina que `song_key.py` já enuncia — "a future
                    # change to the key RULE is a rewrite — read, re-key, write
                    # — not an orphaning... that is the property that made this
                    # migration cost zero YouTube units" — e ele a cumpre
                    # guardando `artistRaw`/`titleRaw`. Este store guardava só
                    # `seed`, então NÃO podia cumprir.
                    #
                    # ⚠️ E O CUSTO DISSO JÁ APARECEU: quando
                    # `background_capable` saiu da chave, as linhas `|bg`
                    # ficaram inalcançáveis com o catálogo dentro. Medido: 64
                    # faixas presas, das quais 41 de `classic rock` contra 34
                    # na linha viva — mais da metade do catálogo daquela
                    # estação, invisível, e cada faixa custou busca do balde de
                    # ~100/dia.
                    #
                    # Com estes três campos, a mesma situação vira uma
                    # migração: ler a linha, recalcular a chave pela regra
                    # nova, escrever. Zero cota.
```

### forget

```
# (linha 1684)
    """Drop one dead video from every stored pool for this seed.

    THE OTHER HALF OF THE PLAYBACK-FAILURE REPORT. `song_store.forget_candidate`
    cleans the resolution index, which is what a SEARCH result comes from. A
    station track comes from here — and nothing cleaned it, so a video that died
    after being pooled was served, skipped, and served again on every visit, to
    every listener, indefinitely. This pool has no TTL by design.

    ACROSS MARKETS. The same seed is stored per country/language
    (`sertanejo|br|pt`, `sertanejo|us|en`), and a deleted upload is dead in all
    of them, so the id is removed wherever it appears rather than only from the
    row the reporter happened to read.

    Never raises: a failed eviction costs a repeat of the same skip, never the
    request. Returns how many pools changed, so the caller can log an eviction
    truthfully rather than claim one that did not happen.
    """
```

### purge_old_versions

```
# (linha 1730)
    """Apaga os pools escritos sob uma versão de schema anterior.

    POR QUE ISTO EXISTE, e por que é uma função em vez de um script de uma vez.
    O bump de `_POOL_VERSION` é o mecanismo de invalidação deste store — ele não
    tem TTL "by design", então trocar o prefixo é o que faz uma regra de seleção
    corrigida valer. Mas trocar o prefixo só torna as linhas antigas
    INALCANÇÁVEIS; nada nunca as recolheu.

    Medido antes desta função existir, cinco bumps depois:

        s1   82        <- 69% da tabela, órfão desde o primeiro bump
        s2    3
        s3    6
        s4   18
        s5    9        <- a única versão que alguém consegue ler

    109 de 118 linhas eram lixo permanente. Um script de uma vez limparia isso
    e o sexto bump recriaria o problema no mesmo dia — por isso a limpeza mora
    ao lado da constante que a causa.

    CUSTO: centavos por mês. **Isto é higiene de armazenamento e NUNCA um
    evento de quota** — nenhuma busca do YouTube é tocada, nem o pool de 10.000.
    O ganho real é que a próxima pessoa a ler esta tabela vê o que o produto
    serve em vez de cinco gerações sobrepostas.

    `limit` existe porque a exclusão é por item: um bump depois de meses de
    tráfego pode deixar milhares de linhas, e uma varredura que tenta todas de
    uma vez é morta no meio do caminho pelo teto do Lambda. O resto sai na
    execução seguinte — não há pressa, as linhas já são invisíveis.

    Nunca levanta: uma limpeza que quebra a varredura que a hospeda é pior que
    uma limpeza que não roda.
    """
```

### repair_artists

```
# (linha 1795)
    """Reescreve o `subtitle` dos pools JÁ GRAVADOS com o artista de verdade.

    POR QUE UM REPARO, E NÃO UM BUMP DE VERSÃO. Trocar `_POOL_VERSION` invalida
    tudo e é grátis — mas descarta 300 faixas já julgadas, e cada estação fria
    volta a pagar de 4 a 8 buscas do balde de 100 CHAMADAS/dia do produto
    inteiro. Aqui o conteúdo está certo; só o NOME de quem canta está errado.

    POR QUE ISTO É SEGURO, dado o histórico. Este projeto registrou que
    re-buscar atribuições piora: numa correção anterior, metade das respostas
    frescas voltou errada e 77 atribuições foram APAGADAS em vez de reescritas.
    Aquilo era outra operação — perguntar de novo "quem é famoso por este
    título?" a uma fonte que responde por popularidade global.

    Isto pergunta "quem canta ESTA gravação?", mostrando canal e título, e a
    abstenção mantém o nome atual. Um nome nunca é substituído por um palpite.

    NUNCA LEVANTA e é IDEMPOTENTE: rodar duas vezes não muda nada na segunda,
    porque o resolvedor devolve o mesmo nome que já está gravado.
    """
```

```
# (linha 1834)
        # ⚠️ E A ORDEM DO QUE JÁ ESTÁ GRAVADO, que o passo acima NÃO alcança.
        #
        # `_com_artista_resolvido` só confere a ordem quando o modelo propõe
        # nome DIFERENTE do gravado. MEDIDO: nas linhas já invertidas o modelo
        # ECOA o nome errado —
        #
        #     ("Xangai - Pequenina", "Pequenina")  ->  'Pequenina'
        #     ("Xangai – Kukukaya",  "Kukukaya")   ->  'Kukukaya'
        #
        # então o ramo da conferência nunca corria e o reparo deixava o nome da
        # MÚSICA gravado como artista para sempre. O caminho de ESCRITA cura
        # (ali o `subtitle` que chega é o canal, que é diferente); só o reparo
        # ficava sem cura.
        #
        # ⚠️ É A MESMA PERGUNTA, NÃO UMA RÉGUA NOVA: `_ordem_confirmada` exige
        # que o Last.fm REFUTE a ordem gravada E CONFIRME a invertida. Medido
        # no pool vivo, corrige 2 e não toca nas outras 43. E medido contra 9
        # linhas de outros mercados (Queen, 石川さゆり, Nusrat, BTS, Amália):
        # ZERO inversões indevidas. `Queen`/"Bohemian Rhapsody" fica como está
        # porque as DUAS ordens dão `True` — ambiguidade mantém o gravado.
```

### (módulo)

```
# (linha 1883)
#: Quanto a limpeza pode gastar medindo ouvintes, por execucao.
#:
#: O Lambda do sweep tem 300s e ele faz OUTRAS coisas antes (revalidacao,
#: recolhimento de linhas antigas, re-chaveamento). 120s deixa folga para
#: todas e ainda limpa ~9 pools por dia — os 38 em pouco mais de quatro dias,
#: e depois so manutencao.
```

### purge_unfamous

```
# (linha 1893)
    """Remove dos pools JÁ GRAVADOS as músicas que nenhuma cena reconhece.

    O filtro em `save` protege o FUTURO; ele não cura o passado, porque o merge
    é uma UNIÃO e preserva o que já estava lá. Medido depois de ligar o filtro,
    forró e samba seguiam com 39 faixas não reconhecidas cada — é a armadilha do
    "cache de união que não se cura sozinho" que este projeto já registrou: um
    pool envenenado serve lixo para sempre a menos que alguém o limpe.

    ⚠️ ISTO SÓ É SEGURO NO POOL, E NUNCA NO ÍNDICE. São bancos com naturezas
    opostas: o pool é a resposta a UM pedido — 200 candidatos, descartável,
    reconstruível pelo próximo refil — enquanto o índice é ACERVO, um `videoId`
    estável por anos que custou cota para achar. Medido no índice, 25% das
    linhas seriam "veredicto", e olhando o que elas são:

        2pac      | hail mary, if my homies call, made niggaz
        falamansa | 365 vezes, quase um segundo

    são músicas REAIS e conhecidas. Não estão nos 200 mais tocados porque 200 é
    um corte APERTADO para catálogo grande — a cauda dos 200 do 2Pac ainda tem
    "California Love" e "Changes". Apagá-las destruiria acervo legítimo e
    permanente para consertar um sintoma que é do pool.

    NUNCA ESVAZIA UM POOL: se a limpeza levaria tudo, a linha fica intacta. Um
    pool vazio custa de 4 a 8 buscas do balde de 100 CHAMADAS/dia do produto
    inteiro para reconstruir, e a abstenção do provedor não pode virar isso.

    NUNCA LEVANTA e é IDEMPOTENTE: rodar duas vezes não muda nada na segunda.
    """
```

```
# (linha 1954)
        # E AS COPIAS DA MESMA MUSICA, pelo mesmo motivo: um cache de uniao nao
        # se cura sozinho. Medido depois de ligar o teto no `save`, o pool de
        # `jazz` seguia com 9 "Spanish Flea" e 8 "My Eyes Adored You" — 29
        # faixas que eram 9 musicas, e uma fila que "enchia" repetindo.
```


---

## `home/discovery/search.py`

### (módulo)

```
# (linha 1)
"""Parallel multi-provider search for Home-mode discovery.

Fans out to every registered provider via ``asyncio.gather`` so total
wall-clock = max(provider latencies) instead of sum. Failures are
swallowed per-provider so one slow / down upstream can't take down the
whole result set — we log + return an empty list for that source.

Ranker (Wave 6.4 v1):
  - Music version ladder from doc 04: official > unofficial > karaoke
    > lyrics > audio_only. Applied to YouTube results via title heuristics.
  - YouTube > IA for popular tracks; IA > YouTube for public-domain
    films + audiobooks. The kind-aware bonus handles this without a
    hard ordering.
  - The auto-play winner is whichever has the highest score; everything
    else lands in `candidates` for the disambiguation card grid.
"""
```

```
# (linha 70)
# Video-vs-static-audio ladder (founder preference: a real video clip beats a
# frozen-image audio upload). The ONLY video-type signal available for a
# third-party video is the title/channel convention (fileDetails is owner-only),
# and we keep this to a SMALL CLOSED SET of universal YouTube conventions —
# "official video / official audio / lyric" + the structural "- Topic" channel —
# NOT an open-ended keyword list. Everything else (covers, live, remixes,
# compilations, reactions) is handled by language-agnostic signals instead:
# entity-match (a cover by another artist won't match), the official-channel
# boost, and the videos.list duration + categoryId enrichment.
```

```
# (linha 87)
# NO DURATION TERM HERE, AND IT WAS MEASURED BEFORE BEING REJECTED.
#
# The proposal: an "official video" much longer than the song is a documentary,
# not the track — prompted by George Harrison's "My Sweet Lord", where VEVO's
# film-like clip runs 7:13 against a 4:41 song and the same channel hosts the
# 4:41 cut. A real case, and the fix looked obvious.
#
# Scored across every multi-candidate row in the index (437 of them), demoting
# any official video longer than 1.5x the row's median duration changes 12 picks
# — 6 better, 6 WORSE. A wash, so it does not ship:
#
#   better  Belo      679s medley "Pura Adrenalina / Preciso Te Amar / ..." -> 251s song
#           Frank O.  2533s "1-Hour Music Playlist" -> a track
#           TonyS.    2317s "Top 10 Mais Tocadas" -> a track
#   worse   M S Subbulakshmi  1230s "Sri Venkatesa Suprabhatam" -> unrelated 198s
#           Parveen Sultana   1818s raga -> a DIFFERENT raga
#           Radiohead         386s "Daydreaming" -> a 45s clip
#           Slash             "Papa Was A Rolling Stone" -> "Killing Floor"
#
# Duration is a proxy for "is this the song?", and it fails hardest on genuine
# long-form music — Indian classical, prog, live cuts — i.e. precisely the
# least-Anglophone part of the catalogue. That is the same failure mode this
# file already documents for keyword lists.
#
# A structural alternative ("does the title name several songs?", splitting on
# ` / ` and ` | `) was measured too and is worse: 4 of its 5 changes are
# harmful, because `|` is a near-universal YouTube separator, so
# "Pardadari - Abida Parveen | Official" reads as a medley.
#
# What WOULD work is a signal that distinguishes a medley from a long piece
# directly — the track listing in the description, or the song's own known
# length from an external catalogue. Neither is available here today. Until one
# is, the honest position is to leave the ladder alone rather than ship a rule
# that trades one artist's problem for another's.
```

```
# (linha 122)
# A DERIVATIVE of the song rather than the song: a remix, a live take, a
# cover, a sped-up edit. All are legitimate results — someone may want the
# remix — but when a user names a song without qualifying it, they mean the
# original, and a derivative scoring EQUAL to the original is what makes the
# ranker declare a tie and refuse to play anything.
#
# Observed live: "Anitta Envolver" returned the official video and the
# official REMIX video, both at exactly 1.500, so the 5% tie fired and the
# user got a disambiguation prompt for a completely unambiguous request.
#
# These tokens are near-universal loanwords in music titles across the
# languages this ships in — deliberately NOT a genre or artist lexicon, so
# they generalise rather than encoding whatever corpus was to hand. The
# penalty is small: enough to break a tie with the original, never enough to
# bury a derivative when it IS what was asked for (an explicit "remix" in
# the query lifts it right back through the entity match).
# Matched ONLY inside a parenthetical/bracketed suffix or after a trailing
# dash — never against the bare title.
#
# A bare-word list is unusable here, and measurably so: "Live and Let Die",
# "Tour de France", "Concert for George", "The Cover of Rolling Stone",
# "Instrumental Break" and "Acoustic Alchemy" are all real titles containing
# these words, and 14 of 15 such titles were being wrongly demoted.
#
# The structural signal is WHERE the word appears. Uploaders mark a
# derivative in a suffix — "Song (Live)", "Song - Remix", "Song [Acoustic]" —
# while a title that simply contains the word carries it inline. That
# distinction is language-independent and does not need the list to be
# complete, which it never could be.
```

```
# (linha 169)
# Neither the artist who performs the song NOR a mention of them anywhere in the
# title. Sized to reverse the measured 2CELLOS case (1.500 -> 0.900, below the
# real AC/DC upload's 1.356) without burying the result: a cover is still a
# legitimate CANDIDATE, it just must not auto-play when the user named the song.
```

```
# (linha 175)
# A COVER — someone else performing the song. Ranked below every other
# result, not merely demoted: a polished cover beats the original on
# production signals, which is how "40 FINGERS - Thunderstruck by AC/DC" and
# a "Nirvana - Lithium (Cover)" won before.
#
# Positional, like _DERIVATIVE_RX, and for the same reason: "The Cover of
# Rolling Stone" is a real title, so a bare \bcover\b would demote it. The
# reliable markers are a suffix tag, an explicit "cover by", or the
# "X by Y" credit form uploaders use when performing someone else's song.
#
# "tribute" and "karaoke" belong here too — both are performances of a song
# by someone other than the artist, which is the thing being excluded.
```

```
# (linha 196)
# The user explicitly asking FOR a derivative. A bare word is right here —
# people type "wonderwall cover", not "wonderwall (cover)" — and the false
# positives that make a bare list unusable on TITLES do not apply: someone
# typing "cover" in a search box means it.
```

```
# (linha 202)
# An upload that is not the recording it claims to be — a rip pulled off a
# streaming site, or a parody. Both are TEXTUALLY PERFECT matches for the
# song they imitate, so relevance cannot see them: "Die Tonight Among Us
# Song Parody Of BTS Dynamite" scores 1.00 for "BTS Dynamite".
#
# Two families, both structural rather than a content list:
#
#   RIP MARKERS — the converter sites stamp their own domain into the title
#   ("Y 2mate.com Anitta Envolver Official Music Video"). That stamp is the
#   signal, and it is the same handful of tools worldwide, not a genre or
#   artist list. Serving these is also a licensing exposure: the code labels
#   them "Public domain · Internet Archive" while they are ripped uploads.
#
#   PARODY — an explicit self-description. Nobody titles a real recording
#   "parody of X"; the word is how the uploader signals it is not the song.
```

```
# (linha 219)
    # "parody OF X" / "(Parody)" — the uploader saying it is not the song.
    # A bare \bparody\b would demote "Parody Music Hall 1920 Recording",
    # where the word is part of a genuine title, so require either the
    # "of"/"de" construction or a bracketed tag.
    # Accented forms matter: "paródia" is the Portuguese spelling and the
    # accent breaks a naive \b boundary, so match the stem explicitly.
```

```
# (linha 228)
    #   FILE-DISTRIBUTION ARTIFACTS — the title describes a FILE being
    #   handed out, not a recording. Two shapes, both structural:
    #
    #     a filesize stamp: "( 4.11 MB)", "[7,2 MB]" — a real release is
    #     never titled with its own byte count; this is what a download
    #     aggregator prints;
    #
    #     a download offer: "Download <song> Mp3 Gratis/Free/Grátis" —
    #     the verb plus the format, which is the offer itself.
    #
    #   Caught live in production: asking for "coldplay yellow" auto-played
    #   "( 4.11 MB) Download Coldplay Yellow Mp 3 Gratis Stand Music". It
    #   scored relevance 1.00 (every query word IS present) and no filter
    #   saw it, because the existing rip markers are converter DOMAINS and
    #   this one advertises in plain words instead. Note "Mp 3" — the
    #   spacing is deliberate SEO obfuscation, so the digit is optional and
    #   separable rather than a literal "mp3".
```

```
# (linha 257)
# A word that MIGHT mark a derivative, wherever it sits. Deliberately loose
# — this does not decide anything, it only asks "are the rules out of their
# depth here?". A false positive costs one cheap model call; a false
# negative means the rules' answer stands, which is today's behaviour.
```

### _needs_verification

```
# (linha 277)
    """Are the deterministic rules uncertain about this winner?

    Two ways to be uncertain, and they are different in kind.

    1. A derivative-ish word in a position no pattern covers ("Alors on
       Danse & Everyday Coolin Remix" — inline, not in a suffix). The rules
       tier the shapes they recognise; this is the residue.

    2. A PARTIAL match: the winner cleared the auto-play floor but did not
       account for everything the user said. Measured live, "ac dc
       thunderstruck" auto-played "Превед AC/DC" — a Russian novelty track
       scoring 0.67, because "ac" and "dc" hit the title while
       "thunderstruck" is absent.

    Case 2 is here rather than expressed as a rule because no rule can do
    it. Two attempts were built and measured against the 3,976-pair corpus,
    and both failed on the same boundary:

      * capping the score when coverage is partial — blocked the
        accent-garbled case ("bili jin" → "Billie Jean"), which is the
        product's core use case;
      * requiring every query token to RESEMBLE something in the result —
        blocked 12-18% of correct results, including "AC/DC Thunderstruck"
        → "Thunderstruck" on the artist's own channel.

    The reason is structural: an honest garbled query often scores LOWER
    than a confident wrong one ("bili jin" 0.40 vs "Превед AC/DC" 0.67), so
    no coverage-shaped threshold can separate them. The difference is
    meaning, which is what the model is for.

    Cost measured on the corpus: verification went from 25 to 45 of 199
    specific asks — roughly one search in four rather than one in twelve.
    A failure or timeout keeps whatever the rules chose, so the model can
    improve an uncertain answer and can never break a confident one.
    """
```

```
# (linha 317)
    # A qualifier the user ADDED ("bohemian rhapsody karaoke", "x live",
    # "y remix") will not appear in most titles, so it depresses coverage
    # by construction — such a search would score ~0.67 and pay for a model
    # call it does not need. This fires only when the USER typed the word;
    # the party path no longer appends it (see `party/router.py`).
```

```
# (linha 324)
    # 3. The CHANNEL disagrees with who performs the song. Until now this
    #    function read only the title, and every failure measured on the live
    #    index was a clean title on the wrong channel — so all six scored
    #    relevance 1.000, the rules declared themselves confident, and the
    #    model was never asked:
    #
    #      adele hello       -> "Adele - Hello ..."  on BrunoTraductor Official
    #      ai se eu te pego  -> "Ai Se Eu Te Pego"   on Jairos - Topic
    #      toto africa       -> "TOTO 'Africa' ..."  on Rockin Rick Belanger
    #      thunderstruck     -> "2CELLOS - ..."      on 2CELLOS
    #
    #    Asked directly, Nova Micro picks the right one for 4 of 5 — including
    #    Jairos and 2CELLOS, which NO deterministic rule catches (the fix for
    #    them was ruled out because every threshold that stops them also
    #    refuses Post Malone and Bollywood).
    #
    #    Checked by `_channel_disagrees_with_attribution` at the call site,
    #    which is async because attribution lives in DynamoDB. This function
    #    stays synchronous so the corpus tests can score it directly.
```

### _channel_disagrees_with_attribution

```
# (linha 347)
    """True when the winning channel is not who we believe performs this song.

    Reads attribution from CACHE only (`cached_canonical_artist` — a plain
    DynamoDB read, never a Last.fm call), because this runs on every music
    search and a live provider round-trip here would tax the common path to
    catch the uncommon one.

    Unknown attribution returns False: "we cannot tell" must never become "ask
    the model", or the verification rate would balloon on exactly the
    long-tail songs Last.fm knows least about — the same failure mode as the
    50k listener floor.
    """
```

### (módulo)

```
# (linha 377)
# Titles that announce themselves as a fragment. Positional/bounded for the
# same reason as the cover patterns — "Preview" and "Snippet" appear in real
# titles — and paired with the duration check below, which is the stronger
# signal when enrichment gives us one.
```

```
# (linha 385)
    # PRODUCTION STEMS — an isolated vocal / drum track or the full
    # multitrack session. Not a derivative of the recording (a remix is
    # still music you can listen to); it is not the recording AT ALL, so
    # it belongs with the fragments rather than the derivatives.
    #
    # Caught live: "michael jackson billie jean" auto-played
    # '"Billie Jean" Multitracks - Michael Jackson' at relevance 1.00 —
    # every query word present, nothing to flag it.
    #
    # Bare-word rather than positional, unlike its neighbours above,
    # because uploaders put these mid-title ("Billie Jean Multitracks",
    # "Song Acapella Vocals Only") far more often than in a suffix. Safe
    # here where "Live"/"Cover" were not: nobody names a real release
    # "Multitracks" or "Vocals Only", and 0 of the 2,919 corpus titles
    # match. "Acapella" IS a real genre word, so it is required to appear
    # with an isolation qualifier rather than alone.
```

### _is_partial

```
# (linha 409)
    """Is this a fragment rather than the whole recording?

    Two signals. Duration is authoritative when `videos.list` enrichment
    supplied one — under 45 seconds is a clip, not a song. Otherwise fall
    back to a self-describing title.

    Deliberately conservative about MISSING duration: enrichment does not
    run when the YouTube quota is tripped, and treating "unknown" as partial
    would empty search exactly when it is already degraded. An unmarked
    full-length track is the common case; a fragment usually says so.
    """
```

### (módulo)

```
# (linha 425)
# A PERFORMANCE of the song at a named event — an awards show, a talk show,
# a festival, a TV appearance. Structurally the same problem as a remix (it
# is not the recording the user asked for) but with no derivative token to
# match on: "'Dynamite' @ 63rd GRAMMY Awards Show" reads as a plain title.
#
# The "@" / "at the" event marker is the reliable signal here and it is
# language-independent, which matters — the alternative would be a list of
# award-show names, which is exactly the kind of thing that works for one
# market and silently fails everywhere else.
# A performance AT a named event. The "@" / "at the" marker is the whole
# signal — it is how uploaders write this ("'Dynamite' @ 63rd GRAMMY Awards
# Show") and it is language-independent.
#
# The earlier version also listed event NAMES (grammys, coachella,
# festival...) and that was the same overfitting mistake as the derivative
# list: "Festival de Verano" and "Tour de France" are titles, not venues,
# and no list of the world's events could ever be complete. The positional
# marker generalises; the names do not.
```

```
# (linha 449)
# Playability nudge — adapters that reliably play inside the browser PWA.
# youtube (IFrame) + direct (archive.org / librivox / jamendo, all https+CORS)
# are the dependable ones; hls/dash live streams are hit-or-miss. This biases
# the auto-play winner AND the player's fallback order toward what actually
# plays, WITHOUT overriding a strong relevance/kind match (it's a small flat
# nudge, applied after the music multiplier).
```

```
# (linha 457)
# Per-provider fan-out fetch count — DECOUPLED from the caller's display `limit`.
# YouTube's Data API charges per search CALL, not per result (maxResults is
# free up to 25), so always fetching a deep page costs the same quota while
# filling a rich SHARED cache. This is what lets a later big-limit caller (the
# radio's 25-per-seed) be served from one search instead of being capped to an
# earlier small-limit caller's cached slice.
```

```
# (linha 468)
# Auto-play relevance floor. Below this we show choices instead of playing.
#
# CALIBRATED against live YouTube results (2026-08-01), 15 queries built
# around a pt-BR speaker asking for English-language music. Each query's
# correct artist was known in advance, so labelling was mechanical:
#
#   correct results   n=6   0.400 … 1.000
#   wrong results     n=3   0.250 … 0.286
#   -> clean separation; any floor in (0.286, 0.400] works. Midpoint 0.343.
#
# Worked examples, real winners from the live API:
#   bohemian rhapsody         1.000  correct
#   led zepelin               0.967  correct, accent-garbled
#   boemian rapsody           0.933  correct, accent-garbled
#   stairwei to heaven        0.667  correct, accent-garbled
#   bili jin                  0.400  correct, accent-garbled  <- binds the floor
#   boemia rapsodia estrela   0.286  WRONG
#   zeplin staruei hevan      0.286  WRONG
#   suite chai old mine       0.250  WRONG
#
# `bili jin` is why this is 0.35 and not higher. It is a CORRECT ask whose
# every token is short and heavily mangled ("bili"~"billie", "jin"~"jean"),
# and it sits only 0.114 above the worst wrong answer. My original proposal
# of 0.62 would have blocked it — along with "stairwei to heaven" and every
# other accent-garbled correct query — turning working searches into "pick
# one of these" for precisely the users this feature exists to serve.
#
# Over-abstention is a real failure, not a safe default. The floor is set
# just above the wrong-answer band rather than comfortably above it, and the
# margin gate (not this constant) is what handles the near-ties.
#
# Re-calibrate if the tokenizer, the fuzzy cutoff, or the provider mix
# changes. Do NOT assume this number transfers to a different corpus — see
# `config.py`'s topic_classify_threshold for the same warning.
```

```
# (linha 504)
#: Quanto de um ALVO NOMEADO um resultado precisa cobrir para entrar.
#:
#: ⚠️ ALTO DE PROPÓSITO, e o número sai da separação medida — não de um ajuste.
#: Alvos legítimos de seis mercados (U2, Def Leppard, Cartola, Amália
#: Rodrigues, Nusrat, Bon Jovi) pontuam **1.00**; os falsos ficam entre 0.00 e
#: 0.67. Entre 0.67 e 1.00 não há nada nos casos medidos, então o limiar não
#: precisa ser apertado.
#:
#: E ele NÃO se aplica a uma semente de estação — ali a relevância é quase zero
#: por construção, e barrar esvaziaria todo rádio. Quem sabe a diferença é o
#: CHAMADOR, que construiu o alvo; por isso o sinal vem por parâmetro.
```

```
# (linha 520)
# Relevance required to freeze a resolution PERMANENTLY and GLOBALLY.
#
# Deliberately far above the auto-play floor. Those two decisions differ in
# reversibility, not in kind: a wrong auto-play is over in three seconds,
# while a wrong row here is served to every user who ever phrases the query
# that way, forever. 0.90 admits an exact match and a single mispronounced
# token in a multi-word title, and rejects everything vaguer.
#
# Being too strict here is cheap — the miss just means re-paying YouTube
# quota on the next identical query, which is exactly the world that existed
# before this index. Being too loose is what produced the bug.
```

```
# (linha 534)
# GROUND-TRUTH enrichment (videos.list) — the LANGUAGE-AGNOSTIC quality signals
# that replace open-ended title keyword lists: a compilation/mix is LONG and a
# Short is SHORT in every language, and reactions/tutorials/documentaries live
# outside categoryId 10 (Music) regardless of how the title is worded.
```

```
# (linha 543)
# YouTube's FIXED category ids that are CLEARLY not music — a reaction / tutorial
# / documentary / news in ANY language lands here, so dropping these for a music
# intent is a language-agnostic filter (structural metadata, not word-guessing).
# Music + Entertainment(24) + Film(1) + People&Blogs(22) are NOT dropped (music
# videos + ambiguous uploads live there) — those are only soft-penalised above.
```

```
# (linha 565)
# > this = a compilation / mix / full album, whatever the language.
#
# ⚠️ A CONSTANTE E O PORQUÊ DELA MORAM EM `e_musica` (L0), junto da regra que
# a lê. Ela vale 45 MINUTOS e não 15 por uma medição — um teto de 15 apagava
# metade do repertório de três prateleiras já publicadas, incluindo gravações
# do próprio Nusrat Fateh Ali Khan. Ver `e_musica.LONG_MIN_SECONDS`.
```

```
# (linha 580)
# Official-artist channel signals from the YouTube channel name (already carried
# in ``envelope.subtitle`` — zero extra Data API quota). "VEVO" and "- Topic" are
# YouTube's auto-generated OFFICIAL artist channels (label-delivered Art Tracks):
# the single most reliable "this is the real artist, not a fan compilation"
# signal. This is what makes "play beatles" land on actual Beatles content.
```

```
# (linha 587)
# "- Topic" channels are auto-generated official-artist AUDIO (a frozen image +
# the track). They're the right floor for an album cut with no clip, so they get
# a boost — but only a MODEST one, so a real official VIDEO of the same song
# (which the founder prefers) still wins. (Without this, the 1.30 boost lifted a
# frozen-image "- Topic" above the official music video.)
```

### _channel_official_boost

```
# (linha 596)
    """(multiplier, is_confirmed_official) from the YouTube channel name. VEVO +
    "- Topic" are the auto-generated official-artist channels; an explicit
    "Official" in the channel name is a strong secondary signal."""
```

### is_low_quality_track

```
# (linha 614)
    """True for results a continuous music STATION should DROP outright — using
    only LANGUAGE-AGNOSTIC, structural signals (no title keyword lists, which are
    English-centric and an endless game of whack-a-mole):
      - ``isLive`` — a 24/7 lofi/ambient livestream is not a track (structural).
      - duration < 45s — a Short / clip (videos.list enrichment; universal).
      - duration > 45 min (``e_musica.LONG_MIN_SECONDS``) — a compilation / mix
        / full album. ⚠️ ESTE TEXTO DIZIA "15 min" E ESTAVA ERRADO: o valor
        real é 2.700s, e a diferença importa — uma compilação de 18 minutos
        PASSA. O teto é largo de propósito, porque existe faixa legítima longa
        (raga, qawwali, "Shine On You Crazy Diamond"); cortar em 15 min
        recusaria repertório real. Cite a constante, nunca um número copiado.
    Reactions / tutorials / documentaries are filtered upstream by categoryId !=
    Music; covers by entity-match; off-genre uploads by the tag-radio seeding.
    Degrades cleanly: when enrichment couldn't run (quota), only the isLive guard
    applies — acceptable, since the artist-seeded pool is already on-genre.

    ⚠️ A REGRA MORA EM `e_musica` (L0). `station_pool` (L0) precisa da MESMA
    resposta para não gravar compilação num pool permanente e compartilhado, e
    não pode importar deste módulo (L1) — a catraca de camadas cobra isso. Aqui
    fica só o nome que o motor já usa em quatro pontos de chamada."""
```

### (módulo)

```
# (linha 637)
# Query↔entity match — the single most reliable relevance signal, and the fix for
# "toca Rolling Stones" playing "Brent Faiyaz - Rolling Stone". A music search is
# overwhelmingly "<artist>" or "<artist> <song>"; the result that is clearly BY
# that entity (its CHANNEL name, or the "Artist - Song" prefix of the title,
# matches the query) must beat an UNRELATED artist whose SONG merely contains the
# same words. BOOST-ONLY: a query with no matchable entity (a bare song title or a
# genre/mood) finds no match and is left exactly where the version/official/
# compilation logic ranked it — so song-title + genre queries are provably
# unaffected. 1.40 is chosen to DOMINATE the whole version-ladder spread (and the
# 1.30 official-channel boost), so "right artist, plainly-named channel" beats
# "wrong artist, VEVO channel, Official-Video title".
```

```
# (linha 651)
# A LOOSER fold than `identity.strip_channel_branding`, on purpose.
#
# This one feeds entity MATCHING — "did the user mean this channel?" — where
# both "kbs world" and "kbs world tv" should find KBS WORLD TV, so stripping a
# trailing "tv" helps. Identity asks a different question, "is this the same
# act?", where the same strip would merge a broadcaster with something else and
# the row could never be told apart again.
#
# Renamed from `_CHANNEL_SUFFIX_RX` so the distinction is visible at every call
# site: three near-identical branding regexes existed across this codebase and
# a fourth was nearly added, because nothing said which one answered which
# question.
```

### _norm_tokens

```
# (linha 673)
    """Tokens for MATCHING: accent-folded, punctuation stripped, a single
    leading article dropped.

    ACCENT-FOLDED, and it did not used to be. The docstring claimed keeping
    accents made "non-English artists tokenise correctly"; it did the opposite.
    Measured — a user typing "marilia mendonca", which is how most people type
    on a phone, scored 1.00 against her own official video while "marília
    mendonça" scored 1.40. Her own upload lost the entity boost in her own
    market.

    Two of this function's callers had already noticed and were wrapping the
    output in `normalise` to undo it (the "Chitãozinho & Xororó" case). Folding
    here removes that compensation rather than spreading it to the other eight
    call sites.

    Distinct from `relevance._tokens`, which does NOT drop a leading article —
    "the beatles" keeps "the" there. That is a real difference in what the two
    are matching, not drift, so both exist.
    """
```

### _entity_match_boost

```
# (linha 699)
    """BOOST-ONLY multiplier (>= 1.0) when the result is clearly BY the entity the
    user named — matched against the channel name and the "Artist -" title prefix,
    with a de-spaced substring fallback for concatenated channels (RollingStonesVEVO).
    Never penalises: no match → 1.0, so bare song-title / genre queries are untouched."""
```

### _score_envelope

```
# (linha 736)
    """Per-envelope score. Higher = preferred for auto-play.

    Inputs:
      - Provider base (YouTube + IA both 1.0)
      - Kind match bonus when the intent classifier hinted a kind
      - Music version ladder multiplier on the title (real-video-first)
      - ``enrich`` = optional videos.list ground truth for this video
        ({durationSeconds, categoryId, topics}) so off-type/compilation/Short
        results are demoted by REAL signals, not title-guessing.

    We deliberately keep this deterministic + readable so the team can
    tune it from logs. A learned ranker can layer on later once we have
    usage data.
    """
```

```
# (linha 757)
    # Kind-match bonus / mismatch penalty. When the intent is explicit (e.g.
    # "play beatles" → music), an off-kind result — a public-domain FILM or
    # audiobook that merely matched the words — must NOT outrank the real thing.
    # Without the penalty the +0.15 public-domain boost let Internet-Archive films
    # pollute music searches.
```

```
# (linha 772)
        # A plain-titled official-artist AUDIO channel ("- Topic") is static-image
        # audio — tag it official_audio (the static floor) rather than "unknown",
        # so a real video clip ranks above it (founder: prefer video over a frozen
        # image), while it still beats non-official uploads. Structural, universal.
```

```
# (linha 780)
        # TELL THE CLIENT WHAT IT IS HOLDING. This verdict already decides the
        # ranking; it was computed and dropped, so a player showing a frozen
        # artwork card could not tell an actual music video from a static image
        # with sound. Carried on the envelope so the ~7% that are real clips can
        # be shown as video.
```

```
# (linha 795)
        # GROUND-TRUTH enrichment (videos.list) — the LANGUAGE-AGNOSTIC replacement
        # for keyword lists. categoryId != Music catches reactions/comedy/doc/edu
        # in ANY language; duration separates a song from a Short or a compilation/
        # mix. Applied only when present (degrades cleanly under a tripped quota).
```

```
# (linha 810)
        # Query↔entity match — prefer a track BY the named artist over an unrelated
        # artist whose SONG title merely contains the same words. Boost-only and
        # large enough to dominate the version-ladder gap, so the right artist's
        # "Official Audio" beats a wrong artist's "Official Video".
```

```
# (linha 816)
        # Demote a DERIVATIVE (remix / live / cover / sped-up) — but only when
        # the user did not ask for one. "Envolver" means the original;
        # "Envolver remix" means the remix, and then the token appears in the
        # query too and no penalty applies.
        #
        # Without this, an official original and an official remix score
        # identically, the 5%-tie rule fires, and a perfectly unambiguous
        # request gets answered with "which one did you mean?".
```

```
# (linha 830)
        # WRONG PERFORMER — a cover on the covering artist's OWN official
        # channel. "2CELLOS - Thunderstruck [OFFICIAL VIDEO]" carries no cover
        # marker anywhere: the title says only "OFFICIAL VIDEO" and the giveaway
        # is that the CHANNEL is 2CELLOS rather than AC/DC. Measured live, that
        # upload scored 1.500 against the real AC/DC one's 1.356, so the app
        # served a cello cover to everyone asking for Thunderstruck.
        #
        # `enrich["canonicalArtist"]` carries who actually performs the song
        # (Last.fm listener counts — see providers/lastfm.canonical_artist).
        # Absent for a query we cannot attribute, in which case nothing changes.
```

```
# (linha 842)
            # CHANNEL ONLY — deliberately not the title. A cover names the
            # original in its own title ("【指彈古箏】Thunderstruck - AC/DC"),
            # so including the title made the penalty miss the very upload it
            # exists to catch. The title is the uploader's DESCRIPTION of what
            # they covered; the channel is who actually published it.
```

```
# (linha 854)
    # UNTRUSTWORTHY UPLOAD — a rip, a parody, a re-upload. Ranked down hard
    # rather than nudged, because these are TEXTUALLY PERFECT matches: "Die
    # Tonight Among Us Song Parody Of BTS Dynamite" scores relevance 1.00
    # for "BTS Dynamite" — it contains every query token. No relevance
    # threshold can separate it from the real thing, so the signal has to
    # come from the upload itself.
```

```
# (linha 863)
    # Playability nudge (after the music multiply so it stays a flat additive
    # tweak). Reliable adapters lead; a mixed-content http:// src the browser
    # would hard-block is pushed down (rare now the proxy is on — guards
    # regressions). Small enough that relevance + kind-match still dominate.
```

### (módulo)

```
# (linha 875)
# Same-song dedup — collapse the SAME track uploaded many ways (official video /
# audio / lyric / remaster) so a station/queue never shows duplicates (the
# founder's "same song appears duplicated" concern). Conservative normalization:
# strip parentheticals/brackets + a trailing official/video/audio/feat tail, so
# two genuinely different songs keep distinct keys.
```

```
# (linha 881)
# Strip ONLY the decoration TOKEN, never the rest of the title — the old `.*$`
# greedy tail ate real song words ("Lana Del Rey - Video Games" → "lana del rey",
# "AC/DC - Live Wire" → "ac dc"), silently dropping distinct same-artist tracks
# as false duplicates. Token-only strip keeps the artist in the key (so different
# artists' same-titled songs stay distinct) while still collapsing the genuine
# version variants ("(Official Video)"/"(Lyrics)" — handled by _SONG_NOISE_RX).
```

### _is_cover

```
# (linha 894)
    """Is this explicitly labelled as someone else performing the song?

    Tag-based only — "(Cover)", "[Karaoke]", "covered by", "- Tribute Band".
    Positional, so "The Cover of Rolling Stone", "Undercover Martyn" and
    "Cover Girl" are safe.

    Deliberately NOT parsing the "<uploader> - <song> by <ARTIST>" credit
    form. I tried it, and it cannot be told apart from a title that simply
    contains "by": it flagged "Ben E. King - Stand by Me" — the original
    recording — as a cover. An unmarked cover is instead handled by the
    official-channel preference in the sort, which is a reliable signal
    rather than a guess about grammar.

    Never fires when the user ASKED for a cover: "wonderwall cover" should
    return covers.
    """
```

```
# (linha 912)
    # Asked-for covers are matched on a BARE word, not the positional
    # pattern: a user types "wonderwall cover", never "wonderwall (cover)".
    # Using _COVER_RX on the query would never fire, silently burying the
    # exact results they asked for.
```

### _ambiguous_pair

```
# (linha 927)
    """Is a quality tie between these two a REAL ambiguity worth asking about?

    Only ask when the user would actually have to choose. Two cases are not
    ambiguous, and treating them as such turns a working search into a
    question:

    1. **Both fully satisfy the ask.** "nirvana lithium" returns six uploads
       of the same track — the official one, a subtitled one, a "best version
       HD" one — which tie exactly on quality. Every one of them is the right
       answer, so asking the user to pick is offering a choice between
       identical outcomes. This is a structural test (does the query match
       completely?) rather than a list of decoration words like "Legendado"
       or "Tradução", which would never be complete across languages.

    2. **One clearly matches the ask better.** A tie on production quality
       says nothing when one result answers the question and the other does
       not.

    Non-music kinds keep the original behaviour: the relevance signal is
    tuned on music titles, so applying it to movies or live TV would be an
    untested threshold on a different distribution.
    """
```

```
# (linha 951)
    # 3. **The ask has no single right answer.** "80s music", "musica
    #    relaxante", "sad songs" — a vibe, not a title. Relevance against
    #    any individual track is near zero BY CONSTRUCTION there, so the
    #    ra >= 0.95 escape below can never fire and every tie read as a
    #    real ambiguity.
    #
    #    Measured live: 4 of 5 natural asks returned "did you mean one of
    #    these?" instead of playing. Asking someone to choose between three
    #    equally-valid 80s tracks is not a clarifying question — it is the
    #    product refusing to start. Just play one; skip is one tap.
```

```
# (linha 963)
    # SCORED ON THE BEST READING, exactly like the autoplay gate — the command
    # verb is not part of the ask here either, and this call site is the one
    # that actually blocked "toca raul seixas" in production once the gate was
    # fixed. With the verb attached both candidates scored 0.300, a dead tie
    # (`relevance_margin: 0.0` in the live shadow log), so the `>= 0.95` escape
    # below could never fire and two uploads of the SAME artist read as a real
    # ambiguity. Stripped, both score 1.000 and the escape works as designed.
```

### _titulo_para_ler

```
# (linha 982)
    """O título como o ouvinte deve LER, a partir da linha guardada.

    O nome do catálogo primeiro; o do YouTube, limpo, como reserva.

    ⚠️ A RESERVA PRECISAVA DA LIMPEZA, e é o defeito que isto fecha. O código
    caía direto em `row["title"]` cru, então a fila servida mostrava o título
    técnico do upload. MEDIDO no índice vivo: 245 linhas (1,7%) não têm
    `nomeMusica` e 114 delas guardam um título decorado.

    ⚠️ `clean_display_title`, NUNCA `clean_title`. A segunda é a chave de
    IDENTIDADE — devolve "maggie may", minúscula e sem acento. Servir isso
    troca um defeito por outro; a própria docstring da primeira diz que ela é
    a de exibição.

    ⚠️ E O PREFIXO SÓ SAI QUANDO CASA COM O ARTISTA CONHECIDO. Cortar o que
    vem antes de " - " às cegas já foi medido e RECUSADO neste repositório
    (`test_resolved_artist_display`): só 34% dos 6.574 candidatos têm " - ", e
    o prefixo bate com o artista em menos de 16% deles — "SENSAÇÃO DE PODER -
    MC LEOZIN" é Título-Artista invertido, e "Perfect - Ed Sheeran" é um cover
    do 2CELLOS creditado ao compositor.

    A diferença aqui é que a linha guardada TEM o artista resolvido, então o
    casamento é verificável em vez de adivinhado: `artist_key` diz que "YES"
    é "Yes" (corta) e que "SENSAÇÃO DE PODER" não é "MC Leozin" (não corta).
    """
```

### envelope_from_stored_song

```
# (linha 1019)
    """Rebuild a playable envelope from a stored song candidate — no provider call.

    PUBLIC, and named so. It was `_envelope_from_resolution`, but `radio.py`
    and the for-you rail both reach for it — a private name with cross-module
    callers is the reach-through this codebase has already had to unpick once
    (six callers into `menu_store` privates). If three modules need it, it is
    part of the interface.

    This is the whole point of the index: the row already holds everything the
    player needs, so a resolved track plays with one DynamoDB read even when
    the YouTube quota is exhausted or the API is unreachable.
    """
```

```
# (linha 1036)
        # ⚠️ O NOME DO CATÁLOGO PRIMEIRO, o do YouTube como reserva. O título
        # do upload é técnico e é o que o ouvinte estava lendo:
        #
        #     "Jackson do Pandeiro canta 'Sebastiana' TVE 1979"
        #     "ATRÁS DA VERDE-E-ROSA SÓ NÃO VAI QUEM JÁ MORREU  -  "
        #     subtitle "PINK FLOYD - Topic"
        #
        # `nomeMusica`/`nomeArtista` são gravados no mesmo passo que julga a
        # fama, então não custam leitura nem chamada nenhuma aqui.
        #
        # ⚠️ E A RESERVA PASSA PELA LIMPEZA DE EXIBIÇÃO, senão ela não é
        # reserva — é o título técnico de volta. MEDIDO no índice vivo: 245
        # linhas (1,7%) não têm `nomeMusica`, e 114 delas guardam um título
        # decorado que chegava à fila como o upload o escreveu:
        #
        #     "Rod Stewart - Maggie May (with the Royal Philharmonic...)"
        #     "YES - Owner of a Lonely Heart (Official Music Video)"
        #     "David Bowie - Space Oddity (Official Video)"
        #
        # ⚠️ `clean_display_title`, NUNCA `clean_title`. A segunda é a chave de
        # IDENTIDADE e devolve minúscula sem acento — "maggie may", "space
        # oddity". Servir isso ao ouvinte troca um defeito por outro, e a
        # docstring dela diz exatamente isso ("FOR DISPLAY ONLY" está na
        # outra). O que o ouvinte lê tem de manter a caixa que o mundo usa.
        #
        # ⚠️ E "(2024 Mix)" SOBREVIVE DE PROPÓSITO — é outra GRAVAÇÃO, não
        # decoração do upload. `clean_display_title` guarda "Ao Vivo",
        # "Acústico" e "Remix" pela mesma razão: quem pediu a versão ao vivo
        # precisa ver que recebeu a versão ao vivo.
```

### _best_relevance

```
# (linha 1082)
    """Relevance of the winner to the best READING of the query.

    THE COMMAND VERB IS NOT PART OF THE ASK. "Adi, toca Raul Seixas" reaches
    here as `toca raul seixas`, and scoring that verbatim gives coverage 2/3
    and a score of 0.300 — below `_AUTOPLAY_FLOOR` (0.35) — so the right song
    was found, ranked first, and then refused. Measured live: the user said it
    and nothing played, while the identical ask without the verb scores 1.000.

    `build_parse_set` ALREADY produces the stripped reading (`raul seixas`,
    prior 0.85) and the index already looks it up — that is why the winner is
    correct. Only the gate was still reading the raw utterance.

    Takes the MAXIMUM over readings rather than replacing the query, because
    the verbatim form is sometimes the real title: `intent/parse.py` exists for
    "Toca Raul", a genuine Brazilian album.

    HONESTY ABOUT THAT `max`: mutation testing shows it is not load-bearing
    TODAY. `relevance_of` measures how much of the query the title covers, so a
    stripped reading is a subset of the verbatim one and cannot score lower —
    checked against "Toca Raul", "Põe Fogo", "Manda Embora" and "Bota Pra
    Ferver", all 1.000 either way. Replacing instead of maximising passes every
    test. It is kept because it costs one comparison and it stops a future
    change to the relevance metric (a length penalty, a precision term) from
    silently making a verb-titled song unplayable. No test asserts it, because
    no honest test can — writing one would mean inventing a metric we do not
    have.

    Never raises: a defect in the reader must not be able to break search.
    """
```

### (módulo)

```
# (linha 1122)
# How far an upload may sit from its siblings' median duration before it is
# treated as a DIFFERENT recording rather than another copy of the same one.
#
# PROPORTIONAL, NOT FLAT — measured, because a flat threshold silently deletes
# long-form music. Natural variation between siblings of the SAME recording,
# on the live catalogue:
#
#     under 5 min   n=201   median sibling deviation   14s   ( 6.4% of length)
#     5-15 min      n= 23   median sibling deviation   75s   (19.4%)
#     over 15 min   n=  2   median sibling deviation  319s   (20.2%)
#
# A fixed 20s would call a 20-minute raga varying by 50s an outlier — the
# Carnatic / Hindustani / qawwali repertoire this codebase already had to
# rescue once when a flat 15-minute ceiling was deleting it. 8% with a 20s
# floor tracks the short-song data (14s ≈ 6.4%) and gives long forms the room
# the measurements say they need.
#
# The floor matters as much as the rate: 8% of a 3-minute song is 14s, which
# is exactly the natural variation, so without a floor every ordinary song
# would sit on the boundary.
```

```
# (linha 1150)
# DURATION BREAKS TIES; IT DOES NOT OVERTURN THE RANKER.
#
# Measured on 227 catalogue songs with 3+ candidates, trying it as a DEMOTION
# scaled by a fraction of the pool's best score:
#
#     exempt   winner replaced by a WORSE-scoring row   winner changed
#      1.01                 25                                51
#      1.00                  0                                 0
#
# The cliff is total, and the 25 were real regressions: Adele's own official
# music video scores 1.320 — the sole best in its pool — and the median (296s)
# describes the five reuploader lyric videos around it, so demoting against the
# median knocked the official video below all of them.
#
# So duration cannot be a demotion at all. What it CAN do is settle a tie, and
# ties are the common case: 150 of the 227 songs have two or more candidates
# sharing the top score, because the quality ladder rates every upload of one
# song identically. Among those, preferring the one closest to the pool's
# median moved 94 picks closer and 0 further.
```

```
# (linha 1171)
# The smallest gap from the pool's consensus worth reordering a winner for.
# Chosen by sweeping the live catalogue (see `_break_duration_ties`): at 5s
# every one of the 77 genuine fixes survives while 14 of 15 churn swaps go.
# Smaller gaps are upload noise — encoder lead-in, a padded silence — and
# demoting the ranker's pick over them costs a better row for nothing.
```

```
# (linha 1178)
# What share of a pool must agree on a length before its median is trusted.
# Measured: a stored SONG row (one song's uploads) has a median agreement of
# 57%, while a live SEARCH pool spans many songs and sits at 4-30% — so this
# separates "versions of one recording" from "whatever the genre returned"
# without needing to know which call site it is.
```

### _break_duration_ties

```
# (linha 1190)
    """Among candidates the ranker rates EQUALLY, prefer the consensus length.

    THE PICK IS THE SYNC. Lyric timing is fetched by duration
    (`lrclib._best_row`), and the offset store can only shift words that are
    already the right length — so an upload of the wrong length breaks a stage
    nothing downstream can fix. A 47-second video cannot carry 349 seconds of
    lyrics under any alignment.

    Measured live before this: the CHOSEN upload sat more than 20s from its
    siblings' median for 93 songs, including a 59s preview winning for a 190s
    song and a news clip banked as music.

    ONLY A TIE. The ranker's quality evidence — channel authority, the version
    ladder, the wrong-performer penalty — is stronger than length, and
    overriding it was measured doing real harm (see the constant above). This
    reorders rows scoring within `_DURATION_TIE_EPSILON` of the best and
    touches nothing else, which is why it cannot regress a pick: on 227 songs
    it moved 94 closer to the median and 0 further.

    THE MEDIAN IS A FREE CONSENSUS. Every candidate carries a duration (0%
    missing, measured), and most uploads of a song are the same recording — so
    the middle of the pack IS the song's length, without asking a provider.

    Needs three candidates to say anything: with two, the median is the average
    of a disagreement and either could be the outlier.

    Helps the music app as much as karaoke — a 59-second "song" is a bad listen
    with no lyrics involved.
    """
```

```
# (linha 1219)
    # ONE SONG'S VERSIONS, NOT A GENRE'S CATALOGUE. The median only means
    # "this song's length" when the candidates are uploads of the same song.
    # For a station-shaped query the pool is whatever the genre returned, and
    # measured on the corpus that median is an hour: "jazz standards" sits at
    # 3490s and "pop music" at 4581s because compilations dominate, so a
    # tie-break toward it picked a 65-minute mix over a 6-minute standard.
    #
    # `looks_open_ended` is the same test the autoplay gate uses for exactly
    # this distinction — a vibe has no expected length any more than it has an
    # expected title.
```

```
# (linha 1244)
    # THE POOL MUST AGREE BEFORE ITS MIDDLE MEANS ANYTHING.
    #
    # A stored SONG row is one song's uploads and they cluster — measured, the
    # median row has 57% of its candidates within tolerance. A live SEARCH pool
    # is results across many songs and does not: "jazz standards" has 1 of 25
    # near its median (which is 58 minutes, because compilations dominate),
    # "Toto Africa" 4 of 13. Trusting that median picked a 65-minute mix over a
    # standard, and an explainer video over the record.
    #
    # So the tie-break only fires when a real majority already agrees on the
    # length — which is exactly the case where it is safe and where the lyric
    # matcher will find timing that fits.
```

```
# (linha 1268)
    # THE INCUMBENT IS ALREADY THE RIGHT RECORDING — LEAVE IT.
    #
    # Distance-to-median is only evidence when the distance is AUDIBLE. Below
    # that it is upload noise: encoder lead-in, a padded silence, a fade held a
    # beat longer. Reordering on it churns the winner for drift no listener can
    # hear, and the row it demotes is often the best one — measured, this
    # displaced `CartolaVEVO` (the artist's own channel) over 5 seconds.
    #
    # Measured on 4,527 catalogue songs, sweeping the floor:
    #
    #     floor   winner changes kept   justified   churn
    #      0.0s          92                77        15
    #      3.0s          86                77         9
    #      5.0s          78                77         1     <- chosen
    #      6.0s          73                73         0
    #
    # 5s is the inflection: every one of the 77 genuine fixes survives and 14
    # of 15 churn cases disappear. Above it, real fixes start dying for nothing.
    #
    # This is the SAME failure the demotion design was rejected for during r20,
    # at smaller scale — and it survived because that check measured
    # distance-to-median rather than whether the better row won. Distance
    # improving is not the same as the pick improving.
```

### _rank

```
# (linha 1334)
    # RELEVANCE ORDERS THE LIST, quality only breaks ties within a relevance
    # band. Using relevance purely as a veto was not enough:
    #
    #   "bad bunny titi me pregunto" returned NUEVAYoL and DtMF (rel 0.40,
    #   different songs entirely) ABOVE the actual track (rel 1.00), because
    #   those uploads scored better on production quality. Both cleared the
    #   floor, so the veto never fired and a wrong song won.
    #
    # Banding rather than sorting on raw relevance keeps the tuned quality
    # signal meaningful: among results that match the ask equally well, the
    # official video should still beat a phone recording.
```

### _order

```
# (linha 1351)
            # "OFFICIAL" IS A WORD ANYONE CAN PUT IN A CHANNEL NAME.
            #
            # `_channel_official_boost` decides by NAME — VEVO, "- Topic",
            # or the literal word "official" — so a reupload calling itself
            # "BrunoTraductor Official" is treated as the artist's own channel
            # while the real artist, whose channel is just "Radiohead", is not.
            # Since `official` sorts ABOVE quality here, that inverts the
            # result: measured on "creep", Radiohead scored 1.114 and still
            # lost to a lyrics-overlay reupload scoring 0.751.
            #
            # This is not one song's problem. Every artist whose channel is
            # simply their name — Radiohead, Metallica, Marília Mendonça — is
            # outranked by any uploader who adds the word. Attribution already
            # knows who performs the song, so the CHANNEL MATCHING THE
            # CANONICAL ARTIST is official by fact rather than by vocabulary,
            # and a claimed-official channel that contradicts attribution is
            # not official at all.
```

```
# (linha 1379)
            # A cover is never what someone asking for a song wants. Ranked
            # BELOW everything else rather than merely demoted, because a
            # well-produced cover can out-score the original on every other
            # signal — which is exactly how one won before.
```

```
# (linha 1384)
            # A rip or parody is textually PERFECT for the song it imitates,
            # so relevance ranks it top and the quality penalty — being the
            # last tiebreaker — never gets to speak. It has to be its own
            # tier, alongside covers: "Y 2mate.com Anitta Envolver" and the
            # genuine "[Official Music Video]" both score relevance 1.00, and
            # the rip was winning.
```

```
# (linha 1391)
            # A remix / instrumental / live take is not the recording someone
            # naming a song means. It was only PENALISED (x0.80), which the
            # corpus showed is not enough: "despacito" played "Despacito
            # (Remix)" and "stromae alors on danse" played a remix, because a
            # penalty only reorders and these score well on everything else.
            # Same tier as covers — a derivative is a derivative.
```

```
# (linha 1401)
                # Relevance first: an OFFICIAL upload of the wrong song is
                # still the wrong song. "nirvana lithium nevermind" ranked an
                # official "Aneurysm" (relevance 0.33) top because official
                # was being applied before the match was considered.
```

### _rank

```
# (linha 1415)
    # QUALITY tie: two comparably-produced uploads. Surface both rather than
    # coin-flipping between them.
    #
    # Skipped when the tied results are the SAME SONG. Six uploads of
    # "Nirvana - Lithium" tie exactly and are all correct — asking the user to
    # choose between identical answers is a worse experience than picking one,
    # and it was making unambiguous searches fail.
    # NEVER auto-play a partial track. A preview, a clip or a Short is not
    # the song the user asked for, and hearing 30 seconds cut off mid-verse
    # is a worse experience than being told we could not find it.
    #
    # A penalty was not enough: it only reorders, so a clip still WON when
    # it was the only result. This drops it from the winner slot outright
    # while leaving it visible as a candidate, so the user can still choose
    # it deliberately.
```

```
# (linha 1431)
        # ASKED FOR MUSIC, GET MUSIC. There was no kind filter here at all,
        # so a music search ranked audiobooks and films alongside songs and
        # whichever scored best won. Measured live: "80s music" played
        # "Dragnet the 50's radio show" — a 1950s radio play — with "Duck
        # and Cover", a civil-defence FILM, sitting in the candidate list.
        #
        # Providers now type these correctly (Internet Archive's `audio`
        # mediatype covers music, audiobooks, radio drama and lectures
        # alike, and its collection metadata tells them apart), but correct
        # labels only help if something reads them. This is that step.
        #
        # Prefer-don't-empty, like the fragment filter below it: if the
        # whole pool is non-music we would rather offer it than say nothing,
        # since a mistyped provider result should not become silence.
```

```
# (linha 1448)
        # Applies to EVERY result in a music search, whatever kind the
        # provider tagged it. A music-hinted query can surface non-music
        # items — the corpus caught "Street Fighter" auto-playing a gameplay
        # TRAILER — and a fragment is no more playable for being tagged a
        # movie.
```

```
# (linha 1462)
    # Read the winner AFTER every filter above has had its say. Capturing it
    # earlier meant the partial-track filter reassigned `deduped` while
    # `winner` still pointed at the pre-filter head — the corpus caught this
    # as "Street Fighter" auto-playing a gameplay trailer that the filter had
    # correctly rejected.
```

```
# (linha 1474)
    # RELEVANCE floor: does the winner actually match what was asked?
    #
    # The quality score above cannot answer this — every term in it describes
    # the video in isolation, so a garbled query yields a pool of uniformly
    # wrong results and whichever is most polished wins by a wide margin,
    # reading as maximum confidence. This gate is the only thing standing
    # between that and auto-playing a song nobody asked for.
    #
    # Applies to specific-entity music asks only. A station seed has no
    # expected title, so its relevance is near zero by construction and
    # gating it would empty every radio.
```

### _log_relevance_shadow

```
# (linha 1516)
    """SHADOW MODE — measure the relevance gate without enforcing it.

    Emits what the gate *would* decide so the thresholds get set from real
    traffic instead of from a plausible-looking guess. Two numbers matter
    and they trade off:

      - ``would_block``: a result we auto-play today that a floor would
        stop. Each one is a potential wrong song currently reaching users.
      - relevance on queries that were RIGHT: a floor set too high turns
        working searches into "pick one of these", which is its own
        failure. Accent-garbled but correct asks land here.

    Music only, and specific-entity asks only. An open-ended seed ("top
    hits", "best rock songs") has no expected title, so relevance against
    any individual track is near zero BY CONSTRUCTION — those rows would
    read as `would_block=True` and drown the real signal. They are the
    reason the gate must be opt-in per call site rather than global; see
    `_looks_open_ended`.

    Never raises: this is instrumentation, and a defect here must not be
    able to break search.
    """
```

### (módulo)

```
# (linha 1567)
# How long a stored resolution is trusted before it is re-checked in the
# background. Not a TTL: the row keeps serving instantly, expired or not — only
# the re-check is gated. Long, because catalogues change slowly and a re-check
# costs a YouTube search (100 units).
```

```
# (linha 1573)
# How much better a new winner must be before it replaces a stored one. A row
# that has been serving is worth more than a marginal score difference: churn
# on noise would make the index unstable, and the score already fluctuates with
# whichever uploads a given fan-out returns. 1.3x is a decisive gap, not a
# rounding difference — measured, the real Thunderstruck case is 1.72x.
```

### _find_all

```
# (linha 1608)
    """Run every provider in parallel, dedup, rank, return (winner, candidates).

    When ``hinted_kind='live_tv'`` and ``user_sub`` is supplied, the user's
    registered IPTV sources are searched as an additional provider — this
    is how Adi's iptv.tune ("tune to CNN", "flip to ESPN") resolves to
    the user's actual channels.

    ``llm_alternatives`` are readings from the audio-intent model — the artist
    and title it heard, written in the NAME's own script. Distinct from
    ``alternatives`` (a recogniser's other guesses at the same sound) because
    the two deserve different trust: a model reading may reach the paid
    fan-out, a phonetic one may not. Keeping them in one field would make that
    distinction unexpressible.

    ``iptv_only`` is the playback-capability gate: when the caller is a device
    that can ONLY play the user's own IPTV (the Tizen TV remote — no YouTube /
    embed engine), resolve EXCLUSIVELY against their registered channels and
    skip the whole free catalog + the YouTube/CazéTV short-circuits. This keeps
    the agent from spending a catalog turn on something the device can't render
    (the frontend gate would drop it anyway); see the phone-remote page.

    Short-circuit: a clear World-Cup / CazéTV request ("jogo do Brasil",
    "assistir Copa", "CazéTV") resolves the channel's current live broadcast
    directly and auto-plays it — no fan-out, no ranking. Free, Portuguese,
    embeddable. Falls through to the normal search if nothing is live.
    """
```

```
# (linha 1634)
    # IPTV-only target: the only playable universe is the caller's own channels.
    # Resolve there and return its native relevance order (search_user_iptv
    # already ranks by name match) — do NOT run the catalog ranker over channels,
    # and never reach YouTube/CazéTV (those are unplayable on this device).
```

```
# (linha 1655)
    # User-scoped live_tv reads the caller's OWN IPTV channels, so its result
    # isn't shareable — never cache it. Every other fan-out is deterministic for
    # (query, kind, country) and identical across users → safe to cache, which
    # is what stops repeat/popular "play X" from re-spending YouTube quota.
```

```
# (linha 1661)
    # A rejection ("not this one?") must bypass BOTH caches — the 1h ranked
    # cache here and the permanent resolution index below. Either would hand
    # straight back the track the user just refused. This is the one path that
    # deliberately re-pays quota, which is why it only runs on an explicit
    # user action and never automatically.
```

```
# (linha 1668)
    # PERMANENT RESOLUTION INDEX — checked BEFORE the 1h ranked cache.
    #
    # THE ORDER MATTERS, and it used to be the other way round. The ranked
    # cache is a snapshot of one fan-out; the index is a VERIFIED fact about
    # a song. Checking the cache first meant an hour-old snapshot, written
    # before that song was ever attributed, outranked the verified row for
    # the rest of the hour — and on a popular query the cache is refreshed
    # by traffic, so "the rest of the hour" never ends. Measured: a bare
    # "infiel" resolved to Rocío Durcal while "marilia mendonca infiel"
    # resolved correctly, the signature of this exact split.
    #
    # It costs nothing to lead with the index: it is one BatchGet against
    # DynamoDB, spends no YouTube quota, and a miss falls straight through
    # to the cache read below, which is unchanged.
    #
    #
    # A video id is stable for years, so a track we have EVER resolved never
    # needs re-resolving on a clock. This turns quota from a per-search tax
    # into a per-newly-discovered-track cost, and — more importantly — makes
    # search keep working when the daily quota is exhausted or the API is down.
    #
    # Music only: a live-TV or movie "id" is not a stable fact the same way (a
    # 24/7 stream re-publishes under new ids), and those surfaces already have
    # their own stale-while-revalidate stores.
    # `want_choices` callers need a MENU, and a resolution hit returns exactly
    # one envelope with no candidates. That is right for "play X" (one answer,
    # zero quota) and wrong for a party, where the whole interaction is picking
    # from a list — a party search that returns a single forced result reads as
    # broken. Measured in production: 'shallow', 'bohemian rhapsody' and 'sweet
    # child o mine' each returned 1 item because they were indexed, while an
    # unindexed query returned 13.
    # THE MERGED STORE FIRST — and `want_choices` no longer excludes anyone.
    #
    # The bypass this replaces read `not want_choices`, because a one-winner
    # index hit returns a single envelope with no candidates and a party
    # "reads as broken" when it gets one forced version. That was true of the
    # SHAPE, not of the idea: the merged store keeps candidates, so a caller
    # asking for choices gets choices and a caller asking to play gets the
    # top-ranked one. Same rows, different reader — which is exactly why
    # karaoke needed a second store and now does not.
```

```
# (linha 1721)
    # POR QUE `_merged_lookup` DEVOLVE CANDIDATOS, E NAO UM VENCEDOR.
    #
    # A leitura antiga resolvia uma query para UM vencedor gravado, e era por
    # isso que o karaoke tinha de pula-la (`want_choices`) e manter uma segunda
    # loja. Devolver candidatos deixa os dois apps lerem as MESMAS linhas e cada
    # um ranquear para a sua propria pergunta.
    #
    # The reverification ladder went with it. It existed because a row was
    # written from the best pool available at one moment and could freeze a
    # cover forever ("thunderstruck" served a guzheng cover for weeks). With
    # candidates kept and RANKED AT READ TIME, improving the ranker fixes
    # every banked song retroactively — there is nothing stale to re-check.
```

```
# (linha 1746)
    # Which reading to actually SEARCH with. Only one — a second fan-out
    # would cost another 100 YouTube units, and quota is the binding
    # constraint on the whole product.
    #
    # A command verb is noise to a search engine: "toca pink floyd" returns
    # worse results than "pink floyd" because the extra token matches
    # nothing and dilutes the rest. So when a strip was confident, search
    # the stripped reading. When it was NOT confident ("toca raul", where
    # the whole thing may be the song title), search the utterance as
    # spoken — the index lookup above already tried both for free.
```

```
# (linha 1760)
    # Provider order is informational — fan-out is parallel. LibriVox is
    # the only audiobook-shaped catalog, Jamendo the only CC-music catalog
    # we hit (self-disables when JAMENDO_CLIENT_ID is unset), and IA spans
    # public-domain video + audio + live concerts. YouTube is the catch-all
    # for popular content. IPTV ONLY runs for live_tv intents and only
    # when we have a user_sub to scope the lookup.
```

```
# (linha 1767)
        # Music intent → restrict YouTube to the Music category so a song
        # search can't return comedy / talk-show / reaction clips. Fetch a deep
        # page (_PROVIDER_FETCH) regardless of the caller's display limit — free
        # for YouTube (per-call quota) and fills the shared cache for the radio.
        # `interactive` is forwarded, not assumed. A guest who typed a song
        # title must be able to spend the day's last units to find it —
        # discovery of NEW content is what the quota is for. Background refills
        # pass False and yield to them once the reserve is reached.
        # `published_within_days` goes to YouTube ONLY. The other three have no
        # equivalent — Archive and LibriVox are public-domain catalogues where
        # upload date says nothing about the recording, and Jamendo's is a
        # licensing date. Passing it to them would filter on a meaningless field
        # rather than degrade gracefully. Radio, the only caller that asks for
        # recency, discards every non-YouTube result anyway.
```

```
# (linha 1784)
    # O JAMENDO NÃO É CONSULTADO POR NOME DE ARTISTA, e a razão é medida.
    #
    # Ele é o único acervo Creative Commons com MP3 DIRETO — o que continua
    # tocando com a tela desligada e não gasta quota do YouTube. Isso vale, e
    # nos moods ele entrega bem: `piano`, `lofi`, `ambient`, `jazz` e `reggae`
    # devolvem 5 faixas apropriadas cada.
    #
    # Mas um artista famoso é exatamente o que um acervo CC não tem, e a busca
    # dele casa PALAVRA SOLTA em vez de abster-se. Medido na API viva com a
    # chave de produção, 3 de 10 artistas devolveram lixo:
    #
    #     Creedence Clearwater Revival -> "Revival"       / Kellee Maize
    #     Queen                        -> "Who Cares"     / Sam Brown
    #     Eagles                       -> "Eagles Flight" / Voices of Oblivion
    #
    # Isso chegou a uma fila de rock clássico do usuário: `Me and Billy Barnum`
    # e `Chronos` entre Rolling Stones e Fleetwood Mac.
    #
    # ⚠️ O COMENTÁRIO ANTERIOR AFIRMAVA "Jamendo returns 0 for every artist
    # name" e essa medição envelheceu — era verdade e deixou de ser. Uma medida
    # registrada em comentário precisa ser refeita antes de virar argumento.
```

```
# (linha 1810)
    # ARCHIVE E LIBRIVOX FORAM REMOVIDOS, e a medição é inequívoca.
    #
    # Eles rodavam só para `hinted_kind in ("audiobook", "podcast")` — uma
    # superfície que ESTE APP NÃO TEM. Sete dias de log em produção mostram as
    # únicas chamadas ao LibriVox sendo por "pagode", "samba", "americana" e
    # "bluegrass", todas 404: o app perguntava por livro falado enquanto o
    # usuário queria pagode.
    #
    # E a contribuição ao catálogo é ZERO, contada e não estimada: 444.615
    # linhas varridas no índice de produção, **0 com adapter != youtube**.
    #
    # O Archive também casava sigla — pedir a banda "REM" trazia "REM Phase" e
    # "Signora della fase REM", porque ele indexa a fase do SONO. Bootlegs do
    # Grateful Dead chegaram a entrar numa fila do Queen, pontuando 0,00 de
    # relevância contra a semente.
    #
    # Os provedores continuam existindo em `providers/`. Se um dia o produto
    # ganhar uma superfície de livro falado, é lá que ela começa — mas nada em
    # `find_all` os chama, e por isso não há mais como um pedido de música
    # receber um capítulo de romance.
```

```
# (linha 1849)
    # Drop YouTube videos that are deleted / private / non-embeddable BEFORE
    # ranking, so a dead video can never become the auto-play winner and dead
    # cards never reach a rail. Free (oEmbed, no Data API quota), cache-backed,
    # fail-open. Runs on the fan-out path only; the cached result is already
    # filtered, so cache hits inherit it for the TTL window.
```

```
# (linha 1856)
    # Drop what the user already rejected. Applied to the POOL, before ranking,
    # so the runner-up is promoted properly rather than the winner simply being
    # sliced off the front — and so the model verifier, if it runs, never sees
    # the refused track as an option.
```

```
# (linha 1868)
    # Enrich YouTube candidates with GROUND-TRUTH duration / category / topic via a
    # single batched videos.list (1 quota unit per <=50 ids, vs the 100 the search
    # already cost — ~1% overhead, paid once per query window since the ranked
    # result is cached). This is what lets the ranker DEFINITIVELY drop multi-hour
    # compilations + <45s Shorts and demote reactions/docs, instead of guessing
    # from the title — the founder's "don't cache a poor pick" concern. Degrades to
    # title-only heuristics ({} enrich) under a tripped quota.
```

```
# (linha 1878)
    # WHO ACTUALLY PERFORMS THIS SONG. Only worth asking when the user named a
    # song rather than an artist or a vibe: an artist query already carries the
    # name (entity-match handles it) and a genre has no performer. One keyless,
    # uncapped Last.fm call, cached 7 days — it does not touch YouTube quota.
    #
    # Threaded onto every enrich row (not passed separately) because `_rank`
    # hands `_score_envelope` exactly `enrich[src]`, so this is the seam that
    # already reaches scoring.
```

```
# (linha 1900)
    # Language-agnostic reaction/tutorial/doc/comedy filter: for a MUSIC intent,
    # drop YouTube results whose videos.list categoryId is clearly NON-music
    # (structural taxonomy, works in every language — no keyword lists). Guarded so
    # it never empties the pool (only drops when something survives) and never
    # fires without enrichment (tripped quota → no category → keep).
```

```
# (linha 1914)
    # Rank a generous pool for the SHARED cache (independent of this caller's
    # display limit) so a later caller with a bigger limit — e.g. the radio's
    # 25-per-seed — is served the full pool from one search, not capped to an
    # earlier small-limit caller's slice. The caller still gets only its slice.
```

```
# (linha 1920)
    # Where the RULES are uncertain, ask a model. Only there.
    #
    # The deterministic classifiers are fast, free and reproducible, and they
    # handle the common shapes. But they only catch what someone thought to
    # encode: measured against 3,879 real titles, 126 carried a derivative
    # marker the patterns missed, and 5 queries still auto-played a remix
    # because the marker sat INLINE ("Alors on Danse & Everyday Coolin
    # Remix") instead of in a suffix. Adding a pattern for inline markers
    # would fix those 5 and miss the next shape — which is the overfitting
    # this guards against.
    #
    # Measured on the corpus: ~8% of specific asks are uncertain, so this is
    # one cheap call on roughly one search in twelve, not per result. A
    # failure or timeout keeps whatever the rules chose, so the model can
    # improve an uncertain answer and can never break a confident one.
```

```
# (linha 1939)
            # A decline only ABSTAINS when the rules also thought the winner
            # was a derivative. Measured on the corpus, the model's declines
            # were right about remixes and wrong about live recordings — it
            # rejected "Grateful Dead · 1987" (a live band, where the live
            # show IS the answer) and "Catfish and the Bottlemen". Requiring
            # both to agree keeps the declines that caught real remixes and
            # drops the ones that would have refused good music.
            # A PARTIAL match is the second legitimate reason to doubt. When
            # part of what the user said is unaccounted for AND the model
            # says none of these is the recording, both are pointing at the
            # same thing — that is exactly the "Превед AC/DC" shape, where
            # "thunderstruck" appears nowhere. Without this the decline is
            # discarded and the wrong song plays anyway.
```

```
# (linha 1956)
                # The model looked at the pool and said none of these is the
                # recording asked for. That is a judgement the rules cannot
                # make: measured on the corpus, "stromae alors on danse" and
                # "Luis Fonsi, Despacito" returned pools containing ONLY
                # remixes, and the rules picked the least-bad one because
                # something always has to rank first. Declining turns that
                # into the honest "here are the options, you choose".
```

```
# (linha 1970)
            # `verified is None` here means the model DECLINED but the rules
            # disagreed, so the branch above did not take it. The stated
            # policy is "keep whatever the rules chose" — but without this
            # null guard that case fell into the override branch and crashed
            # on `verified.title`, taking the ENTIRE search request down with
            # an AttributeError. Not theoretical: hit on "toca pink floyd"
            # against an archive-only pool, which is exactly the degraded
            # cold-start path a first-time user gets when the quota is spent.
```

```
# (linha 1990)
        # Do NOT cache a result produced while a provider was down.
        #
        # The cache is cross-user and lasts an hour, so a degraded search
        # gets served to everyone who asks the same thing — a transient
        # YouTube outage becomes an hour of bad answers long after YouTube
        # recovered. Observed exactly that: a search run during a quota trip
        # cached an Internet-Archive-only pool, and "nirvana lithium" then
        # returned live Disco Biscuits bootlegs with YouTube fully healthy.
        #
        # Skipping the write costs one re-search; writing it costs an hour of
        # wrong results for every user.
        # Applies to EVERY kind, not just music. The `hinted_kind == "music"`
        # scope let the video path cache degraded pools freely, and it showed:
        # production's "From YouTube" cold-start seed was cached holding five
        # archive.org uploads and zero YouTube — on a rail literally titled
        # "From YouTube". Video has the same cross-user hour-long cache and
        # the same fallback providers, so it has the same failure.
        #
        # `is_unavailable()` rather than `is_quota_tripped()` for the reason
        # in youtube.is_unavailable: a missing key degrades results without
        # ever tripping the breaker.
```

```
# (linha 2013)
            # ONE user's rejection is not a global fact. "hello" meaning Adele
            # to this person does not make Lionel Richie wrong for everyone,
            # and both caches here are cross-user — writing a personalised
            # result into them would hand the next listener a pool that had a
            # legitimate song silently removed.
```

```
# (linha 2024)
    # Record the resolution permanently, so this query never costs quota again.
    #
    # This write has no TTL and is global across every user, and until the
    # relevance gate existed the only condition on it was "the ranker picked
    # someone" — a bar a confidently-wrong result on a garbled query clears
    # easily. Combined with `forget()` having had no callers, one bad pick
    # became an immortal fact served to everyone who ever phrased the query
    # the same way.
    #
    # So the bar here is deliberately HIGHER than the bar for playing the
    # track once. Playing the wrong song is recoverable in three seconds;
    # freezing it forever is not, and the asymmetry in cost should show up
    # as an asymmetry in threshold.
```

```
# (linha 2038)
        # A pick that matched only on the CHANNEL, for a query that names a
        # real SONG, must never be frozen — the index has no TTL, so a wrong
        # answer here is permanent and global.
        #
        # Measured live, all three were frozen and served the wrong song:
        #   "trem bala"   -> "Se Não Valorizar"        (the BAND Trem Bala)
        #   "flor de lis" -> "Todas as Ruas do Amor"   (the BAND Flor-de-Lis)
        #   "juice"       -> "Empty Out Your Pockets"  (Juice WRLD, wrong track)
        #
        # The existing guards cannot catch this: `_worth_remembering` sees
        # score 1.00 (the channel matched), and `_channel_actually_performs_it`
        # is True because the band really does perform its own song. Only
        # `_names_a_real_song` distinguishes them from "pink floyd"/"oasis",
        # where the ask IS the artist and any of their tracks is correct.
```

```
# (linha 2063)
            # ONE write, to the one store. The legacy pair of rows — a
            # query row plus a conditional track row — is gone: the query
            # phrasing is an ALIAS pointing at the song, and the song holds
            # candidates rather than a frozen winner.
            # ⚠️ QUANDO O CHAMADOR SABE QUEM É, NÃO SE ADIVINHA. Uma consulta
            # DIRIGIDA foi construída a partir de um alvo com artista e título
            # ("Romeo Santos Promise (feat. Usher)"), e o rádio conhece os
            # dois. `cached_canonical_artist` tenta redescobrir isso a partir
            # da string e devolve `None` — MEDIDO, para TODAS as consultas
            # dirigidas:
            #
            #     "Romeo Santos Promise (feat. Usher)"  -> None
            #     "Fleetwood Mac Landslide"             -> None
            #     "Justin Bieber Baby"                  -> None
            #
            # Com `None` a escrita caía no `winner.subtitle`, que é o nome do
            # CANAL do YouTube, e a linha ia para uma chave que o pedido nunca
            # consulta. MEDIDO: 5 visitas de `musica romantica` gastaram 3
            # buscas, acertaram o vídeo ("Romeo Santos - Promise ft. Usher") e
            # a cobertura do top 20 ficou em 1 — depois caiu para 0.
            #
            # É a mesma forma que este projeto já registra em
            # `a-chave-derivada-do-pedido`: a identidade vem do OBJETO, nunca
            # da pergunta.
```

```
# (linha 2096)
            # DUAL-WRITE to the merged store. The old write above is untouched
            # and still serves every read, so this cannot affect a user until
            # the read flip — it only stops the new store from starting empty.
            #
            # Best-effort by construction: a failure here costs a re-paid search
            # AFTER the cutover and nothing at all before it, so it must never
            # surface on the search path.
```

### find_all

```
# (linha 2122)
    """`_find_all`, com UM evento terminal — o que a busca concluiu.

    ⚠️ O DEFEITO QUE ISTO CONSERTA: `_find_all` tem SETE pontos de saída e
    nenhum deles dizia o que a busca decidiu. Ela loga os caminhos
    EXCEPCIONAIS (cache skip, provedor falhou, o modelo recusou tudo) e os
    pulos — e nada no caminho NORMAL. Uma busca bem-sucedida que devolve a
    faixa ERRADA emitia `home_discovery_fanout` e mais nada.

    Não existia o equivalente de `radio_batch_built` para a busca, então "por
    que esta estação veio ruim" parava na fronteira entre os dois módulos.

    ⚠️ UM ENVOLTÓRIO, E NÃO SETE `log.info`. Os sete retornos são de ramos
    diferentes e um deles é o mais comum (o hit do índice, que retorna sem
    log nenhum); instrumentar um por um deixaria justamente esse de fora, que
    é o que aconteceu com todas as outras tentativas de rastrear este módulo.
    """
```

```
# (linha 2146)
    # ⚠️ UM ALVO NOMEADO TEM TÍTULO ESPERADO, e é isso que torna este corte
    # possível sem esvaziar rádio nenhum.
    #
    # O piso de relevância existia só para o VENCEDOR, decidindo autoplay, e o
    # comentário lá diz por quê: "a station seed has no expected title, so its
    # relevance is near zero by construction and gating it would empty every
    # radio". Verdade para `"80s rock"` — e FALSO para `"Def Leppard Rocket"`,
    # que o chamador construiu a partir de um alvo com artista e título.
    #
    # O CUSTO DE NÃO TER ISTO, medido numa partida fria: a busca por
    # `'T.A.X. Slipping Away'` devolveu nove faixas, e SETE marcavam
    # relevância **0.00** — Future, Céline Dion, ABBA. As sete entraram no pool
    # da estação, porque `admit` julga estrutura e duplicata, nunca "isto é o
    # que eu pedi?".
    #
    # A separação é larga e medida em cenas de vários mercados:
    #
    #     alvo legítimo    U2, Def Leppard, Cartola, Amália    1.00
    #     Nusrat (canal de terceiro)                            0.67
    #     falso "Axel"                                   0.30 a 0.67
    #     Future / ABBA / Céline num alvo de rock               0.00
    #
    # ⚠️ E NUNCA ESVAZIA: se o corte levar tudo, devolve o que veio. Uma
    # estação com uma faixa errada é ruim; uma estação vazia é pior, e é o
    # defeito que `test_the_tail_of_the_pool_is_not_discarded` já prende.
    # ⚠️ O TERCEIRO ESTADO, e a falta dele deixava TODO pedido de gênero sem
    # conferência nenhuma.
    #
    # Havia só dois: alvo nomeado (exige artista+título) e nada. Mas
    # `alvo_nomeado` só liga quando TODAS as sementes têm 3+ palavras
    # (`radio._marca_alvos_do_conjunto`), e uma semente de gênero é um NOME DE
    # ARTISTA — uma ou duas palavras. MEDIDO, nenhuma cena do mundo passa:
    #
    #     forró         Falamansa, Luiz Gonzaga, Xangai      não
    #     classic rock  Queen, Pink Floyd, The Beatles       não
    #     jazz          Miles Davis, John Coltrane           não
    #     k-pop         BTS, BLACKPINK, TWICE                não
    #
    # O comentário acima está meio certo: "uma semente de estação não tem
    # título esperado" vale para `"80s rock"` (frase descritiva) e NÃO vale
    # para um nome de artista, que tem expectativa verificável — o resultado
    # deveria ser DESSE artista. `seed_is_artist` já carregava essa distinção e
    # era usado para uma coisa só: decidir se chama o Jamendo.
    #
    # ⚠️ E É SÓ PARA NOME PURO, POR MEDIÇÃO. Apliquei o corte às 16 buscas em
    # cache de uma execução real: nas de artista+título ele é agressivo e
    # imprevisível — `'Alceu Valença Anunciação Cutaway Carvalho Lutheria
    # Violão'` mantinha ZERO de 24. Para nome puro é quase binário, porque o
    # nome casa ou não casa:
    #
    #     piso 0.5   Xangai 21/24   Trio Forrozão 21/23
    #     piso 1.0   Xangai 21/24   Trio Forrozão 20/23
    #
    # O CUSTO DE NÃO TER: a busca por `Xangai` devolveu 24 candidatos e os três
    # das posições 21-23 eram `Nicki Minaj - Shanghai`, `Lee Marrow - Shanghai
    # (1985)` e `Orange Caramel - Shanghai Romance` — a cauda onde o YouTube
    # esgotou o relevante e passou a casar a PALAVRA em outra língua. As três
    # entraram no pool de forró, que é cross-user e sem TTL.
    #
    # ⚠️ NÃO É LISTA DE NOMES. `relevance_of` mede casamento entre a query e o
    # candidato; vale igual para `Chicago`, `Kansas`, `Boston`, `Cidade Negra`
    # e `石川さゆり`. O Last.fm não errou: `Xangai` está na tag `forro` na posição
    # 46, legitimamente, e os três ruídos não estão na tag.
    #
    # Prende: `test_a_busca_por_nome_confere_o_nome.py`.
```

### _artist_pick

```
# (linha 2242)
    """An ARTIST ask, answered from the artist's banked catalogue.

    THE PROBLEM. Asking "metallica" four times played the same song four times.
    The alias for an artist points at ONE song key — whichever track won the
    search that first wrote it — so the index served one candidate and every
    downstream layer starved. Ten Metallica tracks were banked; nine were
    unreachable by voice.

    VARIETY THAT IS ALWAYS CORRECT, from three pieces that already exist:

      `song_store.by_artist`  the catalogue, one Query, zero YouTube quota
      `artist.famous_first`   the artist's OWN Last.fm order, cached 7 days
      `track_quality.banded`  quality picks the band, chance picks within it

    Fame is what makes chance safe. Measured for Metallica: the fame table
    positions 5 of the 10 banked tracks, and they are exactly the ones anyone
    means (Enter Sandman, Nothing Else Matters, Master of Puppets, One) — the
    unpositioned five are rehearsal takes and belong at the back. So the top
    band holds the hits and the shuffle only reorders WITHIN it.

    NOTHING IS WRITTEN. The song index and the 1h fan-out cache are both
    CROSS-USER, so a per-listener preference recorded in either would narrow
    everybody's results. The variety lives entirely in this read: a local RNG
    and a demotion pass, no `remember_alias`, no `upsert`. Writing an alias
    here for speed is exactly the bug being fixed — do not add it back.

    Returns None when the query does not name a banked artist, and the caller
    falls through to the paid fan-out exactly as before. Pure addition.
    """
```

```
# (linha 2300)
        # ONE ROW IS NOT ONE SONG. A song key is built from what someone SAID,
        # so one recording accumulates a row per spelling — measured on Queen's
        # 16 banked rows: "bohemian rapsody" (a typo), "bohemian rhapsody" and
        # "queen" (the frozen-alias row this whole rung exists to route around)
        # are all Bohemian Rhapsody, and "under pressure" has three rows too.
        # Six rows, three songs. Left in, the pool double-counts a hit and the
        # variety serves the same recording twice while calling it two picks.
        #
        # `clean_title(artist=...)` is the fold that already treats those as
        # one everywhere else.
        #
        # WHICH upload survives is decided by `_score_envelope`, the same
        # version ladder that prefers an official video over a lyric video
        # everywhere else in this file — NOT by row order. `by_artist` is a
        # DynamoDB prefix query, so its rows arrive sorted by sort key, which
        # is ALPHABETICAL: keeping the first would have kept the row spelled
        # "bohemian rapsody" over the one spelled correctly, purely because
        # "rap" sorts before "rha".
```

```
# (linha 2328)
        # ⚠️ UM PEDIDO ESPECÍFICO NÃO PODE SER RESPONDIDO POR SORTEIO.
        #
        # Este degrau existe para "toca Metallica" e sorteia de propósito — a
        # variedade é o recurso. Mas ele dispara em QUALQUER leitura cujo
        # `artist_key` tenha catálogo, e o modelo de voz manda o artista
        # sozinho em `llm_alternatives`. Medido em produção:
        #
        #     dito:      "Midnight Oil Beds Are Burning"
        #     leituras:  ['midnight oil beds are burning', 'midnight oil', ...]
        #                                    ↑ esta casou, e o dado escolheu
        #     tocou:     "Minutes to Midnight"
        #
        # A música pedida estava no índice o tempo todo
        # (`s1|midnight oil|beds are burning`, 3 candidatos) e a FILA a colocou
        # em primeiro — as duas leem a mesma partição, mas a fila ordena por
        # fama de forma determinística e este degrau embaralha a banda de topo.
        # "Beds Are Burning" e "Minutes to Midnight" estavam ambas no topo, e o
        # dado escolheu a errada. A fila nunca teve dado para rolar.
        #
        # ⚠️ A REGRA NÃO É "SOBROU TEXTO", que foi a primeira tentativa e
        # quebra: "toca pink floyd" deixa o resíduo `'toca'` e seria lido como
        # pedido específico — um verbo em qualquer idioma quebraria isso.
        #
        # A pergunta certa é se o resíduo nomeia uma MÚSICA QUE EXISTE no
        # catálogo deste artista. É um teste em memória sobre `by_song`, que
        # acabou de ser construído: zero I/O novo.
        #
        # E o resíduo que é o PRÓPRIO NOME não conta: `clean_title` se recusa a
        # reduzir a nada, então "Cartola" sozinho devolve `'cartola'` — e
        # Cartola tem uma música chamada "Cartola". Sem esta guarda, pedir o
        # artista viraria pedir aquela faixa.
        #
        # Medido em 12 casos (inglês, português, espanhol, com acentos): 12/12.
        # "toca Metallica" segue sorteando, porque ali o resíduo é o próprio
        # nome — a guarda só age no caso que hoje erra sempre.
        #
        # ⚠️ ESTA REGRA JÁ EXISTE UMA CAMADA ABAIXO, em `router.py`:
        # `if title and title in normalise(query): return []` — que suprime a
        # lista de navegação quando o pedido nomeia uma música. O princípio
        # estava certo e uma camada tarde demais: ele não desfaz a faixa que
        # este degrau já escolheu.
```

```
# (linha 2381)
        # THE RANK, NOT THE POSITION. Rebuilding a rank from where a track
        # landed in `famous_first`'s output gave every unranked rehearsal take
        # a low integer — so `fame_score` read a deep cut as rank 5 (0.80, top
        # band) instead of `MISSING_FROM_TABLE` (0.15, bottom band), and chance
        # picked between hits and outtakes as equals. `fame_ranks` keeps the
        # three outcomes apart, which is the whole reason fame can gate chance.
        #
        # `famous_first` orders the TAIL that goes back to the caller; the pick
        # below scores from `fame_ranks` directly and does not depend on it.
```

```
# (linha 2393)
        # CORRECTNESS FIRST, THEN FRESHNESS — and they must not share a scale.
        # This used to be one number (`fame_score * 0.25` when recently heard),
        # which quietly made "you just heard this" convertible into "this is
        # the wrong kind of track": a demoted rank-6 hit scored 0.19 and landed
        # among the rehearsal takes. Recency is now a tiebreak WITHIN the tier
        # that `top_tier` already judged good, so it can reorder good tracks
        # and can never promote a bad one.
```

```
# (linha 2404)
        # DEMOTE WHAT WAS JUST HEARD, NEVER DROP IT. An artist with three
        # banked tracks and three recent plays must still answer — the same
        # rule `_playable` and `round_robin_by_key` already follow. `eligible`
        # is non-empty by construction, so that guarantee is structural here.
```

### _merged_lookup

```
# (linha 2446)
    """Answer from the merged store, or None to fall through to the fan-out.

    RANKS AT READ TIME. The store keeps candidates and no verdict, so the
    winner is decided here, now, by the current ranker — which means improving
    `_score_envelope` improves every already-banked song retroactively, with no
    re-search. Freezing a winner into storage is what let the two old stores
    disagree on 97 of 514 shared songs.

    `want_choices` changes only what is RETURNED, never what is read: a party
    gets the whole ranked list, a play request gets the top one. That is the
    entire reason the old `want_choices` bypass can go.

    Never raises: any failure returns None and the caller pays for a search,
    which is exactly the pre-index behaviour.
    """
```

```
# (linha 2462)
        # Every reading of the utterance, so a Portuguese command can hit a row
        # resolved from English. The alias carries the phrasing; the derived
        # song key catches a phrasing nobody has typed before.
        # BOUNDED. Each reading is a cached read — cheap, but not free — and
        # the readings list is confidence-ordered, so the tail is not worth
        # paying for. `_MAX_TRACK_KEY_READINGS` is the same cap the old
        # `_track_keys_for` applied.
```

```
# (linha 2473)
        # THE ARTIST RUNG COMES FIRST, and the ordering is the whole design.
        #
        # It cannot go after the alias lookup — that was the first attempt and
        # it never ran: the alias for "metallica" RESOLVES, to one song, which
        # is precisely the bug. Asking "did the alias miss?" answers the wrong
        # question. The right one is about the UTTERANCE: does it name an
        # artist we have a catalogue for?
        #
        # `by_artist` answers that exactly, and for free — one Query (~106ms),
        # zero YouTube quota. It returns rows for "metallica" and "pink floyd"
        # and ZERO for "master of puppets" and "enter sandman", because
        # `song_key` puts the artist in the key's first field: a song merely
        # TITLED "Metallica" is stored as `s1|thatband|metallica` and cannot
        # match. So a specific ask falls straight through to the song ladder
        # below, unchanged and still deterministic.
```

```
# (linha 2495)
            # `alone` tells the store whether a fully-rejected row is the only
            # thing standing between the caller and an empty answer. With
            # several keys behind one phrasing it is not, so a rejected row
            # drops out instead of rejoining the competition.
            #
            # Measured: "enter sandman" resolves to six rows, four of them
            # wholly rejected — and Motörhead's cover beat Metallica's own
            # official upload because those four were being resurrected one by
            # one, each of them individually "the last thing left".
```

```
# (linha 2512)
            # No alias yet — the phrasing has never been asked before, or the
            # song was HARVESTED, which files it under (artist, title) with no
            # user phrasing attached at all.
            #
            # So derive the key. Attribution supplies the artist half: without
            # it a bare "thunderstruck" derives `|thunderstruck` and can never
            # reach the harvested `ac dc|thunderstruck`, which would make the
            # whole enumerated catalogue unreachable from a bare title — the
            # exact failure `harvest_channel` exists to avoid.
```

```
# (linha 2539)
        # WHO ACTUALLY RECORDED THIS. Without it the ranker cannot tell a
        # cover from the record and scores by channel authority alone —
        # measured on these very candidates, Stone Temple Pilots' "Creep"
        # scored 1.500 against Radiohead's 1.114, so the store served the
        # wrong band. `cached_canonical_artist` is a DynamoDB read, no
        # network, no quota; absent attribution simply changes nothing.
```

```
# (linha 2575)
        # `_rank`'s contract: `others` EXCLUDES the winner (`deduped[1:limit]`),
        # and `winner` is None when the ranker abstained — a near-tie between
        # genuinely different songs, or a relevance score below the autoplay
        # floor. Returning `others[0]` as the answer would hand back the
        # RUNNER-UP, which is what served a lyrics-overlay reupload of "Creep"
        # while Radiohead's original sat first in the list.
```

```
# (linha 2594)
        # THE PERFORMER GATE, ON THE READ PATH TOO.
        #
        # It guarded the WRITE only, so rows banked before it shipped are
        # served forever unchecked — and the index has no TTL. Measured across
        # 97 real aliases, the served winner FAILS this gate 11% of the time:
        # `adele hello` and `beyonce halo` both answer with BrunoTraductor
        # Official (a lyrics-overlay reuploader) while Adele's and Beyoncé's
        # own uploads sit in the same pool, and `bruno marrone praca` answers
        # with SABRE Channel over the duo's own.
        #
        # Costs no YouTube quota: `performs_track` is a cached Last.fm read,
        # and the menu path (`_menu_performers_only`) already pays it.
        #
        # PROMOTES, never empties — the same rule as everywhere else here. If
        # nothing in the pool passes, the original winner stands: the gate
        # abstains on obscure titles by design, and refusing the long tail is
        # the failure it was built to avoid.
```

### _dual_write_song

```
# (linha 2629)
    """Mirror a resolved song into the merged store. Never raises.

    Writes the CANDIDATES, not just the winner — that is the whole point of the
    new shape. The fan-out already paid for them and the old store threw them
    away, which is why karaoke had to run its own search for songs music had
    already resolved.

    `categoryId` is carried across because `_score_envelope` reads it for the
    non-music penalty, and re-fetching it later would cost YouTube quota. It is
    a fact about the video, not a verdict about which candidate wins.
    """
```

```
# (linha 2643)
        # ⚠️ O TÍTULO DA BUSCA NÃO É O NOME DA MÚSICA quando o ouvinte pediu
        # só o ARTISTA — e esse é o pedido mais comum que existe.
        #
        # `title` chega como `_strip_artist(search_query, artist)`: a busca
        # menos o nome do artista. Para "alcione a loba" isso dá "a loba", que
        # é certo. Para "alcione" não sobra nada a tirar, e o resultado é o
        # próprio nome do artista — então a chave vira `s1|alcione|alcione`,
        # uma linha cujo TÍTULO é o artista.
        #
        # ⚠️ E O EFEITO É PERDA DE CATÁLOGO PAGO, não uma chave feia. A linha
        # guarda até 8 candidatos, que são 8 MÚSICAS DIFERENTES — "A Loba",
        # "Gostoso Veneno", "Não Deixe O Samba Morrer" — empilhadas sob uma
        # chave que nenhuma consulta por nome de música alcança. Medido no
        # índice vivo:
        #
        #     309 linhas colididas (4,2%)  ->  2.406 músicas dentro delas
        #     2.102 (87%) SEM chave própria — pagas com busca e inalcançáveis
        #
        # A correção é usar o título do VENCEDOR, que é um fato sobre o vídeo,
        # quando o título derivado da busca é só o artista de volta. O vencedor
        # já está aqui, e `parts` limpa o nome do artista de dentro dele.
```

```
# (linha 2679)
            # ⚠️ A REGRA ÚNICA, e ela só BARRA o que é comprovadamente não
            # música. Antes esta gravação não perguntava nada: a colheita
            # exigia `categoryId == 10` e a busca gravava `None` em silêncio —
            # a mesma pergunta com duas respostas no mesmo índice.
            #
            # ⚠️ E `NAO_SEI` ENTRA. Exigir a categoria aqui cortaria 30% de
            # jazz e 27% de queen por um campo que ninguém preencheu; o
            # `refresh_sweep` completa depois, agora que enxerga lacuna.
```

```
# (linha 2699)
                # ⚠️ QUAL GRAVAÇÃO TOCAR, e vem na MESMA resposta já paga.
                # A busca gravava a linha sem ele enquanto a colheita o
                # mandava, então a mesma música tinha a contagem ou não
                # dependendo de qual caminho a descobriu primeiro. É a
                # assimetria que `_o_canonico_primeiro` não tem como resolver.
```

```
# (linha 2713)
        # THE BARE TITLE IS ITS OWN PHRASING, and the most likely next one.
        # Somebody who just heard "Problem Child" asks for "problem child",
        # not for the phrasing that happened to resolve it first.
        #
        # Without this, that ask depends on `cached_canonical_artist` to supply
        # the artist half of the key — and THAT cache expires in 7 days, while
        # the song row is permanent ("NO TTL, EVER"). Measured on production:
        # 37 of 50 indexed songs (74%) had already lost their attribution, so a
        # bare-title ask for a song we own re-paid a 100-unit search. One of
        # them was literally `titleRaw="Problem Child"` with `artistRaw="AC/DC"`
        # sitting in the same row.
        #
        # An alias is a POINTER and carries no TTL, so this converts a fact we
        # already paid for into one that stays reachable. Cheap: one write on a
        # path that just did a fan-out.
```

### _names_a_real_song

```
# (linha 2739)
    """Is this query the name of a SONG, as opposed to only an artist?

    THE distinction `relevance` structurally cannot make. Its score pools title
    and channel tokens — deliberately, so "play pink floyd" matches every track
    on that channel — which means an artist-name ask and a same-named-song ask
    are IDENTICAL to it. Measured: "trem bala", "flor de lis", "juice",
    "pink floyd" and "oasis" all score 1.00 with title_covered 0.00.

    Only world knowledge separates them, and attribution already holds it:
      * "trem bala"   -> Filipe Ret   (a song exists; the band is not the ask)
      * "flor de lis" -> Djavan
      * "juice"       -> Lizzo
      * "pink floyd"  -> None         (no song by that name)
      * "oasis"       -> "Oasis"      (echoes the query: the NAME IS the artist)

    The echo check is what keeps "Oasis" safe — a canonical artist equal to the
    query means we learned nothing about a song. Verified on 242 corpus
    queries: the rule has an opinion on 13, and every one is a real song title.

    Cache-only, like `_channel_disagrees_with_attribution` — a live round trip
    on the write path would tax every search to catch a rare shape. Unknown
    returns False, which preserves today's behaviour exactly.
    """
```

### _worth_remembering

```
# (linha 2773)
    """Is this pick certain enough to freeze permanently and globally?

    Only a near-exact match qualifies. An open-ended seed never does — "best
    rock songs" has no single right answer, so pinning one track to it would
    be meaningless as well as wrong.

    Note this gate is live NOW, while the auto-play floor is still in shadow
    mode. That ordering is intentional: it costs nothing to be strict about
    what we write (a miss just means re-paying quota later, which is the
    behaviour that existed before the index), whereas being strict about what
    we play risks refusing correct answers. The irreversible side gets the
    conservative default first.
    """
```

```
# (linha 2788)
    # A query the CATALOG calls a station is a shelf, not a track. Freezing it
    # to one video is the opposite of what the user asked for — and measured on
    # the live index, "pop hits" and "rock classics" were each pinned to a
    # single video with zero alternatives.
    #
    # `looks_open_ended` misses these because it only recognises a BARE genre
    # ("jazz", "lofi"); "pop hits" is a genre plus a noun. Relevance cannot see
    # it either: "pop hits" and "bohemian rhapsody" BOTH score 1.00 exact
    # against their winner, so no threshold separates them. The catalog knows,
    # because someone declared it.
```

```
# (linha 2803)
    # Score the VERB-STRIPPED reading, not the raw utterance. A command verb is
    # noise to a title match — it can never appear in "AC/DC - Thunderstruck" —
    # so scoring the raw text silently taxed every spoken command:
    #
    #   'toca thunderstruck'        raw 0.50  stripped 1.00
    #   'coloca bohemian rhapsody'  raw 0.67  stripped 1.00
    #   'play hotel california'     raw 0.67  stripped 1.00
    #
    # All three fell under the 0.90 floor and were NEVER indexed, so a song
    # only ever asked for by voice re-paid 100 quota units on every single ask.
    #
    # This does not weaken the floor, which exists to stop a garbled query
    # being frozen: stripping removes a verb, never a song word, so a genuinely
    # wrong or garbled match scores exactly the same as before —
    # 'ac dc thunderstruck' -> "Превед AC/DC" stays 0.67 and stays refused, and
    # 'bili jin' stays 0.40. Verified against both.
```

### _menu_performers_only

```
# (linha 2826)
    """Drop menu rows whose channel does not actually perform the song.

    KARAOKE ONLY (`want_choices=True`). The music app shows one winner and no
    tail, so it has nothing to gain here and would only pay the latency.

    WHY RELEVANCE CANNOT DO THIS JOB
    ================================
    A menu's tail fills with reuploader channels that became their own song
    rows — `brunotraductor|radiohead creep sub espanol`,
    `the voice viral moments|two sisters sang creep`. Measured, EVERY one of
    them scores `relevance 1.00, title_covered 1.00`, because the query
    genuinely does appear in the title. No text signal separates them from the
    record; only attribution does.

    Reuses `_channel_actually_performs_it`, the gate already guarding the WRITE
    path — so the same question keeps one answer.

    WHAT IT KEEPS, deliberately: real COVERS. Measured on the live menu for
    "creep" and "bohemian rhapsody", it keeps Radiohead, Stone Temple Pilots,
    Kelly Clarkson, Postmodern Jukebox, Queen, The Muppets and Pentatonix, and
    drops BrunoTraductor, The Voice Viral Moments, Deadniell Music Group and
    Emilio Piano. A room may well want to sing the Pentatonix arrangement; it
    never wants a lyrics-overlay reupload.

    IT IS NOT A POPULARITY TEST. That distinction is the whole safety
    argument — a listener threshold is exactly what rejects non-Anglophone
    music. Verified across 10 countries and 4 writing systems before adopting
    it: **50/50 of artists' own top tracks kept, zero false rejects**, with
    accented names (Marília Mendonça, Cesária Évora) and non-Latin scripts
    (Tarkan `Şımarık`, YOASOBI) all passing. Pinned by
    `docs/decisoes-medidas.md` §7.

    NEVER EMPTIES. If the gate would drop everything, the menu is returned
    untouched — same prefer-don't-empty rule the rest of the search path uses.
    A thin answer beats none.

    Costs no YouTube quota: `performs_track` is a cached Last.fm read.
    """
```

```
# (linha 2867)
    # No `return_exceptions` and no try/except around the gather: the gate
    # already swallows its own failures and returns True, so a provider outage
    # arrives here as a KEEP rather than as an exception. Catching again would
    # be dead code that reads like a safety rail — and a rail nothing can trip
    # is worse than none, because it invites trusting a case never tested.
```

### _menu_asked_for_only

```
# (linha 2891)
    """Keep only rows that ARE the song asked for, deduped by recording.

    THE GATE THAT DID NOT EXIST. `_channel_actually_performs_it` asks *does
    this channel perform it*, which is a different question — and measured
    directly, it KEEPS every one of these for a "bohemian rhapsody" search:

        Queen | Bohemian Rhapsody      <- asked for
        Queen | Don't Stop Me Now      <- Queen genuinely performs it
        Queen | Fat Bottomed Girls     <- so does this

    So the most specific query a user can type ("queen bohemian rhapsody")
    returned TEN items, worse than the vaguer "creep" which returns three.

    `relevance_of` already answers this and is used by the music app's autoplay
    gate; it was simply never applied to the menu. Measured on 12 real cases it
    separates them 12/12: the padding scores 0.000-0.300 while Queen,
    Pentatonix and The Muppets' Bohemian Rhapsody all score 1.000.

    AN ARTIST-ONLY QUERY IS UNAFFECTED, which is why this is safe. "queen"
    scores 1.000 against every Queen song because the artist IS the ask — so
    the working artist search keeps working, and only song queries narrow.

    DEDUPES BY RECORDING. `identity.song_key` collapses uploads of one
    recording, but it was only ever applied WITHIN a song row — an alias points
    at several rows, so nothing deduped across them. Measured across the live
    index: 235 of 368 multi-song menus (63%) repeated a recording, e.g.
    `fifty fifty|cupid official` beside `fifty fifty|cupid visualizer` beside
    two fancams.

    NEVER EMPTIES, same rule as the gate above: if nothing clears the bar the
    menu is returned untouched. A thin answer beats none.
    """
```

### _first_performer_winner

```
# (linha 2960)
    """Swap in the best-ranked candidate that actually performs the song.

    `None` when nothing needs changing — the winner already passes, or no
    candidate does. Returning `None` rather than the original pair keeps the
    caller's "leave it alone" path obvious.

    Order is preserved: the promoted row moves to the front and everything else
    keeps the ranker's sequence, so a listener browsing versions loses nothing.
    """
```

### _channel_actually_performs_it

```
# (linha 2986)
    """Does the winning CHANNEL actually perform this song?

    The same gate that guards harvesting, applied to the path users actually
    travel. Until now it protected only `harvest_channel`, which has no
    callers — so every track reaching a user came in unchecked, and the live
    index proves it: measured 2026-08-02, `adele hello` and `shallow lady gaga`
    were both frozen to **BrunoTraductor Official**, a lyrics-overlay
    reuploader, and `toto africa` to a bar-band recording (0 listeners).

    Only fires when attribution is KNOWN. `canonical_artist` abstains on
    ambiguous or obscure titles, and an abstention must never block a write —
    that would refuse the long tail, which is the failure mode Stage 0 exists
    to prevent. Any error keeps today's behaviour for the same reason.

    WHAT THIS CATCHES, measured on the live index (2026-08-02): reuploaders
    with no scrobbles of their own — `adele hello` and `shallow lady gaga`
    frozen to **BrunoTraductor Official**, `toto africa` to a bar-band
    recording, `nirvana lithium` to a fan channel.

    WHAT IT DOES NOT, deliberately: a reuploader that HAS a real audience under
    its own name (`ai se eu te pego` → Jairos, 809 listeners). Separating those
    needs a ratio against the canonical performer, and the holdout says no
    usable one exists — impostors sit at ≤0.003 but **Post Malone/"Sunflower"
    sits at 0.0400 and YOASOBI/"Idol" at 0.0849**, both genuine. Any threshold
    that catches Jairos is one bad measurement away from refusing Post Malone,
    which is the same overfit that made the old 50k floor reject Brazil.
    Those rows are contained the same way soundalike bands are: the track index
    files them under their OWN artist, so they never answer for the real one.
    """
```

```
# (linha 3024)
        # Ask about the SONG, not the raw query. "cesaria evora sodade" is not
        # a track title — measured, `track.getInfo` returns 0 for it and 44,178
        # for "Sodade", so passing the query through would reject the real
        # artist. `_strip_artist` is the same helper the track index uses.
```

### _artists_match

```
# (linha 3041)
    """Identity, ignoring case, punctuation and ACCENTS.

    Accent-folding is not cosmetic here. Last.fm writes "Cesária Evora" while
    her own YouTube channel is "Cesaria Evora - Topic", so a comparison that
    keeps diacritics reads the artist's own channel as a stranger — and it
    fails precisely on the non-English catalogue this product exists to reach.
    Measured on the corpus: without folding, Cesária Évora was flagged as a
    channel/attribution mismatch on her own upload.

    `identity.normalise` already does exactly this folding, so it is
    reused rather than reimplemented — one definition of "same name".
    """
```


---

## `home/radio.py`

### (módulo)

```
# (linha 1)
"""Music radio — build a continuous, non-repeating station from a seed.

The frontend player already has a queue that auto-advances on track-end; Music
mode just keeps that queue fed. This module is the producer: given a seed
(artist / track / genre / "just music"), it returns a batch of fresh,
history-excluded music tracks the frontend enqueues. On low-watermark the
frontend asks again (passing what it already has as ``exclude``) and we serve the
next slice.

Quota is the only scarce resource (YouTube Data API search = ~100 units, 10k/day
SHARED across all users; embed playback is free/unlimited). Three things keep a
multi-hour station cheap:

  1. **Reuse ``find_all``** — it caches every (query, kind, country) search in
     DynamoDB (``HOME#SEARCH``, 1 h), runs the free providers (Jamendo / Internet
     Archive) and self-heals when the YouTube quota breaker trips, and filters
     dead/private/non-embeddable videos. We get all of that for free.
  2. **Deterministic seed expansion** — Last.fm ``similar_seeds`` is free, has no
     per-day cap, and is DDB-cached 7 days, so the seed SET is stable across
     refills → the per-seed ``find_all`` calls are cache HITS on every refill.
     A cold station start pays for at most ``_MAX_SEED_SET`` searches;
     every refill within the cache window is quota-free.
  3. **One search → up to 25 candidates** — so a single seed expansion yields a
     pool far larger than any one batch; refills serve un-played slices of that
     cached pool (free) and only reach for new searches when it's exhausted.

Never raises: any failure degrades to a smaller/empty batch, never a 500.
"""
```

```
# (linha 37)
# ⚠️ OS NOMES, NÃO O MÓDULO — `scripts/why_station.py` chama
# `radio._uma_vaga_por_musica(...)` e `radio._quem_toca_hoje(...)` como
# atributos deste módulo, e um script não roda na suíte: se o nome sumir
# daqui, quebra sem nada ficar vermelho.
```

```
# (linha 60)
# ⚠️ OS NOMES, NÃO O MÓDULO. `tests/home/test_o_parcial_sai_cedo.py` faz
# `patch.object(radio, "_com_as_famosas")` em 3 lugares, e isso só
# intercepta enquanto o nome viver no namespace DESTE módulo. Chamar
# `fila._com_as_famosas(...)` faria o patch parar de pegar EM SILÊNCIO —
# foi assim que 4 testes desta suíte foram parar na rede de verdade.
```

```
# (linha 79)
    # ⚠️ SÓ PARA O VERIFICADOR DE TIPOS. `Funil` era uma anotação PENDURADA:
    # o nome nunca foi importado aqui e nunca quebrou, porque
    # `from __future__ import annotations` deixa anotações como string e elas
    # não são avaliadas. Importar de verdade criaria import circular
    # (`discovery` é a camada de baixo); sob `TYPE_CHECKING` o custo em runtime
    # é zero e o leitor passa a saber de que tipo se fala.
```

```
# (linha 147)
# Cap the seeds searched per batch. Each seed = one find_all = one YouTube
# search.list (100 quota units) on a cache miss, and search is the app-wide
# bottleneck (~100/day on the free tier). 4 is plenty: each search returns 25
# candidates (≈100 per batch) — far more than a 15-track batch needs — and refills
# rotate variations + reuse the cache. Lowered from 8 (≈2× fewer cold searches per
# station; refills stay ~0 quota via the 1 h cache). Pairs with the per-seed
# videos.list enrichment (1 unit) which is negligible next to the 100-unit search.
```

```
# (linha 156)
#: Quantos intérpretes de uma cena consultar para achar as famosas guardadas.
#: `song_store.famosas_de` já tem seu próprio teto (40) e lê em paralelo; este
#: número só decide quantos nomes a cena oferece. Last.fm cacheado 7 dias,
#: zero cota do YouTube.
```

```
# (linha 165)
#: Quantas faixas uma cena VIZINHA precisa render para substituir o pedido.
#:
#: ⚠️ METADE DA FILA, e o número é sobre CREDIBILIDADE, não sobre estoque. Uma
#: substituição é uma promessa ao ouvinte ("não achei X, tocando Y"), e uma
#: fila de 1 faixa não sustenta essa promessa — MEDIDO, `joik` casava com
#: `indigenous music` por UMA faixa de reggae jamaicano.
#:
#: Abaixo disto o degrau prefere devolver vazio: a colheita já recebeu os
#: alvos certos e a próxima visita encontra estoque de verdade.
```

```
# (linha 184)
#: Em quantas páginas distintas os ouvintes se espalham ao COMEÇAR uma estação.
#:
#: VINTE E CINCO, E O NÚMERO É CONTADO, NÃO ESCOLHIDO. `_build_seed_set` avança
#: `stride = _GENRE_ARTIST_WINDOW` por página e faz o módulo sobre a lista de
#: artistas; com os 100 que `artists_for_genre` devolve e uma janela de 12, o
#: ciclo `(page * 12) % 100` produz 25 janelas distintas antes de repetir — não
#: 8, que seria 100÷12.
#:
#: O 8 anterior era essa divisão, e custava caro: os ouvintes se espalhavam em
#: 8 das 25 posições, e dois deles colidiam em 1 de cada 8 pares. Medido, com
#: `samba` caindo exatamente nesse caso: ana e bob receberam a MESMA janela e
#: 94% da fila em comum, enquanto `classic rock` — janelas diferentes — deu 0%.
#:
#: A distribuição do hash está correta (12,4% de colisão medida contra 12,5%
#: teórico para 8 janelas); o que estava errado era o número de baldes.
#:
#: NÃO É UM TETO DE PÁGINAS: os refis somam a partir daqui e passam livremente
#: de 25. Uma tag fina roda com o próprio tamanho, porque o módulo é sobre a
#: lista real e não sobre esta constante.
```

### _hoje

```
# (linha 208)
    """A data de hoje em UTC, `YYYY-MM-DD`.

    UM PARÂMETRO DA ROTAÇÃO, não um detalhe: é o que faz o MESMO ouvinte pegar
    outra janela amanhã. Fica aqui e não dentro de `rotation` para que aquele
    módulo continue puro — um módulo que lê o relógio não é testável sem
    congelar tempo global.
    """
```

### (módulo)

```
# (linha 217)
# AS PROPORÇÕES DA PLAYLIST VIVEM EM `discovery/policy.py`.
#
# Elas respondem "que playlist o ouvinte deveria receber?" — uma pergunta de
# PRODUTO — e estavam misturadas com as 3.788 linhas do motor que as aplica.
# Mudar a fatia do artista numa estação de artista, por exemplo, exigia achar
# a constante aqui e conferir seus quatro pontos de uso.
#
# Os apelidos abaixo existem para que os pontos de uso não mudem: o motor
# continua lendo o mesmo nome, e quem edita a política edita um arquivo que só
# tem política. A justificativa medida de cada número viajou junto para lá.
```

```
# (linha 229)
# Quantos vizinhos consultar ao preencher a reserva a partir do índice. Poucos
# de propósito: cada um custa uma leitura do DynamoDB, e o Last.fm devolve os
# mais próximos primeiro — para o Iron Maiden são dois, e um deles (Judas
# Priest) já tinha 41 linhas bancadas.
```

```
# (linha 235)
# Quanto tempo o preenchimento por vizinhos pode tomar, ao todo. Ele roda
# dentro do `/play`, que tem 2,5s para a fila INTEIRA, então este é o teto de
# um EXTRA: se estourar, o lote sai com o que o catálogo deu, em vez de o
# `wait_for` de fora jogar a fila inteira fora. Medido: sem este teto o
# `Raul Seixas` foi a 2,7s e devolveu ZERO faixas — com 14 já montadas.
```

```
# (linha 247)
#: Quanto tempo medir o gap pode tomar antes de a busca sair.
#:
#: MEDIDO local com o cache do Last.fm quente — que e o estado real deste
#: caminho, porque `_from_banked_names` acabou de ler as mesmas tabelas:
#:
#:     classic rock   targets 0,23s + coverage 0,26s = 0,49s
#:     forro          targets 0,23s + coverage 0,26s = 0,49s
#:     jazz           targets 0,26s + coverage 0,14s = 0,40s
#:
#: 0,8s e ~1,6x a pior medicao, a margem que a rede do Lambda ja provou
#: precisar: com `_GENRE_CATALOGUE_BUDGET_S` de 2,0s o mesmo laco rendia 14
#: faixas local e 3 no Lambda. E o estouro nao custa a estacao — devolve as
#: sementes originais, que e exatamente o comportamento de hoje.
```

```
# (linha 263)
# ⚠️ NÃO EXISTE UM PISO DE TAMANHO DE TAG, e a tentativa está registrada aqui
# porque a ideia é atraente e volta sozinha.
#
# `bollywood 90s` devolve UM artista e `musica sertaneja` quatro uploads
# caseiros, então "tag fina = não é uma cena, pergunte ao modelo" parece
# obviamente certo — e conserta esses dois. Mas medida a distribuição em 21
# cenas brasileiras de nicho, ela é CONTÍNUA e o corte pega os inocentes:
#
#     ciranda           n=20   Lia de Itamaracá   <- a ciranda em pessoa
#     sertanejo raiz    n=12   Tião Carreiro
#     samba de roda     n= 9   Douglas Germano
#     bumba meu boi     n= 6   Bumba-Meu-Boi De Axixá
#
# E o que o modelo responde nessas MESMAS tags é estável e errado — ele
# aproxima a cena pelo vizinho famoso:
#
#     ciranda        -> Alceu Valença      (a tag tinha Lia de Itamaracá)
#     bumba meu boi  -> Zé Ramalho
#     catira         -> Jorge & Mateus     (sertanejo comercial, não catira)
#     sertanejo raiz -> VAZIO 3 de 3       (ele se recusa, e faz bem)
#
# Ou seja: o corte trocaria acerto por alucinação em exatamente as cenas
# tradicionais que este app existe para alcançar. Uma tag que responde é a
# resposta, por menor que seja — o modelo entra quando NINGUÉM respondeu.
```

```
# (linha 288)
# How deep into the anchor artist's top tracks to read for the fame signal.
# Matches the karaoke side; `lastfm.py` records page 2 as where a ROOM stops
# The fewest tracks that still make a STATION rather than a loop. Only bounds
# the "pool holds everything this seed yields" escape below — a pool that can
# fill the requested batch always serves. Measured need: after the judge, two
# live pools sat at 1 usable track and were served as complete stations.
```

```
# (linha 296)
#: How many distinct artists get a fame table. DERIVADO DO POOL, nunca fixo.
#:
#: Era 12, e o comentario dizia a razao: "matches `_GENRE_ARTIST_WINDOW`: every
#: artist the batch can contain gets one". Isso era verdade, e deixou de ser
#: quando `_MAX_POOL` foi de 60 para 200 — a tabela e consultada contra o POOL,
#: nao contra o lote. Medido no pool vivo, com o teto ainda em 12:
#:
#:     classic rock   pool=119   artistas distintos= 52   tabelas=12
#:     samba          pool=147   artistas distintos=107   tabelas=12
#:
#: ⚠️ E O EFEITO ERA O OPOSTO DE UM CORTE. Um artista sem tabela pontua NEUTRO,
#: nunca zero — de proposito, para que a fama nao esvazie uma estacao que a
#: Last.fm nao conhece. Entao os 95 que o teto nao perguntou nao foram
#: rejeitados: entraram na fila SEM VERIFICACAO. O sintoma era "faixa nao
#: famosa"; a causa era uma pergunta que ninguem fez. Eric Clapton, Buffalo
#: Springfield, Cyro Monteiro e Paulinho Moska tem 200 hits cada e chegavam com
#: tabela vazia.
#:
#: Alargar e seguro porque `artist_top_tracks` e Last.fm cacheada 7 dias: ZERO
#: cota de YouTube, que e o unico recurso escasso do produto. O teto nunca
#: protegeu cota — no pior caso protegia latencia, e as chamadas sao paralelas.
#: Derivar do pool em vez de fixar impede a proxima defasagem silenciosa.
```

### Admissao

```
# (linha 334)
    """O veredito de `_Batch.admit`: entrou, e se não entrou, POR QUÊ.

    ⚠️ TRUTHY QUANDO ADMITE, para que `if b.admit(env):` continue significando
    a mesma coisa nos três pontos de uso. O motivo é informação NOVA sobre a
    mesma decisão, não uma decisão diferente — um passo de rastreabilidade que
    mudasse comportamento seria exatamente o instrumento que altera o que mede.
    """
```

### Livro

```
# (linha 351)
    """O livro-caixa do dedupe: o que este lote JÁ TEM.

    ⚠️ ISTO SAIU DE `_Batch` PORQUE TINHA DONO ÚNICO, e era a única parte do
    estado de trabalho de que isso se podia dizer. Medido: cinco sítios tocavam
    os três campos, e nenhum fora de `radio.py`.

        admit          -> `e_duplicata` MUTA `vistos` e `chaves`
        admit          -> credita `por_artista[key]`
        artista_cheio  -> le `por_artista` e o teto
        _from_fanout   -> le `vistos` (so leitura)
        construcao     -> semeia `vistos` com as exclusoes do ouvinte

    Dois mutadores, e os dois estão aqui: `exclui` (a semeadura) e `credita`
    (a reivindicação). Enquanto eram três campos soltos num objeto de 18, quem
    lia `admit` não tinha como saber que `self.seen` e `self.per_artist` eram a
    mesma contabilidade.

    ⚠️ `vistos` E `chaves` SÃO DIFERENTES, e a distinção é medida. `vistos` é
    por ID de vídeo; `chaves` é a MESMA MÚSICA sob ids diferentes — a estação
    lança várias sementes e a mesma faixa volta como VÍDEO oficial e como
    ÁUDIO "- Topic". Dedupe só por id deixava as duas entrarem, que é a queixa
    de "a mesma música duas vezes".
    """
```

### ja_tem

```
# (linha 389)
        """Esta faixa já está no lote — pelo id ou pela MÚSICA?

        ⚠️ MUTA: `dedupe.e_duplicata` reivindica a faixa nos dois conjuntos
        quando ela passa. É por isso que o nome pergunta e o efeito registra —
        e é a razão de o método viver aqui, e não em `identity`, que é de
        funções puras sobre strings.
        """
```

### artista_cheio

```
# (linha 399)
        """Se este artista já tem tudo a que tinha direito neste lote.

        UM LIMITE DE OFERTA, NÃO DE SELEÇÃO. O rodízio só espalha a variedade
        que o pool CONTÉM; isto é o que impede o pool de ser quatro artistas de
        profundidade. Medido: o índice tem 35 faixas de Michael Jackson e UMA
        de Duran Duran, Madonna e Bonnie Tyler.

        NÃO VALE PARA ESTAÇÃO ANCORADA: uma estação com nome de artista DEVE
        ser quase toda dele — `_ANCHOR_SHARE` governa lá, e capar a âncora
        responderia "toca Queen" com duas músicas do Queen.
        """
```

### Requisicao

```
# (linha 426)
    """O PEDIDO: o que o ouvinte pediu, fixo do começo ao fim do lote.

    ⚠️ ISTO EXISTE PORQUE `_Batch` MISTURAVA DUAS COISAS COM VIDAS DIFERENTES.
    Ele tinha 32 campos e era lido E MUTADO por 16 funções, então toda pergunta
    sobre comportamento virava *"quem escreveu nele antes desta linha?"* — que é
    a pergunta cara, a que obriga a ler o arquivo inteiro.

    MEDIDO antes de cortar: **13 campos nunca mudam depois de construídos** e 19
    mudam. Estes são os 13. Sendo `frozen`, o leitor sabe, sem procurar, que
    `limit` na linha 4.900 é o mesmo `limit` da linha 4.567 — e são 70 leituras
    de campos do pedido dentro de `radio.py`.

    ⚠️ E A MEDIÇÃO TEVE DE SER REFEITA: a primeira varredura disse "21
    imutáveis" porque só olhou funções de topo que recebem `b`. `admit` e
    `_recusa` mutam `pool`, `per_artist` e `recusas` via `self.`, e `seen`
    escapa para `dedupe.e_duplicata`, que MUTA os conjuntos que recebe.
    Congelar aquela lista teria quebrado o único `pool.append` do módulo.
    """
```

```
# (linha 458)
    #: `{consulta: (artista, título)}` para as sementes que o gap NOMEOU.
    #:
    #: ⚠️ O CONJUNTO ACIMA PERDE A ATRIBUIÇÃO, e ela é o que a escrita precisa.
    #: `alvos_nomeados` só responde "esta semente tem título esperado?"; a
    #: linha do índice precisa saber QUEM é o artista, senão `_dual_write_song`
    #: cai no nome do CANAL do YouTube e grava numa chave que o pedido nunca
    #: consulta. MEDIDO: 5 visitas de `musica romantica` gastaram 3 buscas,
    #: acertaram o vídeo e a cobertura do top 20 ficou em 1 e caiu para 0.
```

```
# (linha 467)
    #: Os ids que RESPONDEM o pedido — as músicas do top 200 desta busca que o
    #: banco tem tocáveis. Não é um rótulo de qualidade: é a resposta, e por
    #: isso o sorteio não pode diluí-la contra o resto do pool.
    #: O pedido COMO O USUÁRIO O FEZ, antes de `_localise_national` e
    #: `_canonizar`. As duas reescritas servem à BUSCA e podem destruir a
    #: frase: medido, "rock nacional dos anos 90" vira "rock dos anos 90
    #: brasileiro", que não é tag de nada e devolve ZERO — enquanto o pedido
    #: original devolve 6 tags e 45 músicas.
```

### _Batch

```
# (linha 484)
    """The state one batch accumulates, so a SOURCE can be a function.

    `build_radio_batch` was 455 lines around three closures that mutated twenty
    enclosing names in place. Nothing about a source could be read, tested or
    reordered on its own, which is why the catalogue path was bolted on with an
    `if not genre:` rather than composed — and why its tests once reached for
    `inspect.getsource`.

    Passing this one object instead of twenty parameters keeps the accumulation
    honest: a source appends to `pool` and claims ids in `seen`, exactly as the
    closures did, but it says so in its signature.

    WHY `seen` AND `shared_seen` ARE SEPARATE, and it is not redundancy. `seen`
    carries THIS user's exclusions (their queue, recents and play history);
    `shared_*` carries only what the fan-out found. The cross-user station pool
    is written from `shareable`, so folding the two would publish a pool with
    one listener's history already subtracted — and it would shrink on every
    refill until it starved.
    """
```

```
# (linha 507)
    #: ⚠️ OBRIGATORIO, SEM DEFAULT. Um `_Batch` sem pedido nao e um objeto
    #: com sentido: cairia em `seed=""`, `limit=0`, `anchor=""` em silencio —
    #: a familia de bug "default silencioso" que este repositorio ja pagou
    #: caro. Os dois sitios de construcao passam a `Requisicao` explicitamente.
```

```
# (linha 513)
    # This user's batch. `seen` starts from their exclusions (queue, recents,
    # server play history); `seen_song_keys` is the cross-seed SAME-SONG guard.
    #
    # A station fans out several seeds and the same track commonly returns
    # under different video ids across them (the official VIDEO from "Miles
    # Davis", the "- Topic" AUDIO from "best jazz songs"), so id-only dedup
    # lets both into the batch — the "same song twice" complaint at station
    # level. An earlier key claimed to solve it and solved it FOR ASCII ONLY:
    # it kept accents, so "Marília Mendonça - Infiel" and "Marilia Mendonca -
    # Infiel" were two songs and both played. `identity.song_key` folds them,
    # which is why `_dup_song` calls it.
```

```
# (linha 551)
    #: Ids que uma FONTE ARMAZENADA já entregou vetados. `song_store._playable`
    #: filtra os rejeitados antes de devolver a linha, então uma faixa que veio
    #: do índice já passou pelo juiz na ESCRITA — julgar de novo é pagar duas
    #: vezes pela mesma resposta.
    #:
    #: Medido, e foi o que quebrou a fila: `_ranked` levava 6,3s dos 2,5s de
    #: prazo do `/play`, então o `wait_for` jogava fora um lote INTEIRO já
    #: montado e devolvia uma fila vazia. O pool de estação já reusava seus
    #: veredictos (`prejudged`/`judged_ids` na linha do `save`); o catálogo e
    #: os vizinhos não reusavam nada.
```

```
# (linha 569)
    #: Quantas faixas cada regra de `admit` recusou. Agregado COMPLETO: é a
    #: contagem que responde "o cânone caiu por duplicata ou por teto de
    #: artista?", e as duas têm consertos OPOSTOS — uma pede desduplicar
    #: crédito, a outra pede mexer no teto. Sem isto, `--funil` vê o lote
    #: perder 38 faixas e não sabe dizer qual regra as levou.
```

```
# (linha 575)
    #: `{sk: veredito}` do banco de fama — a resposta por MÚSICA que o índice
    #: já guarda. Escrito no ramo QUENTE (`_do_pool_guardado`) e no FRIO
    #: (`_ordered`), lido pelas duas chamadas de `_banda_da_fama`, por
    #: `_so_as_famosas` e por `_quantas_famosas`.
    #:
    #: ⚠️ ERA CRAVADO DE FORA, e por isso era invisível para quem lia a classe:
    #: nove diagnósticos errados numa sessão só, procurando em `_Batch` um
    #: campo que só existia depois que alguém o atribuía. `{}` é o mesmo que a
    #: ausência para todos os leitores (`_so_as_famosas` abre com
    #: `if not vereditos`), então declarar não muda execução — muda quem
    #: consegue descobrir que o campo existe.
```

```
# (linha 590)
    # ⚠️ AS 13 LEITURAS DO PEDIDO CONTINUAM SENDO `b.limit`, `b.anchor`, ...
    # São 70 sítios dentro deste arquivo. Delegar por propriedade é o que torna
    # esta separação um corte de UMA classe em duas, e não uma reescrita de 70
    # chamadas — que é exatamente onde os erros cegos de texto acontecem.
```

### fame_tables

```
# (linha 664)
        """Each pool artist's own best-known songs, keyed by folded artist.

        WHY A GENRE STATION NEEDED THIS. `famous_titles` above only fires when
        there is an anchor, and its docstring says so plainly — "a genre station
        never pays for it at all". The consequence was that on an 80s station
        EVERY track scored neutral, so a deep cut ranked exactly level with
        Thriller. Measured live: the rail served Michael Jackson's "Earth Song"
        (1995), Bonnie Tyler's "Lost In France" (1976) and Duran Duran's "Come
        Undone" (1993) while Billie Jean, Total Eclipse of the Heart and Hungry
        Like the Wolf were all absent.

        UMA TABELA POR NOME, e ela serve só à IDENTIDADE — provar que dois
        nomes são a mesma pessoa pelo repertório. Quem decide a ordem é a
        AUDIÊNCIA DA MÚSICA (`_audiencia_do_banco`). `tables_for` procura em
        the table belonging to ITS OWN artist, so one artist's ranking can never
        be applied to another's songs — the cross-artist comparison the anchor
        path documents as unsafe is structurally impossible here rather than
        merely avoided.

        Free: Last.fm, cached 7 days, zero YouTube quota. Bounded to the
        artists actually in the pool, which the admission cap already limits.

        An artist Last.fm does not know contributes NO table, which scores
        neutral rather than zero — never a filter. That distinction is what
        keeps a non-Anglophone station from being emptied by a fame rule, and
        it is measured: samba, sertanejo, k-pop, enka, fado and forró all
        return a full table for 6 of 6 seed artists.
        """
```

```
# (linha 694)
        # UMA IMPLEMENTACAO, DUAS ENTRADAS. Este metodo e `_cached_fame_tables`
        # eram o MESMO algoritmo copiado — o docstring da funcao livre ja
        # admitia ("the same tables `_Batch.fame_tables` builds"). A unica
        # diferenca real e a memoizacao, que pertence ao lote e nao a tabela.
```

### admit

```
# (linha 703)
        """Claim a track for this user's batch, or reject it — WITH THE REASON.

        One place for the two rules every source shares — the structural gate
        and the same-song dedup. They used to be repeated per source, and the
        catalogue path simply omitted the first, so a banked livestream entered
        a station while the identical track from the fan-out was dropped.

        ⚠️ TRÊS PERGUNTAS DIFERENTES, E ELAS DEVOLVIAM O MESMO `bool`. Este é o
        ÚNICO `pool.append` do módulo — toda faixa de toda fonte passa aqui — e
        um lote real descarta ~38 faixas sem que nada registre por quê. Medido
        em `samba`, o `--funil` mostra `pool 8/12 -> fila 1/12` e não sabe
        dizer se o cânone caiu por duplicata, por teto de artista ou por
        qualidade estrutural: são consertos OPOSTOS.

        ⚠️ `Admissao` É TRUTHY QUANDO ADMITE, e isso não é conveniência: os três
        pontos de uso (`:2825`, `:3093`, `:3236`) testam o retorno como
        booleano, e um tipo novo que quebrasse isso transformaria um passo de
        RELATO num passo de comportamento. Ver `Admissao.__bool__`.
        """
```

### veio_de

```
# (linha 739)
        """Registra QUEM trouxe esta faixa. Só anota quando alguém está medindo.

        ⚠️ NO MESMO PONTO EM QUE A FAIXA É REGISTRADA, e não numa varredura
        depois: a fonte é uma informação que só existe DENTRO dela. Um `Yield`
        somado já não sabe, e é por isso que `Yield.merge` não funde `fonte`.
        """
```

### _catalogue_share

```
# (linha 758)
    """Which banked tracks an artist station should open with.

    Two things must both hold, and an earlier bound got them confused.

    FAMOUS FIRST. The index is SUPPLY-shaped — harvest accumulates whatever a
    channel published, not what anyone asked for — so reading it raw opens on
    deep cuts. Measured: only ~3 of Judas Priest's 11 banked titles are songs
    the band is known for, Elvis led with "A Big Hunk O' Love", Céline Dion
    with "Bonjour, Pardon, Merci". A station that opens on a deep cut reads as
    broken even when every track is genuinely by the right artist.

    THE CATALOGUE CANNOT FILL THE BATCH. It holds only the SEED artist, so an
    unbounded share is a one-artist discography, and `_spaced` cannot rescue
    that: round-robin spreads the variety a pool CONTAINS, and a one-artist
    pool has none. The fan-out is what supplies the similar artists.

    THE BOUND IS "HOW MANY ARE FAMOUS", NOT A FRACTION OF THE BATCH. It used
    to be `max(1, limit // 3)`, which conflated the two rules and threw away
    free, verified tracks. Measured on the live index: a station seeded "Queen"
    asking for 8 tracks got `keep = 2`, so of the EIGHT banked Queen songs that
    are also Last.fm top tracks — Bohemian Rhapsody, Don't Stop Me Now, We Will
    Rock You, Another One Bites the Dust — seven were discarded, and the
    fan-out filled those slots with "Freddie Mercury last video 1991" and
    "Roger Taylor Finally Reveals His True Feelings For…".

    A banked track the artist is KNOWN for has no better replacement at any
    price: it is already resolved, costs no quota, and is the song someone
    asking for that artist expects. So every one of them is kept, and the
    single-artist ceiling is enforced separately by `_CATALOGUE_MAX_SHARE`.

    An artist Last.fm does not know keeps the index's own order — that
    fallback is what keeps non-Anglophone artists playable, since Last.fm
    abstains hardest on exactly the catalogue this product exists to reach.
    """
```

```
# (linha 792)
    # BOTH SIDES FOLDED THE SAME WAY, with the artist removed. Last.fm returns
    # a bare song name ("Bohemian Rhapsody") while the index stores the upload
    # title ("Queen – Bohemian Rhapsody (Official Video Remastered)"), and
    # `normalise` keeps the prefix — so the two never matched. Measured live:
    # 2 of Queen's 14 banked tracks matched, and they were the two ODD ones
    # (a 2017 remaster, a 1986 festival recording) precisely because they had
    # no prefix. The ranking was actively preferring the obscure uploads, then
    # the fan-out backfilled with interviews and reuploads.
    #
    # `clean_title` is the fold that answers "which song is this", strips the
    # artist in any position, and is what `song_key` already uses.
```

### (módulo)

```
# (linha 825)
#: Quantos candidatos a mais `_spaced` ordena, para que o filtro seguinte tenha
#: de onde repor. DERIVADO da taxa de corte medida, não escolhido.
#:
#: `_drop_unheard` remove uma FRAÇÃO do lote, não um número fixo, então a folga
#: também tem de ser proporcional. Medido em `festa junina`, `samba` e `forro`:
#: o filtro leva de 0 a 5 faixas de um lote de 20 (25% no pior caso). Uma folga
#: de 100% cobre isso com margem e ainda cabe no orçamento.
```

### pode_gastar

```
# (linha 833)
    """Esta requisição pode gastar cota? UMA pergunta, UM dono.

    ⚠️ ELA ERA TRADUZIDA EM QUATRO VOCABULÁRIOS, e um leitor tinha de saber
    que os quatro eram a mesma coisa:

        pode_buscar_mais=not no_spend     (para `_ordered`)
        interactive=not no_spend          (para `plan_for`)
        spend = not no_spend              (local)
        quantos=0 if no_spend else ...    (para a colheita)

    Nomes diferentes para a mesma decisão é como duas metades divergem em
    silêncio — o mesmo defeito que `song_key` existe para impedir nas chaves e
    que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) cobrava no resto do módulo.

    ⚠️ O QUE `no_spend` SIGNIFICA: é o caminho da PRIMEIRA MÚSICA, com 2,5s
    para a fila inteira, e ele responde só do que já está guardado. Não é
    "modo econômico": é um contrato de latência.
    """
```

### (módulo)

```
# (linha 882)
#: Quantas faixas uma tabela precisa ter para IDENTIFICAR uma pessoa.
#:
#: Duas tabelas de uma musica so coincidem por acaso: Ivete Sangalo e Silvanno
#: Salles tem ambos "Quando a Chuva Passar", e funde-los apagaria uma gravacao
#: legitima — que e exatamente o repertorio que o produto quer servir.
#:
#: Medido nos pools reais, as 8 colisoes de repertorio que existem sao TODAS a
#: mesma pessoa, e todas com tabela grande:
#:
#:     calcinha preta / banda calcinha preta      171 faixas
#:     banda magnificos / magnificos              183
#:     fagner / raimundo fagner                   185
#:     elizete cardoso / elizeth cardoso          173
#:     jorge ben / jorge ben jor                  156
#:     carlinhos brown / carlinhos brow           175
#:
#: Vinte fica folgado abaixo do menor caso real (156) e muito acima do que uma
#: coincidencia alcanca.
```

### _embalagem_da_mesma

```
# (linha 908)
    """`titulo` é a MESMA música que `ja_visto`, numa embalagem diferente?

    O PROBLEMA, medido no pool de `classic rock` gravado em produção: cinco
    uploads de "Renegade" ocupando cinco das vinte vagas.

        renegade                    Renegade
        renegade the song           Styx - Renegade | The Song
        renegade letra en espanol   Styx - Renegade // Letra en español
        renegade music              Styx- Renegade Music Video
        renegade with onscreen      Styx - "Renegade" HQ/With Onscreen Lyrics

    Cinco chaves, uma gravação. E isto não é só repetição: é razão direta de a
    fila ter poucos artistas distintos, porque cada vaga que uma cópia ocupa é
    uma vaga que outro artista não recebe.

    ⚠️ NÃO É UMA LISTA DE PALAVRAS. Cobrir só estes cinco casos exigiria quatro
    entradas novas, e cada idioma traz as suas — `letra`, `testo`, `paroles`,
    `歌詞`, `가사`. `identity.py` registra que a versão anterior desta ideia
    "errou 217 lyric cards em coreano, russo e formas simples".

    ⚠️ NEM PREFIXO PURO. Testado: funde "Love" com "Love Me Do", "Time" com
    "Time After Time", "Yesterday" com "Yesterday Once More" — músicas
    genuinamente diferentes cujo título começa igual.

    O SINAL QUE SEPARA OS DOIS CASOS JÁ ESTÁ NA MÃO: a tabela do próprio
    artista diz o que é uma MÚSICA.

        The Beatles | Love               não está na tabela
        The Beatles | Love Me Do         É MÚSICA      -> são diferentes
        Styx        | Renegade           É MÚSICA
        Styx        | Renegade The Song  não está      -> é embalagem

    Se as duas formas são músicas conhecidas, são músicas diferentes. Se só a
    mais curta é, a mais longa é a mesma coisa embrulhada.

    ⚠️ ABSTENÇÃO É NÃO DOBRAR. Sem tabela — artista que o Last.fm não conhece,
    provedor fora — devolve `False` e as duas passam. É a mesma regra que
    protege forró, enka e fado em todo este módulo: sem informação, o
    comportamento de sempre.
    """
```

### _refresh_station_pool

```
# (linha 970)
    """Rebuild one station pool.

    Runs once the batch the user is about to receive has already been chosen,
    so a slow or quota-limited refresh never changes what they hear — but it is
    AWAITED (bounded by `_POOL_REFRESH_TIMEOUT_SECONDS`) rather than detached,
    because a task created just before the response returns is frozen by the
    Lambda Web Adapter and never runs. See the call site.

    Failure is silent by design: the existing pool keeps serving, which is the
    whole point of refreshing around the request rather than blocking on it.
    """
```

### _uma

```
# (linha 988)
                # ⚠️ A SEGUNDA PORTA, e ela escapava do filtro.
                #
                # Este refresh grava o pool PERMANENTE e cross-user, e chamava
                # a busca sem dizer que a semente era um alvo nomeado — então
                # gravava sem exigir relevância enquanto o caminho da
                # requisição já exigia. Medido: o pool voltou a encher de
                # `T.A.X.`, `Els Bourbon` e `Interstate Tax` depois de eu
                # limpá-lo, porque era ESTE caminho que os escrevia.
```

```
# (linha 1003)
            # Stays YouTube-ONLY on purpose, unlike the request path's
            # filter which relaxes when the quota is gone. This writes the
            # PERMANENT cross-user pool, so admitting a CC/archive track
            # here would freeze today's degradation into every future
            # listener's station long after the quota recovered.
```

### _refresh_station_pool

```
# (linha 1028)
        # ⚠️ SALVA CONFORME CHEGA, e não uma vez no fim.
        #
        # O DEFEITO, medido em produção em 7 dias: 50 `refresh_skipped` — TODOS
        # `TimeoutError` — contra 8 `refreshed`. 86% do trabalho descartado, e
        # `samba` e `forró` nunca conseguiram uma única vez. O pool de forró
        # ficou congelado com Trio Forrozão no topo e Dominguinhos e Falamansa
        # AUSENTES, apesar de serem #4 e #5 na tag com 6 e 100 faixas no índice.
        #
        # O prazo (`_POOL_REFRESH_TIMEOUT_SECONDS`) não é o culpado e subi-lo
        # não é a correção: o cliente abandona em 15s e o refil já gasta parte
        # disso. O culpado é a FORMA — um `gather` de todas as sementes e um
        # único `save` no fim significam que cancelar aos 5s joga fora até a
        # busca que terminou em 0,9s, com a cota do YouTube já paga. Medido:
        # timeout aos 5,0s, pool `antes=163 depois=163` — ganho ZERO.
        #
        # `save` faz UNIÃO com a linha guardada (ver o docstring dele), então
        # salvar parcial é aditivo, nunca destrutivo — e a guarda de variedade
        # não dispara, porque uma união só pode manter ou aumentar a contagem
        # de artistas (verificado: 89 artistas + 1 semente = 89).
```

```
# (linha 1055)
                # ⚠️ A ORDEM DA CENA, para a guarda de variedade poder aceitar
                # que o cânone APROFUNDE. Sem ela `save` cai na contagem de
                # artistas, que recusa toda escrita num pool cheio — medido:
                # 103 faixas de canônico buscadas, ZERO entraram.
```

### _canonizar

```
# (linha 1083)
    """O nome sob o qual o Last.fm indexa esta cena, ou o pedido intacto.

    ⚠️ NUNCA LEVANTA E NUNCA ALARGA. Uma falha do modelo devolve o pedido como
    veio — degradar para o comportamento de hoje é sempre melhor que trocar a
    estação de alguém por causa de uma chamada que não respondeu.

    ⚠️ E SÓ TROCA SE A TAG NOVA TIVER MAIS AUTORIDADE, o que é a mesma prova
    que `seeds._topo_melhora` já faz para escolher os artistas: sem ela a
    tradução é uma aposta, e medido nas 14 sementes do app duas MELHORAM e duas
    PIORAM (`rock argentino` -> Soda Stereo 239.628 vira La Beriso 16.611).

    Aqui a prova é mais barata que lá: comparar quantos artistas cada tag
    devolve não custa chamada nova, porque as duas leituras são cacheadas 7
    dias e o `_build_seed_set` desta mesma requisição já as fará.
    """
```

### (módulo)

```
# (linha 1139)
# How recent "discover" means, in days. Sent to YouTube as `publishedAfter` +
# `order=viewCount` — a PARAMETER on a search we already make, so it costs no
# extra quota (see `providers/youtube.search_youtube`).
#
# This replaced literal years in the query text ("{seed} 2024", "top songs
# 2023" — 8 of them). A year in a query string decays on a clock: correct in
# January, stale by December, wrong the next year, and it only works in
# languages that write years that way at all. It also silently worsened over
# time with nothing to signal it. A rolling window has none of those failure
# modes.
#
# 90 days is a quarter — long enough that a real release is still inside the
# window when a station asks, short enough that "new" means new. Verified live
# on the dev key: `sertanejo` + 90 days returned Gusttavo Lima, Ana Castela and
# Zé Neto e Cristiano, all genuinely current, all real artists.
```

```
# (linha 1156)
# Which discover queries get the recency window. The era queries deliberately
# do NOT: "2010s hits" means a decade, and filtering it to the last 90 days
# would return almost nothing — an empty rail rather than a retro one. Decade
# labels are stable era NAMES, not decaying constants, which is why they stayed
# when the specific years went.
```

### _recency_for

```
# (linha 1165)
    """Days-window for a seed query, or None for an unfiltered search.

    Only the queries that ASK for new music get it: the generic "new music" /
    "fresh finds" rails, and the per-seed "{artist} new" variation. Everything
    else — "{artist} greatest hits", "2010s hits", a bare artist name — must
    stay unfiltered, or a station would serve only what was uploaded this
    quarter and a decade rail would come back empty.

    Matching on the query text keeps the decision beside the ladders that build
    it, so adding a variation cannot silently miss the window.
    """
```

### _marca_alvos_do_conjunto

```
# (linha 1229)
    """Marca as sementes de um conjunto como alvos NOMEADOS.

    Um pedido de álbum ou trilha produz sementes com título ("Pink Floyd
    Money"), e só o alvo nomeado faz a busca exigir aquela musica — sem ele
    ela devolve qualquer coisa do artista, que para uma trilha e o arranjo de
    banda escolar e para um album e a carreira solo dos membros.

    ⚠️ AQUI E NAO EM `_build_seed_set`, que nao conhece o lote — a mesma razao
    pela qual a marcacao do gap mora no chamador.
    """
```

```
# (linha 1241)
    # ⚠️ PELA FORMA DA SEMENTE, e não por um sinalizador que atravessaria três
    # funções. Uma semente de conjunto é "artista + título" e por isso tem
    # espaço E não é um nome de artista conhecido; uma semente normal é o nome
    # puro ("Pink Floyd"). Só marca quando TODAS têm essa forma — uma mistura
    # significa que a origem não foi o conjunto.
```

### (módulo)

```
# (linha 1252)
# Channels harvested per batch. Each costs ~2 quota units (one uploads page +
# one enrich) against the 100 the search that surfaced it already spent, so a
# small number pays for itself immediately — but this is fire-and-forget work
# on someone else's request, so it stays tightly bounded.
#
# TETO, não alvo: `plan_for` decide quantos ESTA requisição quer, e este número
# só impede que o plano peça mais do que a rodada aguenta.
#
# UM, e o número vem do laço REAL do app. O cliente monta a fila em até seis
# rodadas de `/v1/home/radio`, cada uma com o teto de 15s do próprio cliente —
# e uma rodada que estoura é DESCARTADA INTEIRA (`catch` em `refillRadio`),
# não entregue mais tarde.
#
# Medido nesse laço, com dois canais por rodada: lotes perdidos por estouro, e
# o segundo ouvinte terminava com 6 e 0 faixas contra 26 e 19. As faixas
# colhidas nem ajudam a rodada que as pagou — elas entram no índice para a
# PRÓXIMA. Então colher demais aqui troca uma fila inteira por catálogo que
# chega tarde.
#
# ⚠️ DOIS, E O RELÓGIO É QUEM DIZ QUE CABEM — medido 2026-09-14.
#
# Era UM, e um era menos do que a rodada aguenta. O número que manda é o custo
# de colher um canal depois que o portão de atribuição passou a correr em
# paralelo (ver `_HARVEST_TRACKS_PER_CHANNEL`):
#
#     colher 1 canal (30 faixas)          9,0s
#     `_HARVEST_SEMAPHORE`                2 simultâneos
#     2 canais = UMA onda              ~ 9,0s   <- cabe nos 15s do cliente
#     4 canais = DUAS ondas            ~18,0s   <- estoura, e a rodada some
#
# O teto do cliente (`REQUEST_TIMEOUT_MS`, 15s) não corta pela metade: uma
# rodada que estoura é DESCARTADA INTEIRA (`catch` em `refillRadio`), então
# passar de uma onda troca a fila do ouvinte por catálogo que chega tarde — foi
# essa medição que fixou o número em 1, com dois canais custando 2×9s em série.
# Com o semáforo em 2 eles correm JUNTOS, e a segunda onda é que não cabe.
#
# ⚠️ E O PLANO PEDE MAIS QUE ISTO, de propósito. `plan.HARVEST_MAX = 4` é o
# pedido da REQUISIÇÃO, calculado a partir do gap; este número é a capacidade da
# RODADA. `_schedule_harvest` toma o menor dos dois. Subir este teto para 4 não
# torna a promessa verdadeira — torna a rodada descartada.
#
# Dois canais por rodada × seis rodadas por música são doze canais aprofundados
# por escuta, do balde de 10.000 unidades que a busca nunca toca.
```

```
# (linha 1297)
#: Quantas faixas colher por canal. O NÚMERO QUE DECIDE SE A COLHEITA TERMINA.
#:
#: O CUSTO É POR FAIXA, e isso é estrutural, não uma observação de latência:
#: `harvest.py` chama `performs_track` DENTRO do laço, uma vez por música. Logo
#: o tempo de uma colheita é proporcional a `max_tracks`, e este número é a
#: única alavanca que controla quanto trabalho a requisição assume.
#:
#: Era 50, e a requisição que a hospeda é o refil, cujo prazo é o timeout do
#: cliente (`REQUEST_TIMEOUT_MS`, 15s — o servidor não impõe nenhum). Cinquenta
#: chamadas de modelo em série não cabem nisso em ambiente nenhum; a colheita
#: era iniciada e abandonada, o que gasta cota e não escreve nada.
#:
#: ⚠️ ERA 5, E O GARGALO QUE O FORÇAVA FOI REMOVIDO. O portão de atribuição
#: rodava EM SÉRIE dentro do laço de enumeração — 87% do tempo da colheita,
#: 0,63s por faixa. Agora ele corre em paralelo (`harvest._julgadas`), e o
#: mesmo canal responde muito mais rápido:
#:
#:     faixas    antes    depois
#:         5     10,6s      2,9s
#:        15     26,6s      7,6s
#:        30     35,5s      9,0s     <- não cabia em 15s; agora cabe com folga
#:
#: ⚠️ E O EFEITO DE 5 ERA MUITO MAIOR QUE A PROFUNDIDADE DE UM CANAL, porque
#: `plan.TRACKS_PER_HARVEST` promete 40 e `plan_for` DIMENSIONA A BUSCA
#: subtraindo o que a colheita cobre. Medido:
#:
#:     o plano pedia    4 canais x 40 = 160 faixas
#:     o código dava    1 canal  x  5 =   5 faixas      <- 32x menos
#:
#: Então o plano concluía que 1 busca bastava para um gap de 150, e o pool de
#: `sertanejo` ficava em 64 faixas contra as 200 do alvo. O banco não crescia
#: por uma promessa que o executor não cumpria.
#:
#: ⚠️ E BAIXAR A PROMESSA PARA 5 SERIA O CONSERTO ERRADO, medido: o plano
#: passaria a pedir 4 buscas por rodada, 24 por escuta, e a cota de 100
#: chamadas/dia daria 4 ESCUTAS POR DIA no produto inteiro. A colheita tem de
#: ficar rápida, não a fórmula ficar pessimista.
#:
#: ⚠️ NÃO envolver a colheita em `wait_for` para "garantir" o prazo.
#: `harvest_and_bank` grava tudo NO FIM, então um timeout descarta o trabalho
#: inteiro — cota gasta, zero linhas. O controle tem de limitar o trabalho
#: ANTES de começar, e é isto que este número faz.
```

### _schedule_harvest

```
# (linha 1352)
    """Enumerate the channels this batch used, before the response returns.

    WHY HERE: a station refill fans out to `find_all` per seed — 100 quota
    units each, 4-8 seeds per refill — and that is the single largest consumer
    of a 10,000/day pool shared by every user. Enumerating the channels those
    searches surfaced costs **2 units for up to 50 verified tracks**. Measured
    end-to-end on a real BR station seed:

        search  'Marília Mendonça'  25 mixed results   100 u  = 4.00 u/track
        harvest her channel         14 verified tracks   2 u  = 0.14 u/track

    a 29x saving, and the harvested tracks are her own catalogue with correct
    attribution (the same `performs_track` gate the write path uses).

    AWAITED, not detached — and that is a deliberate reversal. The first
    version used `asyncio.create_task`, which is correct on a long-lived
    server and WRONG here: this service runs behind the AWS Lambda Web
    Adapter, so the execution environment is FROZEN the instant the HTTP
    response is returned. A detached task is suspended mid-flight and may
    never resume — it does not even get to log its own failure.

    Verified in production: a live station refill logged `radio_batch_built`
    and served its tracks, while `radio_harvest_ok` and `radio_harvest_failed`
    were both silent. Silence from a background task on Lambda is not evidence
    that it worked.

    The cost is bounded and small: `_HARVEST_PER_BATCH` (2) channels, each
    one `enrich_videos` + one `playlistItems` page + a batch write, run
    concurrently. `_harvest_one` swallows everything, so this can add latency
    but can never fail the batch.
    """
```

### _harvest_one

```
# (linha 1401)
    """Enumera um canal e grava o que passa nos portoes. Nunca levanta.

    ESTA FUNCAO ERA UMA COPIA OBSOLETA de `harvest.harvest_and_bank`, que foi
    EXTRAIDA dela — e a copia deixada para tras perdeu tres coisas, cada uma
    com consequencia medida:

      * `channelId` na linha gravada. `harvest_sweep.shallow_channels` so
        enxerga artistas cujos candidatos tem `channelId`, entao toda colheita
        feita pelo radio ficava INVISIVEL para a varredura horaria — o caminho
        de 0,04 unidades/faixa nao conseguia reencontrar os canais que o
        proprio radio tinha colhido.
      * o semaforo na escrita, que limita a rajada de upserts.
      * `release_harvest_claim` no `except`. O claim e escrito ANTES da colheita
        (para dois conteineres nao pagarem o mesmo canal), e a linha nao tem
        TTL: uma excecao no meio aposentava o canal PARA SEMPRE.

    O que fica aqui e a unica parte que nao estava duplicada: resolver o
    `channelId` a partir de um video que ja conhecemos. Uma envelope nao carrega
    o canal, e adivinhar um handle (`queenofficial`) nao resolve.
    """
```

### _from_catalogue

```
# (linha 1445)
    """Fill the pool from the index we already own. ZERO YouTube units.

    THE ARCHITECTURAL FIX. `radio.py` only ever WROTE to `HOME#RESOLVE`
    (via harvest and every resolved search) and never read it back, so an
    artist station spent **404 units** — four seed searches at 101 — to
    rebuild a pool for an artist whose tracks were already banked. At ~99
    uncached searches a day for the whole product, that capped cold artist
    stations at roughly 24 per day, product-wide.

    Measured on the live index: Elvis Presley 39 banked tracks, Backstreet
    Boys 42, Céline Dion 37, Judas Priest 40 — every one of them more than
    a 15-track batch needs, all readable in one DynamoDB query.

    ARTIST STATIONS ONLY. A genre seed ("sertanejo", "rock classics") is
    not an artist key, so this returns nothing for it and the fan-out runs
    exactly as before. Measured: 0 of the 35 curated station seeds are
    artist keys, so this path helps the stations a user STARTS FROM A SONG,
    which is the common case, and changes nothing for the curated rails.

    ORDERED BY FAME, not by what the index happens to hold. Reading the
    catalogue raw returns it alphabetically — Elvis led with "A Big Hunk O'
    Love" and Céline Dion with "Bonjour, Pardon, Merci". Last.fm's top
    tracks are already cached 7 days and cost nothing, so they order the
    catalogue: recognisable songs first, deep cuts behind them. A station
    that opens on a deep cut reads as broken even when every track is
    genuinely by the right artist.
    """
```

```
# (linha 1472)
    # `by_artist` returns one entry per SONG with its candidates. Radio
    # plays one version, so take each song's top candidate — the deeper
    # ones are search's rejected alternatives, and the A/B that established
    # that (`jukebox._banked`) applies here for the same reason.
```

```
# (linha 1491)
        # DELIBERATELY NOT ADDED TO `shareable`. That list becomes the
        # CROSS-USER station pool, and these rows come from an index that
        # already stores them permanently — re-caching them would be pure
        # duplication, and worse, it would write a SINGLE-ARTIST pool that
        # every later listener of this station reads instead of doing a
        # real fan-out.
        #
        # Not hypothetical: an earlier version of this function did exactly
        # that during testing and left `s1|elvis presley|us|` (39 tracks,
        # 1 artist), `s1|celine dion|us|` (37/1) and `s1|judas priest|us|`
        # (40/1) in the shared pool. A healthy pool looks like the ones
        # beside them — pagode 23 tracks/17 artists, sertanejo 21/13. The
        # bad rows were deleted; this comment is why they cannot come back.
        #
        # `seen` is seeded from `excluded` (queue + client recents +
        # server play history), so one check covers all of them.
        # THE SAME STRUCTURAL GATE THE FAN-OUT GETS, via the one shared
        # `admit`. The catalogue path used to skip it entirely, so a banked
        # livestream or an hours-long mix entered a station unchecked — the
        # index is SUPPLY-shaped and harvest accumulates whatever a channel
        # published, so it holds both. Karaoke applies `_unfit` to every
        # banked row for exactly this reason (`jukebox.py:170`).
```

```
# (linha 1520)
            # O CANAL VEM DA LINHA CRUA, nao da envelope.
            #
            # `envelope_from_stored_song` nao carrega `channelId` — a envelope
            # e o que o player precisa, e o canal nao e. Mas a LINHA tem: 73%
            # dos candidatos do indice guardam o canal (medido sobre Queen,
            # Beatles, Fleetwood Mac, Eagles e Pink Floyd), e ate agora todos
            # eram descartados a cada requisicao.
            #
            # ⚠️ CANAL SIM, `shareable` NAO — e a distincao e o motivo de os
            # dois serem campos separados no `Yield`. Colher sai do balde de
            # 10.000/dia, custa 2 unidades por ate 50 faixas, e so pode
            # melhorar o indice. Gravar no pool cross-user e outra coisa: o
            # indice so conhece o artista da semente, entao isso produziria a
            # discografia de um artista so que todo ouvinte seguinte leria.
```

```
# (linha 1538)
            # ⚠️ `y.shareable` FICA VAZIO, e o bloco de comentário acima diz
            # por quê com números: o índice só conhece o artista da semente,
            # então gravar isto no pool cross-user produz uma discografia de um
            # artista só que todo ouvinte seguinte lê em vez de buscar.
            #
            # É a distinção que o `Yield` torna verificável: a fonte declara o
            # que oferece, e "nada para o pool" passa a ser uma afirmação em
            # vez de uma omissão silenciosa.
```

### _neighbour_famous

```
# (linha 1555)
    """As mais conhecidas de um vizinho. Grátis (Last.fm, cache de 7 dias) e
    sem cota diária, então isto não é gasto — é o que impede a estação de
    servir os lados B do vizinho no lugar dos hits dele."""
```

### _cota_restante

```
# (linha 1565)
    """Quantas buscas ainda cabem hoje. Nunca levanta.

    UMA FALHA AQUI DEGRADA PARA "CHEIO", e a direção é deliberada: devolver 0
    faria o plano ler "cota esgotada" e desligar a descoberta por causa de uma
    leitura falha do DynamoDB. Gastar de mais é limitado pelo próprio
    `try_spend`, que é atômico e recusa quando o balde acaba de verdade; deixar
    de gastar não tem quem corrija.
    """
```

### _seeds_do_gap

```
# (linha 1588)
    """As sementes de busca dirigidas ao que o banco NÃO cobre, e QUANTO cobre.

    ⚠️ DEVOLVE OS DOIS PORQUE SÃO A MESMA MEDIÇÃO. `coverage.measure` responde
    "de quantos alvos deste pedido o banco dá conta"; as sementes saem do que
    falta e `plan_for` decide a partir do que tem. Calcular aqui e jogar fora
    obrigou o chamador a inventar um substituto — e o que ele inventou foi
    `len(fresh)`, o TAMANHO DO POOL, que é a pergunta errada: um pool de 39 não
    diz nada sobre o pedido, e comparar isso com um alvo de 200 faz o app tratar
    "pool pequeno" como "pedido mal coberto" para toda busca do mundo.

    `None` quando não deu para medir — o chamador não deve chutar zero, que
    leria como "o banco não tem nada" e mandaria descobrir tudo.

    Devolve `atuais` intacta quando não há gap medível — abstenção, nunca uma
    lista pior. É a mesma regra que protege artista sem tabela no Last.fm: sem
    informação, o caminho de sempre.

    NUNCA LEVANTA e NUNCA ATRASA a fila: um orçamento próprio, e estourá-lo
    devolve as sementes originais. O `/play` tem 2,5s para tudo, e uma estação
    servida um pouco pior é infinitamente melhor que uma que não chega.
    """
```

```
# (linha 1614)
        # ⚠️ DUAS FONTES DE ALVOS, E ELAS RESPONDEM PERGUNTAS DIFERENTES.
        #
        # `targets_for` parte dos ARTISTAS e pede as melhores de cada um — uma
        # medida sempre RELATIVA, em que o topo de um artista pequeno pontua
        # 100% de si mesmo. Foi assim que "Winter Wonderland" (Natal) e "Afro
        # Harping" (1.348 ouvintes) entraram numa fila de jazz.
        #
        # `targets_da_cena` pergunta o que a CENA reconhece, que é a pergunta
        # do produto. E ela é o que faltava para a colheita SABER O QUE
        # BUSCAR: medido, das 100 músicas canônicas o índice tinha 1 de enka,
        # 3 de qawwali, 1 de maracatu.
        #
        # ⚠️ SOMADAS, NUNCA SUBSTITUÍDAS. A cena reconhece 18 de 20 numa fila
        # de `new wave` e 1 de 20 em `qawwali`, e também não lista "Georgia on
        # My Mind" nem "Summertime" — usá-la sozinha trocaria um viés por
        # outro. `dedupe` resolve a sobreposição.
```

```
# (linha 1652)
    # O TETO É `_MAX_SEED_SET`, e a distinção custou um bug medido aqui.
    #
    # `len(atuais)` parecia o teto natural — "as vagas que já havia" — e na
    # rota de GÊNERO está errado: `b.seeds` carrega `_GENRE_ARTIST_WINDOW`
    # (12) nomes de artista, porque essa janela dimensiona a leitura do
    # ÍNDICE, que é grátis. As buscas PAGAS são limitadas por `_MAX_SEED_SET`
    # (4), outro número com outra razão. Usar o primeiro triplicava o gasto do
    # recurso escasso — 12 chamadas das 100 diárias por estação fria, medido.
```

```
# (linha 1662)
        # ⚠️ QUEM PEDE UM NOME QUER AQUELE NOME. Numa estação de nome as
        # sementes incluem vizinhos e projetos paralelos — para "queen" vêm
        # Freddie Mercury e Roger Taylor — e os alvos deles competem pelas
        # QUATRO buscas pagas do lote. MEDIDO, o gap comprava
        #
        #     "Roger Taylor Happiness", "Freddie Mercury Barcelona"
        #
        # enquanto 134 músicas do próprio Queen faltavam no banco.
        #
        # Os vizinhos continuam no LOTE, que é de onde vem a variedade da
        # fila; o que eles não fazem é gastar a cota que o pedido merece.
```

```
# (linha 1712)
        # ⚠️ SEM CENA É UM PEDIDO POR NOME, e aí o rodízio entre intérpretes
        # trabalha contra o pedido: quem pede "queen" quer Queen. MEDIDO, o
        # gap comprava "Roger Taylor Happiness" e "Freddie Mercury Barcelona"
        # com 134 músicas do próprio Queen faltando no banco.
```

### _from_banked_neighbours

```
# (linha 1737)
    """Preenche com VIZINHOS já bancados a parte do lote que o âncora não pode
    tomar. ZERO unidades do YouTube.

    O BURACO QUE ISTO FECHA, e ele só ficou visível depois de o catálogo estar
    fundo. `_CATALOGUE_MAX_SHARE` (0,4) e `_ANCHOR_SHARE` (0,5) reservam 50-60%
    do lote para os vizinhos que fazem de um lote uma ESTAÇÃO em vez de uma
    discografia — e a reserva está certa. Mas os vizinhos só chegavam pelo
    fan-out, que o caminho do `/play` não pode pagar. Resultado medido: a
    reserva simplesmente ficava VAZIA.

        Iron Maiden, 60 linhas no índice, 18 famosas disponíveis
            fila = 8   <- exatamente int(20 * 0.4), o teto do âncora

    Subir o teto seria a correção errada: devolveria 14 faixas de um artista
    só, que é a falha da discografia que o teto existe para impedir. A correção
    certa é ENCHER a reserva de onde já temos — o Last.fm diz quem é vizinho
    (grátis, sem cota diária) e o índice diz quem já está bancado. Medido para
    o Iron Maiden: `Judas Priest` com 41 linhas, custo zero.

    Só roda quando ainda falta lote, então uma estação que já se completou pelo
    pool ou pelo fan-out não paga nem a leitura.
    """
```

```
# (linha 1762)
        # ORÇAMENTO PRÓPRIO, e ele existe por causa de uma regressão real. Este
        # preenchimento roda dentro do `/play`, que tem um prazo de 2,5s para a
        # fila inteira — e a primeira versão, sem teto de tempo, empurrou o
        # `Raul Seixas` para 2,7s. O `asyncio.wait_for` de cima então JOGOU
        # FORA as 14 faixas já montadas e devolveu uma fila VAZIA, que é
        # exatamente o defeito que este trabalho existe para acabar.
        #
        # Um extra tem de caber no que sobra, nunca arriscar o principal: se os
        # vizinhos não chegarem a tempo, o lote sai com o que o catálogo deu.
```

```
# (linha 1778)
    # ⚠️ A FONTE VEM DAQUI, e não do corpo compartilhado: `_from_banked_names`
    # serve a dois sentidos — os VIZINHOS de um artista e os artistas da TAG de
    # um gênero. Reportar "indice" para os dois apagaria justamente a distinção
    # que o rastro existe para fazer.
```

### _from_banked_names

```
# (linha 1792)
    """Para cada NOME, leia o índice e ordene pelas mais famosas DAQUELE nome.

    Extraído de `_from_banked_neighbours` porque uma estação de GÊNERO precisa
    exatamente disto, mudando só de onde vêm os nomes: `similar_seeds` para um
    vizinho, os artistas da tag para um gênero. Duplicar o corpo seria a quinta
    cópia de um mecanismo neste módulo — e uma delas já foi escrita e revertida
    nesta sessão por isso mesmo.

    ⚠️ `_catalogue_share` VIRA UM NO-OP SE A LISTA DE FAMOSAS VIER VAZIA. Com
    `famous=[]` o `rank` fica `{}`, `sorted(key=lambda r: 0)` é estável e
    preserva a entrada, `known` fica vazio e ele devolve `ordered` — a ordem
    ALFABÉTICA crua do DynamoDB. Foi assim que os Eagles abriram com "Journey
    of the Sorcerer" (38.402 ouvintes) em vez de "Hotel California"
    (1.262.876), com as duas no índice. Por isso a tabela é buscada POR
    ARTISTA, nunca herdada do lote.

    ARTISTA QUE O LAST.FM NÃO CONHECE É SERVIDO, DEPOIS. Ele entra sem tabela e
    mantém a ordem do índice — a mesma abstenção que `_catalogue_share` já
    documenta, e o que protege forró, enka e fado. NUNCA um piso de ouvintes.
    """
```

```
# (linha 1812)
    # O IMPORT VEM COM O CORPO. Ele ficou na funcao de cima na primeira versao
    # desta extracao, e o resultado foi um `NameError` silencioso dentro do
    # `except` largo do laco — cada nome falhava, o lote saia vazio e nada
    # aparecia no log. Dois testes de vizinhos ficaram vermelhos e levei tres
    # bisseccoes para achar, porque a suspeita natural era a mudanca de logica.
```

```
# (linha 1821)
    # AS LEITURAS SÃO PARALELAS, a admissão continua em série.
    #
    # O laço era inteiramente sequencial, e MEDIDO cada artista custa 230-700ms
    # (índice + Last.fm). Com o orçamento de 2s cabiam TRÊS — e o pool `s8`
    # gravado em produção saiu exatamente assim: Beatles, Queen e George
    # Harrison, 6 faixas de cada, enquanto Pink Floyd, Stones e Fleetwood Mac
    # esperavam na fila do laço. O log dizia `added=2 neighbours=12`.
    #
    # As duas leituras de um artista não dependem de nenhum outro, então buscar
    # todas de uma vez transforma N rodadas de latência em UMA. A admissão fica
    # de fora do paralelo de propósito: `b.admit` decide teto por artista e
    # deduplicação, e essas dependem da ORDEM em que as faixas chegam.
    #
    # `return_exceptions=True` porque um artista que falha não pode derrubar os
    # outros — era o que os `try/except` por iteração já faziam.
```

```
# (linha 1887)
                # A FONTE RELATA O QUE PRODUZIU em vez de o chamador inferir.
                #
                # `b.admit` decide — precisa do estado COMPARTILHADO (quem ja
                # foi visto, quanto cada artista ja tem), e esse estado
                # atravessa as fontes. Mas o que ESTA fonte contribuiu so era
                # descobrivel medindo `len(b.pool)` antes e depois, que e
                # exatamente o que o log abaixo fazia.
                #
                # `prevetted` entra aqui porque uma linha do indice ja carrega
                # o veredicto do juiz: sem isso o lote pagaria uma chamada de
                # modelo por faixa que ja tinha sido examinada na escrita.
```

### _from_fanout

```
# (linha 1914)
    """Fan out the seed set (with this relevanceLanguage) and add the
    YouTube-music results to the shared pool, de-duped against ``seen``.

    A UNICA FONTE QUE CONTRIBUI OS TRES CAMPOS — e por muito tempo a unica que
    contribuia qualquer um. `shareable` alimenta o pool cross-user e `channels`
    alimenta a colheita; como so ela os preenchia, `no_spend=True` produzia um
    lote que respondia ao usuario e nao fazia o produto melhorar em nada.
    Medido: SHAREABLE 0, HARVEST 0.
    """
```

```
# (linha 1924)
    # ⚠️ QUANTAS SEMENTES VIRAM BUSCA — e `b.seeds` fica INTEIRO.
    #
    # Cada semente aqui é um `find_all`, que numa falha de cache é UMA chamada
    # de `search.list`: 100 por dia para o produto inteiro. `plan_for` calcula
    # quantas este pedido merece (`plano.searches`), e até agora esse número era
    # calculado e IGNORADO — quem decidia era `_MAX_SEED_SET = 4`, fixo, então
    # uma cena cujo banco já cobre o pedido pagava o mesmo que uma cena fria.
    #
    # A lista do lote não é fatiada porque ela é lida por mais gente:
    # `ordem_da_cena(b.seeds)` alimenta a guarda de variedade da escrita do pool.
    # Ver o chamador.
```

```
# (linha 1942)
                # AS SEMENTES SÃO ARTISTAS; a PALAVRA DO GÊNERO é acrescentada
                # à parte, no fim da lista, exatamente para os provedores
                # licenciados (ver `_build_seed_set`). Essa é a distinção que o
                # Jamendo precisa: ele não tem "Fleetwood Mac", e perguntar
                # devolve uma faixa amadora cujo título casa uma palavra.
```

```
# (linha 1955)
                # THE BIGGEST QUOTA CONSUMER IN THE PRODUCT, and it was
                # spending as INTERACTIVE — the default, because the parameter
                # was simply omitted.
                #
                # `INTERACTIVE_RESERVE` holds back the last 20 of the day's 100
                # searches for people who are WAITING: a guest typing a song
                # title at a party, somebody asking Adi by name. A station
                # refill fanning out 4-8 seeds could take all of them.
                #
                # `_refresh_station_pool` got this right and says why; this
                # path never did. Now the CALLER decides, because only the
                # caller knows: a refill someone is waiting on is interactive,
                # a warm-up script is not.
```

```
# (linha 1979)
        # NO PER-SEED CAP. There was one, and its comment claimed to stop
        # "one prolific artist filling the batch" — but it capped a SEED's
        # contribution, not an artist's, so an artist reached by several
        # seeds stacked anyway. Measured live: a "Metallica" station
        # returned 9 tracks of which 6 were Metallica.
        #
        # `_spaced` now orders the finished pool by rotating through
        # artists, which is what the cap was reaching for. Taking every
        # candidate here gives that rotation more to work with.
```

```
# (linha 1991)
            # POPULAR-ONLY: music stations play YouTube (mainstream/official)
            # only. find_all(hinted_kind="music") also returns public-domain /
            # CC items (Internet Archive 'direct', Jamendo) and the odd
            # audiobook — drop everything that isn't a YouTube music track.
            #
            # ...UNLESS YouTube is gone. This filter used to be
            # unconditional, and that made an exhausted quota return a
            # station with ZERO tracks — measured on every seed, including
            # the four default ones the home screen builds itself from. A
            # brand-new user saw an empty app. Song search never had this
            # problem because it keeps its other providers; radio threw
            # them away, so it had nothing left to degrade TO.
            #
            # A CC/public-domain track on a genre station is a worse
            # station. An empty station is not a station. Prefer the
            # former only while the preferred source is unavailable.
```

```
# (linha 2009)
            # ...OR the listener has asked for background-capable playback.
            #
            # The default stays YouTube-only: a CC/public-domain track is a
            # worse genre station, and that judgement is not being reversed
            # here. But this filter runs BEFORE the client sees anything, so a
            # user who turned on "Prefer background-capable" — whose help text
            # promises "lets music keep playing with the screen off" — had a
            # setting that could not affect a single track on a station,
            # because the only tracks that CAN keep that promise were already
            # gone. Letting them survive lets the client rank them; it does not
            # force them to win.
```

```
# (linha 2022)
            # A station plays individual SONGS — hard-drop compilation/megamix
            # VIDEOS (a 1-hour "Top 50 Rock Anthems" is not a track), reactions,
            # altered cuts, Shorts and multi-hour mixes. The ranker only SOFT-
            # demotes these and the pool is SHUFFLED below, so without this they
            # surface on a genre chip (the "rock chip plays a movie-soundtrack
            # mix" complaint). Duration comes from the find_all videos.list enrich.
```

```
# (linha 2030)
            # Collect for the SHARED station pool before applying this
            # user's exclusions. The pool is cross-user by design, so
            # baking one listener's play history into it would shrink the
            # station a little more on every refill until it starved.
            #
            # THIS RUNS BEFORE `admit`, and must: `admit` drops what THIS
            # listener has already heard, which is exactly the personal
            # state the shared pool must not inherit.
```

```
# (linha 2048)
            # Note the channel this track came from. After the batch is
            # served we enumerate those channels — 2 units for up to 50
            # verified tracks, against the 100 this search just cost — so
            # the NEXT refill of this station is answered from the index
            # instead of another paid fan-out. See `_schedule_harvest`.
```

### _completa_do_indice

```
# (linha 2073)
    """Completa uma fila curta com o que o ÍNDICE já tem. Nunca levanta.

    O CASO, medido em `jazz` com a cota do YouTube esgotada:

        pool s8|jazz|br|pt        8 faixas   <- o que o ouvinte recebia
        índice, mesmos artistas  62 faixas   <- inalcançável do caminho do pool

    O caminho do pool serve e retorna, então uma estação com pool pequeno
    entregava fila curta enquanto o catálogo esperava. `_completa_repetindo`
    não cobre isso: ele reordena o POOL, e com 8 faixas chegar a 20 exigiria
    repetir doze vezes.

    ⚠️ ZERO COTA DO YOUTUBE. `by_artist` é uma query do DynamoDB por prefixo, e
    `tag_top_artists` é Last.fm cacheado 7 dias. É a camada que o plano chama de
    "nos viramos com o banco" quando a busca acabou.

    ⚠️ E É A MESMA PEÇA DA ROTA FRIA, não uma quinta cópia: `_from_banked_names`
    já lê o índice por artista e ordena pelas mais famosas de cada um. O que
    muda é de onde vêm os nomes — a tag do gênero, ou o próprio artista da
    estação.

    ⚠️ NUNCA PIORA A FILA. Devolve o que recebeu se algo falhar, se o orçamento
    estourar ou se o índice não tiver nada: uma estação curta é ruim, uma
    estação quebrada é pior.
    """
```

```
# (linha 2110)
        # ⚠️ AS FAMOSAS QUE O BANCO JÁ CONHECE, PRIMEIRO. Era o material mais
        # óbvio do sistema e ninguém o pedia: a flag de fama só era consultada
        # POR CHAVE ("esta faixa é famosa?"), nunca "me dê as famosas".
        #
        # MEDIDO: uma fila de `forró` servia 20 faixas com 10 famosas enquanto
        # o banco tinha 75 famosas de forró prontas — 65 ignoradas. Ler custa
        # uma Query por intérprete (0,43s para uma cena inteira, em paralelo) e
        # ZERO de YouTube.
```

```
# (linha 2129)
    # AS MESMAS REGRAS DO CAMINHO NORMAL, e não só a dobra.
    #
    # ⚠️ O RODÍZIO POR ARTISTA JÁ RODOU quando esta função é chamada (`_spaced`,
    # ~60 linhas acima), então as faixas do índice entravam DEPOIS dele e não
    # eram balanceadas. Visto no app, `jazz` completado: 20 faixas mas só 7
    # artistas, com `Thundercat` levando 5 — o índice devolve a discografia de
    # cada nome em bloco, e sem rodízio a fila vira o catálogo do primeiro.
    #
    # Rodar de novo sobre o conjunto é barato (uma ordenação em memória) e é o
    # que mantém a promessa de que um lote é uma ESTAÇÃO.
```

### _publica_o_parcial_cedo

```
# (linha 2173)
    """Publica uma fila jogável ANTES de enriquecer, e devolve `fresh`.

    ⚠️ ISTO ERA UM `if` DE 205 LINHAS dentro de `_do_pool_guardado`, que tinha
    710 linhas em ONZE comandos de topo — dois deles ramos de 205 e 236 linhas.
    Não é um pipeline com etapas inline como `_ordered` era; são ramificações
    gigantes, e o leitor não enxerga forma nenhuma.

    ⚠️ RECORTE, NÃO REDESENHO, e foi MEDIDO antes de cortar: UMA entrada
    (`fresh`), UMA saída (`fresh`), ZERO `return` dentro, e os únicos nomes
    livres eram `b`, `anchor` e `limit` — os dois últimos campos do lote.

    ⚠️ O IRMÃO DE 236 LINHAS NÃO SAI ASSIM: ele lê QUINZE parâmetros e contém o
    `return` real da função. Arrancá-lo mudaria o monólito de lugar sem torná-lo
    legível; ele precisa ser dividido POR DENTRO, como `_ordered` foi.
    """
```

```
# (linha 2188)
    # ⚠️ ESPAÇADO ANTES DE PUBLICAR, e custa 0,00s — medido.
    #
    # Publicar o pool CRU trocava "nenhuma música" por "música certa, ordem
    # agrupada": a fila saiu com 3x Tom Petty, 4x Bowie, 3x Toto seguidos,
    # porque `_spaced` e `_uma_musica_por_artista` só rodam depois dos 8s de
    # enriquecimento que o prazo corta. O fundador tem regra explícita sobre
    # isso — *"uma playlist de uma banda só é ruim"*.
    #
    # SEM `score_of`, e é o ponto: pontuar exige os vereditos e a audiência,
    # que são justamente o que não deu tempo de ler. O espaçamento por
    # ARTISTA é puro e não depende de nada disso — é a metade grátis da
    # ordenação, e a única que cabe no orçamento.
    # ⚠️ COM RESERVA, e sem cortar aqui. `_spaced` corta para o que recebe,
    # e `queue_for` ainda filtra `exclude` DEPOIS — passar `limit` cru fazia
    # cada faixa excluída encurtar a fila entregue, que é o defeito medido
    # em `_com_reserva` ("35 candidatos viraram uma fila de 16"). O corte
    # mora no fim do `queue_for`, onde a filtragem termina.
    # ⚠️ E O CÂNONE DO ÍNDICE ENTRA ANTES DE PUBLICAR — senão o parcial é
    # uma fila de artistas certos com as músicas erradas.
    #
    # `_com_as_famosas` é quem põe na frente as músicas que respondem ESTE
    # pedido, lidas do índice; ela roda no fim de `_ordered`, que o prazo de
    # 2,5s corta. MEDIDO: sem ela o pool de `classic rock` serve
    # "Was I Right Or Wrong" (43.899 ouvintes) enquanto "Sweet Home
    # Alabama" (1.867.261) está no banco; com ela entram 83 faixas —
    # More Than a Feeling, Dream On, Piano Man, Sultans of Swing,
    # Wish You Were Here, Fortunate Son, Paint It Black.
    #
    # CABE NO ORÇAMENTO, medido no pool vivo: `load` 0,93s +
    # `_com_as_famosas` 1,03s = 1,95s dos 2,5s.
    #
    # ⚠️ ELA ACRESCENTA, NUNCA SUBSTITUI (ver o docstring dela), e devolve o
    # pool intacto em qualquer falha — então o pior caso é o comportamento
    # de antes, nunca uma fila pior. E a chamada tardia continua: quando o
    # prazo NÃO estoura, ela roda de novo e não acha nada para somar.
    # ⚠️ O CÂNONE ENTRA SÓ AQUI — no ramo do PARCIAL, nunca em toda
    # requisição.
    #
    # Pô-lo antes do ramo, para valer em qualquer leitura do pool, parecia
    # melhor e custou caro: MEDIDO em três execuções isoladas, 30,8s / 53,7s
    # / 31,5s contra 10,4s sem ele — porque `fresh` cresce de 20 para ~120 e
    # cada degrau seguinte (`_ordered`, `_drop_unheard`, `_audiencia_do_banco`)
    # paga por faixa. Não é soma, é multiplicação, e
    # `test_a_slow_refresh_cannot_delay_the_music` pegou.
    #
    # Aqui o custo é limitado e vale a pena: este ramo só roda quando o
    # prazo de 2,5s vai vencer, e sem o cânone o parcial servido é uma fila
    # de artistas certos com as músicas erradas — "Was I Right Or Wrong"
    # (43.899 ouvintes) no lugar de "Sweet Home Alabama" (1.867.261).
    #
    # `wait_for` com o mesmo teto de `_refresh_station_pool`, e qualquer
    # falha devolve o pool intacto: o cânone é um ganho, nunca um portão.
    # ⚠️ PUBLICAÇÃO DE SEGURANÇA, ANTES DO DEGRAU SEM TETO — E JÁ ORDENADA.
    #
    # `_com_as_famosas` chama `musicas_do_pedido.do_banco`, que roda um
    # agente de modelo (até 2 tentativas) e depois UMA chamada de provedor
    # por tag proposta, em série. O docstring dele promete "menos de um
    # segundo". MEDIDO em dez cenas, é o degrau que decide tudo:
    #
    #     fecha < 1,7s   8 cenas, todas servem 20 faixas
    #     fecha > 2,5s   rock clássico 2,63s, axé 2,50s -> ZERO faixas
    #
    # A causa é a frase: `tags_do_pedido("rock classico")` custa 4,41s e
    # depois ainda 3,48s, porque o modelo propõe três variantes quase
    # iguais (`rock classico`, `rock clássico`, `classic rock`) e cada uma
    # paga um `_tem_material` no provedor. `new wave` e `sertanejo` custam
    # 0,10s com uma tag só.
    #
    # Enquanto isso o pool já estava pronto em 0,43s com 40 faixas
    # utilizáveis e 25 famosas, e o ouvinte recebia SILÊNCIO.
    #
    # ⚠️ E TEM DE SAIR ORDENADA, senão o conserto vira uma regressão maior
    # que o defeito. MEDIDO publicando CEGO à fama: rock clássico 0 -> 13,
    # mas forró 20 -> 2, jazz -> 4, samba -> 9 — porque esta publicação é
    # a que o ouvinte recebe sempre que o prazo vence depois dela, que é
    # quase sempre. Os vereditos custam 0,14-0,37s e cabem.
    #
    # MEDIDO com ela ordenada, nove cenas pelo caminho real: rock clássico
    # 0 -> 20/20, forró 20/20, samba 20/20, cumbia 20/20, jazz 19/20,
    # bossa nova 19/20, new wave e sertanejo intactos. Nada regrediu.
    #
    # ⚠️ PUBLICAR DUAS VEZES É SEGURO: `queue_for` passa uma lista DELE e
    # lê `list(parcial)` no INSTANTE em que o prazo vence, não uma vez no
    # começo. A publicação final, abaixo, só melhora o que já está lá.
    #
    # ⚠️ NÃO RESOLVE POOL VAZIO, e não finge resolver: `axé` tem 0
    # utilizáveis e continua vazio. Isso é outro defeito — o cânone existe
    # (`do_banco` devolve 8) atrás de uma guarda que exige pool não-vazio.
```

```
# (linha 2286)
    # ⚠️ A FAMA ENTRA NO RODÍZIO, e não depois dele — este é o degrau que
    # decide QUAIS faixas sobrevivem ao corte, não só em que ordem saem.
    #
    # `_spaced` corta 184 candidatos para 40. Sem `score_of` ele escolhe
    # esses 40 CEGO à fama, então as famosas sobrevivem só na proporção em
    # que existem: MEDIDO no forró, 30 famosas em 184 (16%) viravam 6 em
    # 40 (15%). Ordenar depois só arruma a vitrine — `_so_as_famosas`
    # recebia 6 e punha 6 na frente.
    #
    # `round_robin_by_key` já resolve isto quando recebe `score_of`: ele
    # "agrupa por qualidade e embaralha DENTRO da banda" (é o que o
    # docstring dele promete), então a fama decide a banda e o acaso decide
    # dentro dela — sem capar artista nenhum.
    #
    # MEDIDO nos pools vivos, nas 20 primeiras vagas:
    #
    #     forró        6 -> 20 famosas   20 artistas   0 vizinhos iguais
    #     samba       20 -> 20           20            0
    #     bossa nova  15 -> 19           20            0
    #
    # ⚠️ A VARIEDADE DE ARTISTA NÃO PAGA — mesmos 20 artistas distintos,
    # mesmos zero vizinhos repetidos. Mas a VARIAÇÃO ENTRE DOIS CLIQUES
    # paga, e o número é este (medido, 6 pares por cena):
    #
    #     forró        83% -> 29%
    #     bossa nova   46% -> 25%
    #     samba        70% -> 68%
    #
    # É a troca que `station-quality-gate` documenta, e ela é REAL: quanto
    # menos famosas a cena tem, menor a banda do topo e mais as mesmas
    # faixas se repetem entre visitas. `round_robin_by_key` mantém o
    # acaso DENTRO da banda ("ties keep the shuffled order"), então samba,
    # com 77 famosas, quase não sente; forró, com 30, sente.
    #
    # Servir 20 famosas com 29% de variação é melhor que 6 com 83%: a
    # regra do fundador é "20 músicas famosas para QUALQUER pedido", e
    # uma fila que varia muito entre coisas que ninguém conhece não
    # cumpre pedido nenhum. Mas isto é uma ESCOLHA, não um almoço grátis.
    #
    # ⚠️ E A ALTERNATIVA INTUITIVA É A PIOR: ordenar por fama ANTES de
    # espaçar (`_spaced(_so_as_famosas(...))`) mede forró 1, samba 9,
    # bossa 10 — pior que hoje. Ordenar primeiro destrói a entrada do
    # rodízio, que precisa do pool inteiro para girar entre artistas.
    #
    # ⚠️ O COMENTÁRIO ACIMA DIZIA QUE ISTO NÃO CABIA NO PRAZO — "pontuar
    # exige os vereditos e a audiência, que são justamente o que não deu
    # tempo de ler". A premissa caiu: `_vereditos_do_banco` custa 0,29s
    # sobre 170 faixas (medido), e a AUDIÊNCIA continua fora — só o
    # veredito entra, que é a resposta por MÚSICA que o índice já guarda.
```

```
# (linha 2339)
        # ⚠️ CHAVE PRÓPRIA: `_publica_as_famosas` loga
        # `radio_vereditos_indisponiveis` com `motivo=`, e esta leitura é
        # OUTRA — a do rodízio, sobre o `fresh` já refeito por
        # `_com_as_famosas`. Duas leituras com a mesma chave de log
        # tornariam impossível saber qual falhou.
```

```
# (linha 2353)
    # ⚠️ E AS FAMOSAS NA FRENTE — o degrau que faltava neste ramo.
    #
    # `_com_as_famosas` acima TRAZ o cânone do índice; ela não o ORDENA.
    # Quem põe `famosa` na frente de `funda` é `_so_as_famosas`, e ela
    # vivia num lugar só: o fim de `_ordered`. Numa estação QUENTE —
    # o caso comum — este ramo publica `b.parcial` e `_ordered` nunca roda,
    # então a regra do produto ("20 músicas famosas para qualquer pedido")
    # não executava no caminho que serve a maioria dos pedidos.
    #
    # MEDIDO com rastro numa requisição real de `forro`: a cadeia é
    # `build_radio_batch -> _do_pool_guardado -> _com_as_famosas -> _spaced`
    # e para aí. O pool tinha 15 famosas com mais de 20 mil ouvintes —
    # Asa Branca, O Xote das Meninas, Eu Só Quero Um Xodó, Chiclete com
    # Banana, Severina Xique Xique, Anunciação — e a fila servida trazia
    # ZERO delas.
    #
    # É a TERCEIRA vez que este arquivo tem esta forma: `_uma_vaga_por_musica`
    # e `_drop_unheard` também moravam só no fim e o caminho do pool
    # retornava antes.
    #
    # MEDIDO depois, nas 20 primeiras: samba 11 -> 20 famosas, forró 5 -> 7
    # (o teto do forró é o pool ter 30 famosas em 170, não a ordenação).
    #
    # ⚠️ DEPOIS de `_spaced`, nunca antes: ele resolve variedade e rodízio
    # por artista, e `_so_as_famosas` preserva a ordem DENTRO de cada grupo.
    # Inverter desfaria o rodízio — o defeito que `_so_as_famosas` documenta.
    #
    # ⚠️ COM RESERVA, e é o que o ensaio pegou: passar `limit` cru corta
    # 40 candidatos para 20, e `queue_for` ainda filtra `exclude` DEPOIS —
    # cada faixa excluída encurtaria a fila entregue (`_com_reserva`
    # registra "35 candidatos viraram uma fila de 16").
    #
    # Custo medido no pool vivo: `_vereditos_do_banco` 0,29s sobre 170
    # faixas, dentro dos 2,5s (load 1,00s + vereditos 0,29s = 1,29s).
    # Abstenção NUNCA vira reprovação: sem veredito a faixa completa a
    # fila, atrás das famosas e na frente das fundas.
    # E a ordenação final entre os 40 sobreviventes, com os MESMOS
    # vereditos já lidos acima: `famosa` na frente, abstenção completando,
    # `funda` por último. Custo zero — nenhuma leitura nova.
```

### _do_pool_guardado

```
# (linha 2419)
    """A fila que o POOL GUARDADO consegue responder, ou `None` para seguir.

    ⚠️ EXTRAÍDA DE `build_radio_batch`, QUE TINHA 870 LINHAS, e a razão é
    diagnóstica, não estética: numa sessão de investigação eu li os COMENTÁRIOS
    em vez do código três vezes seguidas e conclui errado, porque a função não
    cabia na tela nem na cabeça. Este bloco era 369 dessas linhas — o maior
    pedaço — e já era uma decisão fechada: ou ele responde, ou cai fora.

    Devolve `(lote, guardadas)`. `lote` é `None` quando o pool não deu conta e
    a requisição segue para as fontes; `guardadas` é o que estava no pool, que
    o chamador registra no log mesmo quando não serviu.

    ⚠️ NADA AQUI MUDOU DE COMPORTAMENTO. É movimento puro: os mesmos filtros,
    na mesma ordem, com os mesmos limiares. O que muda é caber numa tela.
    """
```

```
# (linha 2435)
    # ⚠️ FILTRADO NA ORIGEM, e não em cada consumidor. Quem recebe isto é
    # `_completa_repetindo`, que percorre o universo guardado em ordem de
    # INSERÇÃO — sem `admit` e sem `is_low_quality_track`. O filtro existia
    # UMA linha abaixo (`guardadas=[... ]`, no ramo que devolve cedo) e o
    # ramo do pool magro entregava a lista crua.
    #
    # MEDIDO em `hits de 2010`: o pipeline montou 5 faixas
    # (`radio_batch_built returned=5`) e a fila saiu com 15 — as 10 da cauda
    # eram vídeos de compilação, com 2.584s, 979s e 806s de duração:
    #
    #     Top 100 Songs From 2010 To 2020          610s
    #     Try Not To Sing Along 2010s Edition!     806s
    #     2010s Summer Mix ~Nostalgia Playlist   2.084s
    #
    # É o mesmo defeito que o comentário do `guardadas=` já descrevia ("41
    # faixas de vallenato entraram na cauda de uma estação de rock 80"), num
    # SEGUNDO ponto de chamada. Corrigir na origem cobre os dois.
```

```
# (linha 2453)
    # Dedup against LOCAL sets, not the shared ones. Filtering here marks
    # every track as seen, so on the fall-through path below the live
    # fan-out would reject those same tracks as duplicates and return a
    # nearly-empty station — a cache that makes the result WORSE.
```

```
# (linha 2459)
    # ⚠️ PUBLICA ANTES DE ENRIQUECER. Este é o material dos 0,94s medidos — o
    # pool guardado, já sem duplicata e sem faixa ruim. Tudo o que vem depois
    # (`_com_as_famosas`, os vereditos, a audiência, o juiz de não-música)
    # MELHORA a ordem; nada disso é necessário para SERVIR. Sem esta linha o
    # prazo de 2,5s devolve zero enquanto 115 faixas boas esperavam prontas.
```

```
# (linha 2476)
    # Serve from the pool whenever it can fill the batch, OR whenever it
    # holds everything that seed will ever yield.
    #
    # The second condition is what makes this work in practice. A niche
    # seed may only ever produce 7 usable tracks; demanding `limit` before
    # trusting the cache would fall through and re-pay quota forever on
    # exactly the stations whose results never change. The pool is
    # authoritative for its seed — if a live fan-out would return the same
    # 7 tracks, spending 200 units to rediscover them is pure waste.
    # A POOL THAT CANNOT MAKE A STATION IS NOT A HIT.
    #
    # `len(fresh) >= len(stored)` means "this pool holds everything the
    # seed will ever yield", and it exists so a genuinely niche seed is not
    # re-searched forever. It was right before the judge existed. After it,
    # a `jazz|br` pool of 3 livestreams minus 2 rejections is ONE track —
    # and that one satisfied the check, so a one-track station was served
    # as complete and the pool could never grow. Measured live:
    # `stored: 1, usable: 1` for both jazz|br and rock|br.
    #
    # `_MIN_SERVEABLE` is a floor on that escape only. A pool that can fill
    # the batch outright still serves, however small the seed's universe —
    # the niche case the escape was written for is untouched, because a
    # niche seed that yields 7 tracks for a batch of 8 still passes here at
    # any limit a client actually asks for.
    # O PLANO DECIDE, e `enough` era metade dele.
    #
    # `enough` respondia "o pool enche o lote?" e, quando sim, ENCERRAVA a
    # requisição. Isso é o B2 do plano: um pool que enche o lote nunca
    # cresce e nunca colhe — a razão mecânica de a cobertura ficar travada.
    #
    # `plan_for` responde a mesma pergunta e mais uma: quanto de descoberta
    # esta requisição ainda deve fazer. Com `MIN_DISCOVERY=1` a resposta
    # nunca é zero enquanto houver cota, que é a regra do fundador tornada
    # literal — "o banco NUNCA é suficiente, a exceção é a cota esgotada".
    #
    # ⚠️ O PLANO NÃO É REMEDIDO AQUI, e apagar este recálculo é o conserto.
    #
    # Ele existia para "atualizar `hits` com o que o pool cobre" e passava
    # `len(fresh)` — o tamanho do pool. Essa não é a pergunta que
    # `plan_for` faz: ele quer a COBERTURA DO PEDIDO, medida em alvos
    # nomeados, e ela já foi calculada uma vez lá em cima. Um pool de 39
    # contra um alvo de 200 lê como "mal coberto" para toda busca do mundo,
    # e faz o app decidir por um número sem relação com o que o usuário
    # pediu.
    # O PLANO DECIDE SE O POOL BASTA, e a diferença é a variedade inteira.
    #
    # Esta linha era `len(fresh) >= limit` — vinte faixas bastam para uma
    # fila de vinte. Aritmeticamente verdade, e o motivo de dois ouvintes
    # receberem a mesma estação: `round_robin_by_key` pega uma faixa por
    # ARTISTA, então com 18 artistas no pool e 20 vagas quase todos entram,
    # para qualquer ouvinte e com qualquer semente. Medido: 80% em comum,
    # contra os 90% que a aritmética prevê nesse tamanho — o embaralhamento
    # já fazia tudo o que podia.
    #
    # O plano responde outra coisa: o alvo é `limit × OVERSHOOT`, porque uma
    # fila de 20 precisa de ~200 candidatos para sobreviver ao histórico, ao
    # juiz e à deduplicação E ainda variar. `plan_for` já devolve
    # `index_rich` exatamente aí; usar isso em vez de recriar o critério é o
    # passo 12 aplicado até o fim.
    #
    # ⚠️ A ESCAPATÓRIA `fresh >= stored` FOI REMOVIDA, e ela era o defeito.
    #
    # O comentário acima diz que ela significa "este pool contém tudo o que a
    # semente vai render". Não é o que ela mede: `fresh` é `stored` menos o
    # que o histórico excluiu, então sem histórico ela é SEMPRE verdadeira —
    # para toda semente, nichada ou não. Medido: com 39 faixas e alvo de 200,
    # `plan_for` dizia `topping_up` e o pool encerrava a requisição assim
    # mesmo, porque a escapatória disparava.
    #
    # E não há como saber aqui se a semente esgotou: o único sinal honesto é
    # a descoberta rodar e não trazer nada, o que só se sabe DEPOIS de rodar.
    # A proteção que ela pretendia dar — não re-buscar uma semente nichada
    # para sempre — continua existindo do jeito certo: `plan_for` corta a
    # busca quando a cota acaba, e o pool serve o que houver no fim da
    # função de qualquer forma. Um pedido que só rende 7 faixas no mundo
    # inteiro recebe 7, tendo rodado as fontes uma vez.
    # SEM COBERTURA MEDIDA, O PISO DECIDE — e é para isto que
    # `_MIN_SERVEABLE` sempre existiu.
    #
    # `cobertura is None` significa "não deu para perguntar ao banco": a
    # rota não é de gênero (não há alvos nomeados a medir), a cota acabou,
    # ou o provedor não respondeu. Servir o pool cegamente aí devolve a
    # ESTAÇÃO DE UMA FAIXA que um teste deste repositório proíbe — ela nunca
    # cresce, porque nada roda para fazê-la crescer.
    #
    # O piso é a mesma pergunta de sempre: isto dá uma estação, ou é um
    # loop? Abaixo dele o lote segue para as fontes; acima, o pool responde.
    # UM POOL QUE ENCHE O LOTE SERVE, SEMPRE — e esta primeira condição é o
    # conserto de um defeito crítico que a condição abaixo dela criou.
    #
    # `plan_for` responde sobre ESTOQUE, não sobre ESTA requisição: com
    # `OVERSHOOT=10`, um pedido de 20 quer 200 faixas no banco, então um
    # pool de 127 lê como "topping_up" — e com a cota esgotada lê como
    # `quota_exhausted`, que também não é `index_rich`. Medido, e o efeito
    # era total:
    #
    #     radio_station_pool_thin  needed=20 stored=127 usable=127
    #     volta 1: fila=12   volta 2: fila=5   volta 3: fila=3
    #
    # Cento e vinte e sete faixas utilizáveis para um pedido de 20, e o
    # pool era descartado em TODA requisição. O lote caía para as fontes,
    # que sem cota não trazem nada, e a fila encolhia até zero enquanto 150
    # faixas inéditas esperavam no banco.
    #
    # A pergunta certa é a que sempre foi: este pool consegue responder o
    # que o ouvinte pediu? Se sim, ele responde. `plan_for` continua
    # decidindo o que DESCOBRIR — colheita e busca rodam logo abaixo — mas
    # não decide mais se o ouvinte recebe fila.
    #
    # ⚠️ E ISTO NÃO REINTRODUZ O B2 (o pool que encerrava a requisição e
    # nunca crescia): a colheita roda nesta mesma rota, alimentada pelas
    # faixas que o pool acabou de servir, e é o que faz o banco melhorar
    # porque foi usado.
    # ⚠️ O PISO VALE SEMPRE, e não só quando a cobertura é `None`.
    #
    # Escrito como um `if/else`, medir a cobertura DESLIGAVA o piso: com
    # `cobertura = 0` a condição virava `reason == "index_rich"`, que é
    # falso por definição num índice vazio. O lote caía para as fontes — e
    # se elas não trouxerem nada, o ouvinte recebe ZERO com material na mão.
    #
    # Visto no app, estação `jazz` com a cota do YouTube esgotada:
    #
    #     radio_station_pool_thin  needed=20 stored=8 usable=8
    #     radio_batch_built        pool=0 returned=0
    #
    # Oito faixas guardadas, fila vazia, e o player seguiu tocando a música
    # da estação ANTERIOR — sem erro, sem aviso.
    #
    # As três condições são independentes e cada uma responde a sua
    # pergunta: o pool enche o lote? o índice já cobre o pedido? e — a que
    # faltava — sobrou material suficiente para uma estação, aconteça o que
    # acontecer com as fontes?
    # ⚠️ O POOL SÓ ENCERRA A REQUISIÇÃO QUANDO ENCHE O LOTE.
    #
    # A regra do fundador não admite exceção: "o banco NUNCA é suficiente
    # para uma busca... a exceção é quando a cota do YouTube acabou, aí nos
    # viramos com o banco". Servir 8 de 20 e retornar não é "nos virarmos
    # com o banco" — é desistir com cota na mão.
    #
    # ⚠️ E UM PISO AQUI FOI EXATAMENTE O ERRO. Uma versão anterior tinha
    # `len(fresh) >= _MIN_SERVEABLE` nesta condição, para consertar uma fila
    # VAZIA. Consertou a fila vazia e criou a fila curta permanente: um pool
    # de 8 passava a servir e encerrar, e `plano.searches` — que mandava
    # buscar 3 vezes — nunca era consumido. Medido em `jazz`:
    #
    #     plan_for(hits=50) -> searches=3 harvests=4 reason=topping_up
    #     o app servia 8 faixas e gastava ZERO buscas
    #
    # O piso continua existindo, mas no lugar certo: no FIM da função, onde
    # decide se o que sobrou dá uma estação. Aqui ele só impedia a busca.
```

```
# (linha 2630)
    # SÓ ENCERRA quando não há descoberta a fazer nesta requisição, e são
    # DOIS os motivos possíveis:
    #
    #   * `no_spend` — o caminho da PRIMEIRA MÚSICA. Ele não descobre por
    #     definição: tem 2,5s para a fila inteira e o refil vem logo atrás,
    #     enquanto a faixa toca. Aqui um pool que enche o lote é a resposta
    #     completa, e prosseguir só adicionaria latência à primeira faixa.
    #
    #   * a cota esgotada — a exceção que o plano prevê, e nesse caso
    #     `plan_for` já devolve `searches=0`.
    #
    # ⚠️ Sem a primeira condição, `MIN_DISCOVERY` faz o plano pedir sempre
    # algo e o pool NUNCA encerra — inclusive no `/play`, onde ele é tudo o
    # que existe. Medido: a fila do caminho barato voltou VAZIA.
    #
    # ⚠️ E SEM COBERTURA MEDIDA, O POOL SERVE. `cobertura is None` significa
    # "não deu para perguntar ao banco" — provedor fora, orçamento estourado
    # — e tratar isso como "cobertura zero" faz o plano concluir que o banco
    # não tem nada e mandar gastar busca, com um pool quente na mão. Quatro
    # testes existem exatamente para impedir isso, e é a mesma distinção que
    # `recording_judge` documenta: falhar aberto não é um veredito.
    #
    # ⚠️ E UM POOL QUE SERVE ENCERRA, com a descoberta indo pelo caminho
    # barato. A tensão aqui é real e foi resolvida a favor da cota.
    #
    # `plan_for` responde sobre ESTOQUE: com `OVERSHOOT=10`, um pedido de 10
    # quer 100 faixas no banco, então um pool de 20 "falta 80" e ele pede
    # busca. Correto para o banco, errado para ESTA requisição — o pool já
    # tem o que ela precisa, e continuar significa correr o fan-out, que
    # gasta o balde de 100 chamadas/dia do produto inteiro para redescobrir
    # o que está gravado. Quatro testes existem exatamente para impedir
    # isso, e estão certos.
    #
    # O estoque cresce mesmo assim, pelo balde de 10.000: `_schedule_harvest`
    # roda logo abaixo, com `plano.harvests`. É "colher primeiro, buscar o
    # resto" — aqui o resto é zero.
```

```
# (linha 2667)
        # RANK THE CACHED POOL TOO. This called `_spaced` with no
        # `score_of`, and that argument's contract is explicit — omitting
        # it "keeps the original behaviour: a random track per group". So
        # every warm station picked an artist's track AT RANDOM, and the
        # fame ranking added for genre stations never applied to the path
        # that serves almost every real request.
        #
        # That is why "Earth Song" survived on the 80s rail while Beat It,
        # Billie Jean, Thriller and Smooth Criminal were all sitting in the
        # same pool: scored, they differ 0.29 vs 0.68 and land in different
        # bands, but the cached path never scored them.
        # ⚠️ NÃO REATRIBUA `fame` AQUI. Esta linha era
        # `fame = await fame.cached_fame_tables(fresh)`, e o `=` fazia de
        # `fame` uma variável LOCAL da função inteira — então as leituras do
        # MÓDULO mais abaixo (`fame.sinais_da_fama`, `fame.fame_score_of`,
        # `fame.ordem_da_cena`, linhas ~2793-2853) levantavam
        # `UnboundLocalError: cannot access local variable 'fame'` ANTES
        # mesmo de chegar nesta linha, porque o nome passa a ser local em todo
        # o corpo.
        #
        # A tabela devolvida nunca era lida: o valor existe pelo EFEITO
        # (popular o cache de fama), então a chamada fica e o nome sai.
```

```
# (linha 2690)
        # UMA MÚSICA, UMA VAGA — e esta chamada faltava aqui.
        #
        # `_uma_vaga_por_musica` existe exatamente para isto e era chamada
        # num lugar só: `_ordered`, o caminho das FONTES. O caminho do pool
        # quente responde quase toda requisição e passava direto.
        #
        # Visto no app em produção, estação `forro`, fila de 16 faixas:
        #
        #     "Quando a Chuva Passar"   3x
        #     "Confidências"            6x
        #
        # E os 3.114 testes estavam verdes, porque eles medem `song_key`
        # (`artista|título`) e `Confidências / Falamansa` é legitimamente
        # outra chave que `Confidências / Petrúcio`. O ouvinte não ouve
        # chaves — ouve a mesma música seis vezes.
        #
        # A dobra funciona: medida direto, 7 uploads de `Thiago Freitas /
        # Quando a Chuva Passar` entram e 1 sai. Ela nunca era chamada.
        #
        # ⚠️ TERCEIRA VEZ desta armadilha neste arquivo — `_drop_unheard` já
        # a documenta ("a primeira versão vivia só no fim de
        # `build_radio_batch`, e o caminho do pool retorna ~250 linhas
        # antes"). Toda regra que decide o CONTEÚDO da fila precisa correr
        # nos dois retornos.
        #
        # Custa nada: a tabela de fama acabou de ser construída acima.
        # ⚠️ A ORDENAÇÃO É COMPARTILHADA — ver `_ordered`.
        #
        # As cinco regras (`_uma_vaga_por_musica`, `_quem_toca_hoje`,
        # `_spaced`, `_drop_unheard`, `_completa_repetindo`) viviam AQUI
        # em cópia, e o próprio arquivo registra QUATRO bugs por causa
        # disso — cada um uma regra corrigida num retorno e esquecida no
        # outro. A quinta recorrência não vai acontecer porque não há mais
        # onde esquecer: existe uma sequência, e os dois caminhos a usam.
        # ⚠️ O TETO POR ARTISTA, NOS DOIS RETORNOS — a QUARTA ocorrência da
        # armadilha que o comentário acima declara resolvida.
        #
        # A declaração de que "existe uma sequência e os dois caminhos a usam"
        # é FALSA, e foi medida: `ordena_a_fila` roda em `_completa_do_indice`
        # e em `_completa_a_fila`, e ESTA função retorna antes de alcançar
        # qualquer uma das duas. Por AST, ela não chamava nenhuma das sete
        # guardas de variedade.
        #
        # MEDIDO em `samba`, com o pool SAUDÁVEL (15 artistas em 29 faixas):
        #
        #     fila servida   20 faixas / 7-10 artistas
        #     maior artista  9x, 9x, 6x em três corridas    (o teto é 4)
        #
        # ⚠️ NENHUMA CONSTANTE NOVA. `b.per_artist_cap` já é `ceil(limit/6)`,
        # calculado em `build_radio_batch` e congelado no pedido — só `admit` o
        # lia, e `admit` não roda aqui. E NÃO é um piso de variedade: piso
        # corta a CAUDA, onde os outros artistas estão (`decisoes-medidas.md`
        # §5.13 mediu um piso levando sertanejo a 5 de 8 Luan Santana). Teto
        # corta o TOPO do dominante e deixa a cauda intacta.
        # ⚠️ NUNCA NUMA ESTAÇÃO ANCORADA, e `Livro.artista_cheio` já dizia o
        # porquê — eu o reproduzi sem a guarda e criei o defeito que ele
        # descreve: *"uma estação com nome de artista DEVE ser quase toda dele
        # — capar a âncora responderia 'toca Queen' com duas músicas do
        # Queen"*. `_ANCHOR_SHARE` governa esse caso.
        #
        # MEDIDO na forma de cena "pedido por um nome": 20 faixas do artista
        # pedido caíam para 4 com o teto aplicado sem esta condição.
```

```
# (linha 2764)
            # AWAITED, not detached. The original comment here was right
            # about the symptom and wrong about the cause: it worried about
            # garbage collection, but the real problem is that this runs
            # behind the AWS Lambda Web Adapter, which FREEZES the
            # execution environment the instant the response is returned —
            # and this task is created immediately before `return`.
            #
            # Proven directly: the refresh had not completed at the point
            # the caller returned. So the pool never actually refilled,
            # which — exactly as that comment predicted — "looks exactly
            # like a pool that simply never goes stale". This is the sixth
            # instance of this defect found today; see
            # `tests/shared/test_deferred_work.py` for the rule.
            #
            # Bounded, because awaiting puts it in the response path: a
            # listener waiting on their next batch must not also wait on a
            # multi-seed refresh fan-out. On timeout the user still gets
            # the pool they were about to be served — only the refresh is
            # abandoned, which is the pre-existing behaviour anyway.
            # NOT ON THE PLAY PATH. This is awaited (deliberately — see the
            # comment above), so it would put a multi-seed fan-out in front
            # of the listener's first track. The pool stays stale for this
            # request and the next `/v1/home/radio` refill refreshes it.
```

```
# (linha 2801)
        # O POOL SERVE **E** O PRODUTO MELHORA. As duas coisas.
        #
        # Este `return` é o B2 do plano: ele encerrava a requisição, então
        # um pool quente — o caso normal — respondia rápido e não fazia o
        # banco crescer NUNCA. A colheita no fim da função é inalcançável
        # daqui.
        #
        # Colher é a descoberta que cabe aqui: sai do balde de 10.000
        # unidades que a busca nunca toca, e os canais já vieram de graça
        # nas linhas que o pool serviu. O que este caminho não pode fazer é
        # gastar BUSCA — e não gasta, porque só chegamos aqui com
        # `plano.searches == 0`.
        #
        # OS CANAIS SAEM DAS FAIXAS QUE O POOL ACABOU DE SERVIR.
        #
        # Nenhuma fonte roda nesta rota — é justamente isso que a torna
        # rápida — então `b.harvest_channels` estava VAZIO aqui e a
        # colheita nunca disparava. O dado necessário já está na mão: o
        # envelope carrega o artista (`subtitle`) e um vídeo dele (`src`),
        # que é exatamente o par que `_from_fanout` usa para alimentar a
        # colheita, e `harvest_and_bank` resolve o `channelId` a partir do
        # vídeo.
        #
        # Custa nada: um laço sobre faixas já em memória.
        #
        # ⚠️ E O LAÇO CORRE MESMO NO `/play`, de propósito: coletar é grátis
        # e é o que o passo 8 exige. O que o `/play` não faz é COLHER.
```

```
# (linha 2832)
        # NUNCA NO `/play`, e a guarda fica ANTES da chamada.
        #
        # Passá-la como `quantos=0` parecia mais limpo e estava errado: a
        # função ainda seria chamada, e um teste que proíbe qualquer
        # trabalho de colheita nesta rota pegou isso. Numa requisição com
        # 2,5s para a fila inteira, o custo de chamar já é custo.
        # ⚠️ `not no_spend` FICA, E O NÚMERO É A RAZÃO — medido 2026-09-14.
        #
        # O plano de concordância mandava soltar esta guarda: colheita sai do
        # balde de 10.000 (`playlistItems`), não das 100 buscas, e
        # `youtube_budget.py` diz que racionar enriquecimento para proteger a
        # busca é racionar o balde errado. O argumento de COTA está certo — e
        # não é o que decide aqui.
        #
        # Quem decide é o RELÓGIO, e ele não cabe:
        #
        #     `_HARVEST_TRACKS_PER_CHANNEL` = 30 faixas  ->  9,0s medidos
        #     `QUEUE_DEADLINE_S` do `/play`              ->  2,5s TOTAL
        #
        # Um canal — o MÍNIMO que uma colheita pode custar — custa 3,6× o
        # orçamento da fila INTEIRA. Não há recorte que caiba.
        #
        # Fica escrito aqui em vez de ser redescoberto: quem quiser soltar esta
        # guarda tem de baixar o CUSTO da colheita primeiro, não a permissão.
```

```
# (linha 2860)
        # A ORDENAÇÃO, COMPARTILHADA COM O CAMINHO DE DESCOBERTA.
        #
        # ⚠️ `pontuacao` em vez de `_ranked`: uma linha do pool já passou
        # pelo juiz na ESCRITA, e sua fama é síncrona. Re-julgar pagaria
        # uma rodada de modelo por uma resposta que já existe — dentro dos
        # 2,5s do `/play`.
        #
        # ⚠️ E `guardadas=stored` FILTRADO: `_completa_repetindo` percorre
        # o universo em ordem de INSERÇÃO, sem `admit` e sem
        # `is_low_quality_track`. Foi assim que 41 faixas de vallenato
        # entraram na cauda de uma estação de rock 80.
        # ⚠️ UMA LEITURA POR SINAL, e a trinca tem nome. Ver `_sinais_da_fama`:
        # os três saem de duas fontes (`fatos_de` e `vereditos_de`), nenhuma
        # com cache, e espalhá-los em três `await` dentro da mesma expressão
        # escondia que são a MESMA pergunta sobre a MESMA lista.
```

```
# (linha 2896)
        # ⚠️ DEPOIS DE `_ordered`, E A ORDEM É O CONSERTO INTEIRO.
        #
        # Este bloco morava ANTES da chamada acima e gravava uma lista VAZIA:
        # `b.shareable` tem três escritores, e no caminho quente só
        # `_com_as_famosas` roda — de dentro de `_ordered`. MEDIDO em 7 dias,
        # `radio_pool_com_as_do_pedido` 51 contra `radio_pool_recebeu_o_canone`
        # ZERO, sem uma única exceção: não falhava, rodava cedo demais.
        #
        # O efeito no app: `new wave` sem The Cure e Tears for Fears,
        # `sertanejo` sem Evidências e Luan Santana — com 22, 10, 54 e 35
        # faixas desses artistas no índice o tempo todo.
        # ⚠️ E O QUE O ÍNDICE OFERECEU FICA GUARDADO, não só servido hoje.
        #
        # `build_radio_batch` tem um bloco de contribuição (`if b.shareable …`), mas
        # ele mora DEPOIS do `return lote` do caminho do pool — então numa estação
        # cacheada, que é o caso comum, ele nunca roda. MEDIDO instrumentando uma
        # requisição real: `save` chamado 0x, pool parado em 119 faixas.
        #
        # MEDIDO também o que falta por causa disso: alimentando o `save` real com
        # as 176 famosas ausentes do pool de `classic rock`, ZERO são rejeitadas
        # pelo portão estrutural e 111 sobreviveriam a todos os degraus. Elas nunca
        # chegavam à escrita porque o pool só guarda o que uma busca do YouTube
        # devolveu.
        #
        # ⚠️ A OBJEÇÃO DOCUMENTADA NÃO SE APLICA A ESTA FONTE. O bloco que proíbe
        # gravar linhas do índice diz *"o índice só conhece o artista da semente,
        # então isso produziria a discografia de um artista só"*. Verdade lá, e
        # falso aqui: `do_banco` lê o TOP DO PEDIDO — classic rock 143 faixas/54
        # artistas, samba 92/27, new wave 68/31, forró 49/26.
        #
        # Efeito no pool vivo: 118 inéditas, 41 → 69 artistas. A guarda de variedade
        # ACEITA (uma união só pode manter ou aumentar a contagem), o teto de 6 corta
        # o excedente de 4 artistas, e custa ZERO cota do YouTube.
```

### _semeia_o_genero

```
# (linha 2964)
    """Enche `b` com os artistas do GÊNERO — a palavra do gênero nunca é semente.

    ⚠️ ISTO ERA UM `if` DE 92 LINHAS dentro de `build_radio_batch`, a maior
    função do arquivo (706 linhas em 38 comandos de topo). Os outros 37 já se
    liam em sequência; este era o único monólito.

    ⚠️ MUTA `b` E NÃO DEVOLVE NADA, e foi isso que tornou o corte seguro:
    medido antes, o bloco tem ZERO saídas e ZERO `return` — as faixas entram
    pelo lote, que é o canal que todas as fontes já usam.

    ⚠️ E A PALAVRA DO GÊNERO NÃO É SEMENTE: buscar "classic rock" no YouTube
    devolve livestream e tutorial. A cena vem dos ARTISTAS do topo da tag.
    """
```

```
# (linha 2977)
    # CATALOGUE FIRST — but only for its share. Free, and it seeds the batch
    # with tracks the seed artist is known for. It deliberately does NOT fill
    # the batch: the index holds only the seed artist, so a catalogue-only
    # station is a single-artist discography (measured: 15 tracks, 1 artist,
    # led by deep cuts). Returns nothing for a genre seed, which then behaves
    # exactly as before.
    # OS ARTISTAS DO GÊNERO, e NUNCA a palavra do gênero.
    #
    # `seeds` colapsa para `[seed]` quando `no_spend` — a semente CRUA,
    # porque "the seed set is for spending". Aqui isso é veneno: medido ao
    # vivo, `by_artist("classic rock")` ACHOU uma linha (um upload chamado
    # "Best Classic Rock Songs 70s 80s 90s - Nirvana, Queen…") e a fila
    # inteira virou essa única playlist. Uma palavra de gênero não é chave
    # de artista, e quando por acaso é, o resultado é pior que vazio.
    #
    # `tag_top_artists` é uma leitura cacheada 7 dias, zero cota do YouTube
    # e zero chamadas de modelo — cabe nos 2,5s do `/play`, ao contrário da
    # escada completa do `_build_seed_set` (~1s medido).
```

```
# (linha 3005)
        # ORÇAMENTO MAIOR QUE O DOS VIZINHOS, e o número saiu de produção.
        #
        # `_NEIGHBOUR_BUDGET_S` é 0,9s porque um vizinho é um EXTRA sobre um
        # lote que o âncora já encheu. Aqui os artistas do gênero são a
        # fonte PRINCIPAL — sem eles a estação não tem catálogo nenhum.
        #
        # MEDIDO: local, 12 artistas rendiam 14 faixas; no Lambda, os mesmos
        # 12 rendiam 3 (`radio_banked_neighbours added=3 neighbours=12`), e
        # o pool `s8` gravado saiu com 3 artistas e 6x Beatles em faixas
        # profundas. A rede do Lambda é mais lenta, o laço cortava no
        # relógio, e o que sobrava era o começo alfabético de dois artistas.
        #
        # 2,0s ainda cabe nos 2,5s do `/play` porque este caminho só corre
        # quando o pool está frio — e quando ele corre, é ele ou nada.
```

```
# (linha 3022)
        # A CONTRIBUICAO CHEGA AO LOTE, e e a linha que fecha o buraco.
        #
        # Ate aqui so `_from_fanout` preenchia `harvest_channels`, entao
        # uma estacao servida do indice — que e a rota barata e a que este
        # trabalho tornou a principal do genero — respondia ao usuario e
        # nao fazia o produto melhorar em NADA. Medido: shareable=0,
        # canais=0, inclusive gastando.
```

```
# (linha 3030)
        # AS BUSCAS PASSAM A PERSEGUIR O QUE FALTA, com nome e sobrenome.
        #
        # `_from_banked_names` acabou de ler o índice E a tabela de famosas
        # de cada artista — as duas leituras de que a cobertura precisa.
        # Medir o gap aqui não custa rede nova: é um `BatchGet` sobre dados
        # que a requisição já pagou.
        #
        # E o gap é grande de um jeito que a ordenação não resolve. MEDIDO,
        # 12 artistas de cada gênero:
        #
        #     genero          linhas   servivel apos fama   artistas com ZERO
        #     classic rock      110          38                   0/12
        #     samba             143          39                   0/12
        #     forro             114          26                   6/12
        #     jazz               47          18                   7/12
        #
        # Uma fila de 20 com variedade precisa de mais que 18-26 faixas
        # servíveis, e é por isso que a segunda escuta cai de 13 artistas
        # para 5. Comprar "Jorge Ben" devolve 25 resultados dos quais ~1 é
        # canônica; comprar "Jorge Ben Mas, Que Nada!" compra o alvo.
        #
        # A cota gasta é a MESMA — este bloco não acrescenta buscas, decide
        # quais sementes ocupam as vagas que `_MAX_SEED_SET` já permitia.
        # ⚠️ O CONJUNTO É MARCADO ANTES DO GAP, e o gap NÃO roda sobre ele.
        #
        # `_seeds_do_gap` recebe NOMES DE ARTISTA e pede os top tracks de
        # cada um para compor "artista + música". Passar-lhe uma semente
        # que JÁ é "The Beatles Come Together" faz ele buscar os hits de um
        # artista chamado "The Beatles Come Together" e concatenar de novo:
        # medido, saiu "The Beatles Come Together THE BEATLES Come Together"
        # e "The Beatles Something Formation & Development".
        #
        # Um conjunto já chega com o alvo resolvido — não há gap a medir.
```

### build_radio_batch

```
# (linha 3092)
    #: ⚠️ O MELHOR-ATÉ-AGORA, para quem me chama com prazo.
    #:
    #: `asyncio.wait_for` CANCELA e descarta tudo o que estava em andamento, e
    #: medido em produção isso joga fora uma fila pronta: `classic rock` leva
    #: 9,11s e devolve Blue Öyster Cult, Toto, 10cc, CCR, Queen e The Who —
    #: mas o `/play` corta em 2,5s e o ouvinte recebe ZERO. Aconteceu 23 vezes
    #: em 24h.
    #:
    #: Os 8s depois do primeiro segundo são ENRIQUECIMENTO, não descoberta:
    #: `_com_as_famosas` 1,75s, `_vereditos_do_banco` 1,44s, `_audiencia_do_banco`
    #: 1,43s e `classify.non_song_indexes` 1,20s (uma chamada de modelo no
    #: caminho quente). O pool guardado já respondia aos 0,94s.
    #:
    #: Uma lista do chamador sobrevive ao cancelamento — o `dict` de `aviso` já
    #: usa a mesma forma. Preenchê-la é barato e quem não passa nada não paga
    #: nada.
```

```
# (linha 3113)
    """Return up to ``limit`` fresh, POPULAR music tracks for the user's station.

    ``no_spend`` — RENOMEADO de `cached_only`, porque aquele nome precisava de
    um aviso em maiúsculas logo abaixo dizendo o que ele NÃO era. Quando um
    nome exige uma correção imediata, o nome está errado: "cached only" lia-se
    como um modo mais pobre, e é um interruptor de gasto.

    ``no_spend`` answers from stores alone — the station pool and the banked
    catalogue, two DynamoDB reads, **zero YouTube quota and no model calls** —
    and returns ``[]`` rather than paying for the live fan-out.

    IT IS A LATENCY SWITCH, NOT A CHEAPER MODE. `/v1/home/play` needs the
    up-next list without making the first track wait on 4-8 provider searches;
    it takes what the stores can answer instantly and lets the client's normal
    refill (`/v1/home/radio`, unchanged) top the queue up afterwards. Every
    quality property still holds, because the pool it reads was built by the
    full path: judged, fame-ordered, band-shuffled.

    WHY A FLAG AND NOT TWO FUNCTIONS. Splitting this into `batch_from_cache` /
    `batch_from_sources` was the first plan and it was wrong for this codebase:
    the function is long in LINES and short in STATEMENTS — long because every
    decision is explained, not because it is complex.

    (A line count used to sit here. It said 368 while the file held 440: a
    number inside a comment rots by construction, so only the argument stays.)

    Cutting it in two would scatter
    those statements across files and separate each decision from the measured
    comment that justifies it, which is the documentation this project relies
    on to stop re-deriving the same fixes. One parameter, one early return.

    Three properties the caller relies on:
      - POPULAR-ONLY: the pool is restricted to YouTube music results (official /
        high-relevance mainstream songs); the public-domain / CC providers
        (Internet Archive, Jamendo) are dropped so an obscure archive upload can
        never surface on a music station.
      - SIMILAR-START: the first batch is seeded from exactly what the user asked
        (their genre / artist / song) + its Last.fm-similar artists.
      - ENDLESS: ``evolve`` (the currently-playing artist, passed by the caller on
        each refill) drifts the seed set through the similarity graph, and the
        per-user history exclusion guarantees a track never repeats — so the
        station keeps finding fresh similar-popular songs indefinitely.

    Excludes both the caller-supplied ``exclude`` (current queue + client recents)
    and the user's server-side play history. Shuffled for variety.

    ``aviso`` — um dicionário do CHAMADOR, preenchido com ``similar_to`` quando
    a fila teve de trocar de cena. Ver `_da_cena_vizinha`.

    ⚠️ PARÂMETRO DE SAÍDA, e não um valor de retorno, porque três chamadores já
    dependem da assinatura atual (`queue_builder`, o router do rádio e o do
    karaokê) e só um deles tem interface para mostrar o aviso. Mudar a tupla de
    retorno obrigaria os outros dois a desempacotar algo que ignoram.
    """
```

```
# (linha 3167)
    # DUAS EXCLUSÕES COM FORÇAS DIFERENTES, e fundi-las era o defeito.
    #
    #   `exclude`  a fila que está tocando e o que a busca já ofereceu.
    #              PROIBIÇÃO: repetir isto é o defeito dentro de uma playlist.
    #   histórico  30 dias do que o ouvinte já escutou.
    #              PREFERÊNCIA: renovar é bom, mas música boa pode voltar.
    #
    # Elas viviam num `set` só (`excluded |= await recent_env_ids(...)`), então
    # a preferência ganhava força de proibição — e a aritmética fazia o resto:
    # um pool de 125 úteis serve 20 por volta, seca em 6 voltas, e o TTL do
    # histórico é de 30 DIAS. Medido: `forro [20,20,20,20,20,1,0]`.
    #
    # Agora o histórico segue por fora, ORDENADO, e só é consultado quando
    # faltam faixas — ver `_completa_repetindo`.
```

```
# (linha 3186)
    # RESOLVE "NACIONAL" BEFORE ANYTHING IS KEYED ON THE SEED.
    #
    # The station POOL (`HOME#STATION`) is keyed on the raw seed and is
    # cross-user with no TTL, and it is read BEFORE any fan-out — so localising
    # only inside `_clean_tag` fixed the tag while a pool built under
    # "rock nacional" kept serving Argentine rock to Brazilians forever.
    # Measured after that first fix: the tag correctly resolved to
    # `rock brasileiro` and returned Titãs, while the station still played
    # Callejeros and Viejas Locas from a 60-track cached pool.
    #
    # Doing it once, here, makes the pool key, the tag lookup and the search
    # seeds agree by construction — and a Brazilian's pool stops colliding with
    # an Argentine's, which is the same reason `country` is already in the key.
```

```
# (linha 3202)
    # E O NOME CANÔNICO DA CENA, PELO MESMO MOTIVO E NO MESMO LUGAR.
    #
    # O comentário acima já enuncia a regra — "resolve before anything is keyed
    # on the seed" — e ela valia só para "nacional". O Last.fm indexa cada cena
    # sob UM nome, e o pedido raramente é ele: `tag_canonical` existe para isso
    # e `_build_seed_set` já o usa para escolher os ARTISTAS. O que faltava era
    # a CHAVE DO POOL usar a mesma resposta.
    #
    # MEDIDO, e o defeito é exatamente o que o comentário acima descreve:
    #
    #     tag `rock classico`   11 artistas: Maggie Bell, Rei Lagarto, Janela Oval
    #     tag `classic rock`    12 artistas: Fleetwood Mac, Beatles, Queen
    #
    #     pool s8|rock classico|br|    42 faixas, ZERO dos 12 nomes do topo
    #     pool s8|classic rock|br|    138 faixas, o cânone inteiro
    #
    # O índice tem 239 faixas dos 12 nomes certos e a fila servia nenhuma —
    # duas gavetas para a mesma cena, e quem pede na PRÓPRIA LÍNGUA cai na
    # errada. É a terceira vez que esta forma aparece nesta base (o `|bg`, o
    # mercado do artista, e agora o nome).
    #
    # ⚠️ CONSERVADOR PELA MESMA RAZÃO QUE `_localise_national`: `canonical_tag`
    # devolve "" quando nenhuma tag guarda o pedido, e aí o pedido segue
    # intacto. Ele nunca ALARGA — o prompt proíbe ("never drop part of the
    # request"), medido com `sertanejo raiz`, que não vira `sertanejo`.
    #
    # ⚠️ E SÓ EM GÊNERO: uma estação de ARTISTA não tem tag de cena, e pedir
    # uma canônica para "metallica" seria trocar o pedido do ouvinte.
```

```
# (linha 3234)
    # THE SEED SET IS FOR SPENDING, so `no_spend` does not build it.
    #
    # It expands the ask into similar artists via Last.fm — free of YouTube
    # quota but NOT free of time, and its three consumers all sit on the
    # expensive side: the fan-out, the pool refresh, and a log line. Measured
    # while writing this: building it cost ~1s per call on a path whose entire
    # reason to exist is answering before the first track starts.
    #
    # CADA OUVINTE COMEÇA EM OUTRA PÁGINA — o terceiro objetivo do plano:
    # "se o usuário clicar duas vezes em rock clássico precisa ser diferente em
    # cada uma".
    #
    # O MECANISMO JÁ EXISTIA e é bom: `_build_seed_set` roda a janela de
    # artistas por `page`, com um `stride` que protege até tags finas. O que
    # faltava era o ponto de PARTIDA — os cinco pontos de início do app mandam
    # `page: 0` fixo (só os refis incrementam), então toda estação começava na
    # mesma janela e dois ouvintes recebiam a mesma fila.
    #
    # DERIVADO, e não sorteado, por três razões que `rotation.py` detalha: o
    # pool é cross-user e sem TTL, um lote irreproduzível não se depura, e os
    # refis precisam continuar de onde o ouvinte começou (a rotação SOMA a
    # `page` em vez de substituí-la).
```

```
# (linha 3260)
    # The bare seed still goes in, so `_Batch` and the pool key are unchanged.
    # ⚠️ A ATRIBUIÇÃO ATRAVESSA JUNTO COM AS SEMENTES. `_build_seed_set` monta
    # consultas dirigidas ("Romeo Santos Promise (feat. Usher)") a partir de
    # alvos que TÊM artista e título; sem carregar o par até a escrita, a
    # linha é gravada sob o nome do canal do YouTube e o pedido nunca a acha.
```

```
# (linha 3277)
    # THE GENRE WORD ITSELF, but only when licensed audio is wanted.
    #
    # A genre station seeds from the tag's TOP ARTISTS, because searching the
    # bare word on YouTube returns livestreams and tutorials (see
    # `_build_seed_set`). That is right for YouTube and fatal for Jamendo:
    # measured against the live API, Jamendo returns 20 tracks for "piano",
    # "lofi", "ambient" and "jazz", and **0 for every artist name** — it is a
    # Creative-Commons catalogue, so the famous artists a tag expands into are
    # exactly the ones it does not have.
    #
    # So relaxing the adapter filter alone changed nothing: by the time the
    # fan-out ran, every seed was an artist name no CC provider could answer.
    # Appending the raw word gives the licensed providers the one query they
    # can serve, without removing any artist seed YouTube depends on.
```

```
# (linha 3294)
    # THE ARTIST THIS STATION IS ABOUT, or "" for a genre station.
    #
    # `genre` already distinguishes the two everywhere else; this is the same
    # distinction reaching the ordering step. A genre seed is not an artist —
    # anchoring "sertanejo" would look for a channel called Sertanejo — so it
    # stays empty and the rotation is untouched.
```

```
# (linha 3302)
    # ONE OBJECT INSTEAD OF TWENTY ENCLOSING NAMES.
    #
    # Each source used to be a closure mutating `pool`, `seen`, `shareable` and
    # a dozen more in place, which is why none of them could be read or tested
    # on its own — and why the catalogue path was bolted on with an
    # `if not genre:` rather than composed.
    # O PEDIDO, congelado — ver `Requisicao`. O que muda durante o lote
    # fica no `_Batch`; o que o ouvinte pediu nao muda mais daqui.
```

```
# (linha 3334)
    # PERMANENT STATION POOL — checked before spending ANY quota.
    #
    # This is the difference between a product that works and one that stops
    # after ~20 station starts a day. A refill fans out 4-8 searches at 100
    # units each; the daily grant is 10,000 units for ALL users combined. The
    # seed space, though, is small and bounded — a couple of hundred strings
    # cover every station the product will ever play — so a pool is worth
    # keeping rather than rebuilding.
    #
    # Served immediately even when stale: a slightly old station is enormously
    # better than the silent one users get today when the shared quota trips.
    # The refresh happens below, after the user already has their music.
    #
    # A cache is an optimisation, so its failure must cost latency and quota
    # — never the station. station_pool.load() already swallows its own
    # storage errors, but a failure in the DynamoDB resource itself (expired
    # credentials, a torn-down client, the table briefly unreachable) raises
    # BEFORE that handler and propagated all the way out of the request,
    # turning a cache miss into a dead station. Fall through to the live
    # fan-out instead, which is exactly what a miss does.
```

```
# (linha 3362)
    # O PLANO VALE PARA A REQUISIÇÃO INTEIRA, e não só para o bloco do pool.
    #
    # Ele decide DUAS coisas que acontecem em lugares diferentes da função: se o
    # pool pode encerrar (logo abaixo) e quantos canais colher (no fim). São a
    # mesma decisão — "colher primeiro, buscar o resto" — e separá-las em duas
    # constantes independentes foi como o produto acabou com um teto fixo de
    # colheita que ignorava o tamanho do gap.
    #
    # ⚠️ `hits` É COBERTURA DO PEDIDO, NUNCA O TAMANHO DO POOL.
    #
    # `plan_for` compara `hits` com `limit × OVERSHOOT` para saber quanta
    # descoberta falta. A pergunta que ele faz é "de quantos alvos DESTE pedido
    # o banco dá conta" — uma fração do que o usuário pediu, que
    # `coverage.measure` responde contando alvos nomeados resolvidos.
    #
    # Uma versão passava `len(fresh)`, o tamanho do pool. Parece equivalente e
    # é o oposto: um pool de 39 comparado a um alvo de 200 lê como "mal
    # coberto" SEMPRE, para toda busca que exista — e o app passa a decidir por
    # um número que não tem relação com o pedido. Há buscas com pool enorme e
    # buscas sem nada; o tamanho do pool não é referência de decisão para
    # nenhuma delas.
    #
    # ABSTENÇÃO É `None`, E NÃO ZERO. Zero significa "o banco não cobre nada" e
    # manda descobrir tudo; não conseguir medir é outra coisa, e nesse caso o
    # plano segue com a informação que tem.
    #
    # UMA LEITURA DE COTA POR REQUISIÇÃO — o balde não muda no meio dela.
```

```
# (linha 3394)
    #: Quantos alvos ESTE pedido sabe nomear — o denominador do plano.
    #:
    #: ⚠️ DECLARADO AQUI, COMO OS DOIS ACIMA, e por isto: o bloco que o
    #: preenche é condicional (`if pode_gastar(...) and genre and seeds`), então
    #: todo caminho que não entra nele deixaria o nome sem ligar.
    #: `UnboundLocalError` no caminho quente — dois testes de
    #: `test_a_fila_chega_a_20.py` pegaram, e é a mesma família de defeito que
    #: `_do_pool_guardado` já tinha com `fame`.
```

```
# (linha 3404)
        # SÓ ONDE HÁ ALVOS NOMEADOS E ONDE A MEDIÇÃO MUDA ALGO.
        #
        # `no_spend` é o caminho da primeira música, com 2,5s para tudo; medir
        # ali custaria rede sem mudar nada, porque aquele caminho não descobre.
        # E com a cota esgotada a resposta do plano é a mesma qualquer que seja
        # a cobertura — não há busca a decidir, então perguntar é latência pura.
```

```
# (linha 3418)
        # ⚠️ E AS SEMENTES SÃO USADAS, não medidas e jogadas fora.
        #
        # Esta chamada existia só para medir cobertura, e o `_` descartava
        # exatamente os alvos que a cota deveria comprar. MEDIDO em `cumbia`:
        # o gap escolhia "La Sonora Dinamita Que Nadie Sepa mi Sufrir" e as
        # buscas que saíam eram "Los Gaiteros de San Jacinto", "La Yegros",
        # "Kumbia Queers" — onze nomes de artista, nenhum alvo.
        #
        # O comentário logo abaixo já dizia o custo: comprar "Jorge Ben"
        # devolve 25 resultados dos quais ~1 é canônica; comprar "Jorge Ben
        # Mas, Que Nada!" compra o alvo. A cota gasta é a MESMA.
```

```
# (linha 3439)
        # ⚠️ A UNIDADE DO ALVO. `hits` conta alvos DESTE pedido, então o alvo
        # de estoque não pode ser 200 faixas absolutas: um pedido que nomeia
        # 117 músicas ficava com `falta = 83` mesmo cobrindo tudo, e comprava
        # cota para sempre. Ver `plan.plan_for`.
```

```
# (linha 3456)
            # ⚠️ E ESTE É O CAMINHO QUE ATENDE QUASE TODA REQUISIÇÃO.
            #
            # `_do_pool_guardado` devolve `None` quando o pool não deu conta,
            # mas devolve a fila SEM CONFERIR COMPRIMENTO quando deu — há um
            # único `return lote` nela, sem nenhum `len(lote) >= limit`. Então
            # uma fila de 11 saía daqui como resposta final e a escada da
            # similaridade nunca rodava, exatamente como acontecia no retorno
            # frio.
            #
            # Corrigir só um dos dois retornos é a armadilha mais cara deste
            # arquivo, e ela já tem nome: `_drop_unheard` nasceu só no retorno
            # final e nunca rodava no caminho comum.
```

```
# (linha 3473)
                # ⚠️ O MERCADO VIAJA NOS DOIS RETORNOS. Sem isto, o caminho
                # QUENTE — o que atende quase toda requisição — cairia na
                # prateleira universal e um ouvinte no Brasil receberia pop
                # global em vez de samba. É a quarta vez que este arquivo
                # pune "consertei uma saída e esqueci a irmã".
```

```
# (linha 3491)
        # E OS VIZINHOS QUE JÁ TEMOS, para a reserva que o âncora não pode
        # tomar. `_from_catalogue` só conhece o artista da semente, então
        # sozinho ele nunca passa do teto de 40% — medido: Iron Maiden com 60
        # linhas e 18 famosas devolvia exatamente 8, que é `int(20 * 0.4)`.
        # Os outros 60% eram reservados aos vizinhos e ficavam VAZIOS, porque
        # vizinho só chegava pelo fan-out, que o caminho do `/play` não paga.
```

```
# (linha 3499)
    # THE ONLY THING `no_spend` SKIPS IS THE SPENDING. Everything after the
    # sources — judge, fame ranking, banding, artist rotation — still runs, so a
    # cached-only batch is ordered by exactly the same rules as a full one and
    # is simply shorter. Returning the raw pool here would have been the easy
    # version and the wrong one: it is the ordering that makes a batch a
    # station rather than a list.
    #
    # Expressed as a skip rather than by indenting the block below, because that
    # block is mostly measured comments attached to specific lines — moving them
    # would separate each decision from its evidence for no behavioural gain.
    # ⚠️ O PLANO MANDA NA BUSCA — e até aqui ele era calculado e IGNORADO.
    #
    # `plano.searches` era lido em ZERO lugares (provado por AST sobre este
    # arquivo: só `.reason` e `.harvests` tinham leitor). Quem decidia quantas
    # buscas sair era `_MAX_SEED_SET = 4`, um teto fixo — então uma cena cujo
    # banco já cobre o pedido pagava as mesmas 4 buscas de uma cena fria, e o
    # recurso que não se compra era gasto para redescobrir o que já se tem.
    #
    # O corte vem AQUI e não no `_build_seed_set`: as sementes do gap são
    # remontadas logo acima (`_seeds_do_gap`), e cortar antes as deixaria
    # escapar do teto. Aqui a lista é final e a busca ainda não aconteceu.
    #
    # ⚠️ NUNCA ZERA O FAN-OUT. `plan_for` já garante `searches >= MIN_DISCOVERY`
    # sempre que falta alguma coisa, e quando não falta (`index_rich`) o valor é
    # 0 — mas o fan-out É quem supre os artistas similares e bate no cache de 1h,
    # então zerá-lo trocaria "não gastar busca" por "estação sem vizinhos".
    # `None` significa "sem teto", que é o comportamento de sempre.
    #
    # ⚠️ E O LIMITE VIAJA COMO ARGUMENTO, SEM TOCAR EM `b.seeds` — a primeira
    # versão disto fatiava a lista do lote, e teria quebrado o pool em silêncio.
    # `ordem_da_cena(b.seeds)` monta `{artista: posição}` para a guarda de
    # variedade do `station_pool.save` e para `_fame_score_of`; encolher a lista
    # encolhe esse mapa, e o arquivo já registra o custo — "samba com 4 sementes
    # canônicas buscou 103 faixas e ZERO entraram". A busca é que tem teto; a
    # cena continua inteira.
```

```
# (linha 3538)
    # The fan-out ALWAYS runs: it is what supplies the similar artists. Its
    # searches are the same ones as before and hit the same 1h cache, so this
    # is not new spend — the catalogue's contribution is a quality gain (known
    # songs, first) plus fewer tracks needed from the pool per refill.
```

```
# (linha 3545)
    # Graceful degradation: a brand-new (seed, lang) starts with a COLD cache
    # (lang is part of the cache key, correctly — so pt and en searches of the
    # same word don't cross-contaminate). If the shared YouTube quota is ALSO
    # tripped, live search can't fill that cold cache and the lang-biased pass
    # yields nothing. relevanceLanguage is only a SOFT bias, so retry the same
    # seeds WITHOUT it (the no-lang cache is the warmest) rather than handing the
    # user an empty station. No-op under normal quota (the lang pass already
    # filled the pool).
```

```
# (linha 3558)
    # Keep what the quota just bought. Without this the next refill of the
    # same station re-pays the identical 400-800 units — which is exactly why
    # the permanent index held 11 rows after months of production traffic
    # while radio, the biggest consumer, cached nothing at all.
    #
    # But NEVER persist a degraded batch. When YouTube is down the filter
    # above admits CC/archive tracks so the user gets a station instead of an
    # empty screen — that is a fallback for one request, not a description of
    # the station. The pool has no TTL and is shared by every user, so saving
    # it here would make a few hours of exhausted quota permanent for
    # everybody. Same failure the search cache had: a transient outage
    # becoming a lasting bad answer.
    #
    # Guarded for the same reason as the read: this runs AFTER the user's
    # tracks are assembled, so letting a storage error escape here would
    # throw away a perfectly good station over a failed cache WRITE. The
    # cost of a lost write is re-paying the quota next time; the cost of an
    # exception is the user getting nothing.
    # REUSE THE SAVE'S VERDICTS. `shareable` and `b.pool` are the same tracks
    # minus this user's exclusions, so letting `_ranked` judge them again would
    # be two model calls for one answer.
    # `None` means "nobody has judged these", which is NOT the same as an empty
    # set ("judged, all clean"). Conflating them would skip the judge entirely
    # whenever the save was skipped — the exact hole this change exists to close.
```

```
# (linha 3584)
    # `spend` NÃO ENTRA AQUI, e a distinção é o ponto.
    #
    # Aquela flag existe por LATÊNCIA: um fan-out leva 19-63s e não pode estar
    # no caminho de quem espera a primeira faixa. Mas ela vinha vedando também
    # a CONTRIBUIÇÃO — gravar o pool e colher — que são coisas diferentes.
    #
    # Hoje isto é um no-op: `shareable` só é preenchido dentro de
    # `_from_fanout`, que o caminho barato não roda, então a lista está vazia
    # de qualquer forma. A condição honesta é essa mesma: "tenho algo para
    # contribuir?". Se um dia outra fonte preencher `shareable` sem fan-out, a
    # contribuição acontece em vez de ser silenciosamente suprimida.
```

```
# (linha 3604)
            # O ARTISTA QUE O MODELO ACABOU DE RESOLVER TEM DE CHEGAR NA FILA.
            #
            # `save` pergunta "quem canta este upload?" a um modelo e reescreve
            # o `subtitle` — medido em produção, `station_pool_artist_resolved
            # trocados=51` de 55 faixas numa única requisição. Mas devolvia só
            # os veredictos do juiz, e os envelopes corrigidos ficavam no banco:
            # o lote continuava com `b.pool`, cujos nomes ninguém tocou.
            #
            # O efeito no app, estação `sertanejo`: "Chora Me Liga" QUATRO vezes
            # — a mesma gravação de João Bosco & Vinícius por quatro canais
            # (`Carolina Vergara`, `LuCaS Gentil`, `Mariana Abelar`, `Resende
            # BarraMansa`). Com quatro nomes de artista, a dobra as via como
            # quatro intérpretes, que é repertório legítimo pela regra.
            #
            # O banco ficava certo e o ouvinte recebia o errado. Não é uma
            # chamada nova ao modelo — é aproveitar a que já foi paga.
```

```
# (linha 3626)
    # Harvest the channels this batch used, AFTER the batch is complete.
    # Awaited, not detached — Lambda freezes the environment when the response
    # returns, so a background task may never run. See `_schedule_harvest`.
    # Mesma separação do save acima: a condição honesta é ter canais.
    # QUANTOS O PLANO PEDIU, e não um número fixo.
    #
    # `plan.harvests` sai da mesma subtração que decide as buscas: "colher
    # primeiro, buscar o resto". Uma estação cujo índice já cobre o pedido
    # recebe `harvests=0` e não paga nada; uma fria recebe o teto.
    #
    # NUNCA NO `/play`. Colher é uma chamada de modelo por faixa mais uma
    # escrita; aquele caminho tem `QUEUE_DEADLINE_S` (2,5s) para a fila inteira
    # e existe para que a primeira música comece em segundos. O refil roda
    # DEPOIS de a música começar, com o prazo do cliente (15s) por rodada — é
    # onde a colheita cabe, e sempre coube.
    #
    # ⚠️ `_schedule_harvest` É SEMPRE CHAMADA, e o limite entra por `quantos` —
    # a diferença custou sete testes vermelhos. O passo 8 deste trabalho
    # estabeleceu que um lote `no_spend` CONTRIBUI o que descobriu, e um teste
    # o prende (`test_a_no_spend_batch_still_contributes_what_it_has`): coletar
    # canais é grátis e é o que faz o produto melhorar na rota barata. Pular a
    # chamada desfazia isso.
    #
    # ⚠️ E A GUARDA É DE TEMPO, NÃO DE COTA — `plan_for(interactive=...)` não
    # serve aqui, verificado: ele devolve `harvests=4` nos dois modos, e está
    # certo, porque `interactive` reserva o balde de BUSCA e colher sai do
    # outro. O que o `/play` não pode pagar são os 10-17 segundos.
```

```
# (linha 3676)
        # ⚠️ AQUI NÃO, e a diferença com o caminho do pool é real: este ramo
        # ACABOU de rodar `_from_fanout` com as mesmas sementes. Buscar de novo
        # pagaria as mesmas 4 chamadas pelo mesmo cache de 1h e devolveria as
        # mesmas faixas — gasto sem faixa nova. O ramo do pool quente não fez
        # busca nenhuma, e é lá que o degrau tem o que trazer.
```

```
# (linha 3685)
    # ⚠️ O ÚLTIMO DEGRAU: não temos o que ele pediu, o que ele aceitaria?
    #
    # Devolver `[]` aqui era o comportamento antigo, e uma fila vazia se parece
    # com "quebrado" tanto quanto com "esta música não existe". Acontece com
    # cena que o Last.fm mal cataloga (`canzone napoletana` tem 14 faixas na
    # tag inteira) e com pedido por atividade num índice feito de música
    # cantada (`musica pra dormir`: 2 tocáveis para 200 alvos).
    #
    # ⚠️ TROCA A CENA, NUNCA A RÉGUA. Os alvos vizinhos atravessam os MESMOS
    # degraus — reconhecimento inclusive. Servir a cauda desconhecida do que
    # foi pedido seria pior que o hit de uma cauda desconhecida do que foi
    # pedido.
    #
    # ⚠️ E AGORA ELE TAMBÉM COMPLETA, não só substitui. A condição era
    # `if lote:` — qualquer fila não-vazia encerrava aqui, então uma fila de 11
    # era entregue como resposta final e o degrau vizinho nunca rodava. A regra
    # do fundador é explícita: *"as 20 músicas famosas precisam sempre ser
    # retornadas, o mais similar possível"* — degradar pela SIMILARIDADE, nunca
    # pelo comprimento.
    #
    # O piso de credibilidade continua valendo para a SUBSTITUIÇÃO (fila vazia)
    # e não para o COMPLEMENTO — ver `_da_cena_vizinha`.
```

### _ordered

```
# (linha 3730)
    # DOIS DADOS QUE JÁ FORAM LIDOS, e por isso viajam em vez de serem relidos.
    # `build_radio_batch` consulta o histórico e o pool gravado no começo; ler
    # de novo aqui custa ~1s no caminho da resposta, e um teste que limita o
    # tempo total pegou exatamente isso (6,09s contra um teto de 6,0s).
```

```
# (linha 3736)
    # ⚠️ OS DOIS CAMINHOS COMPARTILHAM ESTA FUNÇÃO, e estes dois parâmetros são
    # a diferença entre eles. Antes disto o caminho do pool quente repetia as
    # CINCO regras de ordenação em linha — e o próprio arquivo registra QUATRO
    # bugs causados por isso, todos da mesma forma: uma regra corrigida num
    # retorno e esquecida no outro ("toda regra que decide o CONTEÚDO da fila
    # precisa correr nos dois retornos").
    #
    # `pontuacao`: o pool já foi julgado na ESCRITA (`station_pool.save`) e sua
    # fama sai de `_fame_score_of`, síncrono e já calculado. Chamar `_ranked`
    # de novo pagaria uma rodada de modelo por uma resposta que já existe,
    # dentro dos 2,5s do `/play`. `None` = julgue (o caminho de descoberta).
```

```
# (linha 3753)
    #: Este lote pode gastar busca para fechar as 20? O CHAMADOR decide, porque
    #: só ele sabe: o `/play` tem 2,5s e a regra `no_spend`, e um refil que o
    #: ouvinte já está escutando pode pagar. Ver a chamada logo abaixo de
    #: `_completa_do_indice`.
```

```
# (linha 3759)
    """A terceira fase: pontuar, julgar, e rodar por artista.

    `build_radio_batch` são QUATRO fases legíveis em ordem:

        1. REUNIR    o pool cacheado, depois as fontes    `_do_pool_guardado`
        2. ORDENAR   pontuar, julgar, rodar por artista   ESTA
        3. COMPLETAR da fila ordenada até as 20           `_completa_a_fila`
        4. entregar                                       `build_radio_batch`

    As fontes enchem `b`; a partir daqui nada mais o toca.

    ⚠️ ERAM TRÊS, E ESTE DOCSTRING DIZIA TRÊS ENQUANTO A FUNÇÃO FAZIA QUATRO.
    Depois de rodar por artista ela seguia tirando quem ninguém ouve, mantendo
    só as famosas, decidindo quem completa a lacuna, agendando colheita,
    comprando busca extra e repetindo em último caso — 153 linhas que o resumo
    não mencionava. Um nome que para de dizer o que a função faz não quebra
    nada: só faz cada leitor seguinte gastar o arquivo inteiro para descobrir
    que o resumo estava velho. A terceira fase agora tem dono e nome.
    """
```

```
# (linha 3778)
    #
    # `build_radio_batch` is now three phases you can read in order: gather
    # (the pool cache, then the sources), rank (score, judge, band), order
    # (rotate by artist). The sources fill `b`; nothing after this point
    # touches it.
    # AS FAIXAS VINDAS DO ÍNDICE CONTAM COMO JÁ EXAMINADAS, e é isto que faz a
    # fila caber no prazo. `song_store._playable` remove os rejeitados na
    # LEITURA, então uma linha bancada já passou pelo juiz na escrita — pedir
    # de novo é pagar duas vezes pela mesma resposta.
    #
    # Medido antes: `_ranked` levava 6,3s contra os 2,5s de prazo do `/play`,
    # e o `wait_for` descartava um lote inteiro já montado. O pool de estação
    # já reusava seus veredictos; o catálogo e os vizinhos não.
    #
    # `prejudged` só vira um set quando ALGUÉM julgou: `None` significa
    # "ninguém examinou", que não é o mesmo que "examinado e limpo". Conflatar
    # os dois puliria o juiz de vez.
```

```
# (linha 3800)
    # ⚠️ AS FAMOSAS QUE O BANCO JÁ CONHECE ENTRAM NO POOL, e não só quando a
    # fila sai curta. Enquanto a consulta era remendo de fila curta, um pool
    # cheio nunca a via: MEDIDO, `samba` tinha 42 famosas guardadas e a fila
    # usava 6; `classic rock` tinha 56 e usava 7.
    #
    # ⚠️ E AQUI, na sequência COMPARTILHADA, porque são DOIS retornos — o pool
    # guardado e o caminho frio. Este arquivo já registra quatro bugs de uma
    # regra corrigida num retorno e esquecida no outro; e posta depois, na
    # ordenação, as faixas somadas são descartadas em silêncio (10 de 10).
    # ⚠️ PUBLICAÇÃO DE SEGURANÇA TAMBÉM AQUI — o MESMO defeito do ramo do pool,
    # no caminho frio, que é o que quase todo pedido percorre.
    #
    # MEDIDO com rastro: quando `_com_as_famosas` é chamado, `fado` já tem 16
    # faixas em `b.pool` e `axé` tem 20 — material em mãos — e `b.parcial`
    # está VAZIO. O degrau roda sem teto útil (`do_banco` custa 10,67s em
    # `axé`, 1,29s em `fado`) e o prazo de 2,5s mata tudo depois dele. A
    # publicação própria de `_ordered` mora ~260 linhas adiante, depois do
    # sorteio e do espaçamento, e nunca é alcançada.
    #
    # Este arquivo já registra QUATRO bugs de "uma regra corrigida num retorno
    # e esquecida no outro". Este é o quinto: consertei o ramo do pool em
    # `4a5d3799` e deixei o frio.
    #
    # ⚠️ ORDENADA POR FAMA, nunca crua — publicar cego foi medido no outro ramo
    # e derrubou forró de 20 para 2. Os vereditos custam 0,14-0,37s.
    #
    # ⚠️ SÓ QUANDO NADA FOI PUBLICADO (`not b.parcial`): se o ramo do pool já
    # publicou, aquilo é melhor (passou por `_com_as_famosas`) e sobrescrever
    # seria perder o cânone que já chegou.
    #
    # MEDIDO, 3 rodadas por cena: `fado` 0 -> 6/16 e `axé` 0 -> 7/20 (a
    # primeira fila não-vazia dele), com rock clássico, new wave, sertanejo,
    # samba 20/20 e jazz 19/20 — todos inalterados. Cenas pequenas intactas:
    # enka, chorinho, maracatu, frevo, qawwali, cumbia e pagode servem 20 com
    # as abstenções preservadas. Bolero não muda em nada (15/20 e 10% de
    # variação são a linha de base dele, medida em árvore limpa).
    #
    # O conteúdo resgatado é cânone real: Amália Rodrigues, Madredeus e Carlos
    # do Carmo no fado; Ivete Sangalo, Timbalada e Claudia Leitte no axé.
    #
    # ⚠️ A FILA PODE SAIR CURTA (fado 16, axé 8 candidatos), e é a preferência
    # explícita do fundador: "fila curta vinda do banco é aceitável, melhor
    # que música desconhecida".
```

```
# (linha 3847)
    # ⚠️ LOCAL, NAO CAMPO: o resultado de `_com_as_famosas` e consumido so
    # nas duas linhas abaixo (a audiencia e a dobra por musica), dentro desta
    # funcao. Enquanto passava por `b.pool`, o lote INTEIRO ficava com uma
    # lista meio-processada visivel ao modulo todo entre um passo e o outro.
    #
    # ⚠️ E A ESCRITA SEGUINTE CONTINUA NO CAMPO, de proposito: `_completa_a_fila`
    # le `b.pool` depois (o universo admitido, para a busca extra e para
    # `_completa_repetindo`) e o comentario dela diz por que — "o pool gravado
    # tem o universo inteiro e nao encolhe". Localizar aquela seria mudar
    # comportamento, nao forma.
```

```
# (linha 3860)
    # ⚠️ DUAS COISAS DIFERENTES, e misturá-las foi o que manteve a régua de
    # intérprete viva por tanto tempo:
    #
    #   `tabelas`   o repertório de cada nome, e serve só à IDENTIDADE — provar
    #               que "Fagner" e "Raimundo Fagner" são a mesma pessoa (mesmo
    #               repertório) para não darem duas vagas. Ver
    #               `_uma_vaga_por_musica`.
    #   `audiencia` quantos ouvem cada MÚSICA, e é o que decide a ordem.
```

```
# (linha 3870)
    # UMA MÚSICA, UMA VAGA — mesmo em cinco embalagens diferentes.
    #
    # AQUI E NÃO EM `_dup_song`, e a razão é o dado: aquela função é síncrona e
    # roda na ADMISSÃO, antes de `fame_tables` existir. A tabela do artista é o
    # que torna esta dobra segura, então ela só pode acontecer onde a tabela já
    # está carregada — que é exatamente este ponto.
    #
    # MEDIDO no pool de `classic rock` gravado em produção: cinco uploads de
    # "Renegade" (o vídeo, a letra em espanhol, o HQ com legenda, o ao vivo)
    # ocupando cinco das vinte vagas. Cada cópia extra é um artista a menos na
    # fila, então isto conserta repetição E variedade de uma vez.
```

```
# (linha 3883)
    # ⚠️ O VEREDITO ENTRA NO SCORE (`_fame_score_of`), e NÃO numa ordenação
    # aqui. Ordenar neste ponto não servia para nada: `_quem_toca_hoje` e
    # `_spaced` rodam depois e reordenam por score, então a ordem era desfeita
    # três linhas abaixo — medido, a fila de forró saía com as fundas
    # espalhadas e Pabllo Vittar na primeira vaga.
    # ⚠️ E O RANK E A AUDIÊNCIA JUNTO, na mesma leitura. `_ordered` chama
    # `_banda_da_fama` duas vezes e as duas precisam da posição no catálogo do
    # artista — sem ela o sorteio volta a empatar a cauda com o hit dentro da
    # banda do topo (MEDIDO: 16 faixas de rank 5 a 53 lá dentro). E a audiência
    # CRUA, porque o degrau da evidência precisa distinguir "o provedor mediu
    # ZERO" de "o provedor não mediu", e `fama_da_musica` já perdeu a diferença.
    #
    # ⚠️ ESTE POOL NÃO É O DA LINHA ACIMA: `_uma_vaga_por_musica` reatribuiu
    # `b.pool` entre as duas leituras, então a `audiencia` que alimenta
    # `_ranked` vem do lote ANTES da dobra e estes três vêm de DEPOIS.
    # Juntá-los leria a lista errada — aqui não há leitura a economizar, só
    # uma trinca a nomear.
    # ⚠️ RANK E AUDIÊNCIA SÃO LOCAIS, NÃO CAMPOS DO LOTE — e isso é medido:
    # são escritos UMA vez (aqui) e lidos só nas duas chamadas de
    # `_banda_da_fama` logo abaixo, dentro desta mesma função. Enquanto eram
    # campos de `_Batch`, eram estado compartilhado por contrato e ninguém
    # conseguia saber, sem varrer o arquivo, que a vida deles cabia aqui.
    #
    # ⚠️ E O NOME IMPORTA: já existe um local `audiencia` nesta função (a
    # tabela lida ANTES de `_uma_vaga_por_musica` dobrar o pool). Eram DOIS
    # valores diferentes com nomes quase iguais no mesmo escopo — o comentário
    # acima já avisava que juntá-los leria a lista errada.
    #
    # `vereditos` FICA no lote: `_completa_a_fila` o lê depois que esta função
    # retorna, então ele é compartilhado de verdade.
```

```
# (linha 3917)
        # Já julgado na escrita: pontue e siga. `demoted` VAZIO porque ninguém
        # foi rebaixado AQUI — o juiz correu quando a linha foi gravada.
        #
        # ⚠️ UM CONJUNTO DE IDS, não uma contagem: `_ordered` faz
        # `e.id not in demoted`. Um inteiro aqui explode com `TypeError`, e
        # foi o que a suíte pegou.
```

```
# (linha 3932)
    # DROP THE JUDGED-JUNK BEFORE ROTATING, when there is enough left without it.
    #
    # Rotation gives every GROUP a slot before any group gets a second, and that
    # is what makes it fair to artists — but a fan-out returns junk on one-clip
    # channels, so each demoted upload is its own group and wins a slot as
    # readily as an artist holding twenty good songs. Measured on a live Queen
    # station: the model demoted seven uploads and the rotation served three of
    # them anyway, in slots 2-4, because "Audiobing", "Loudwire" and "Agency IK"
    # each had exactly one track.
    #
    # Scoring inside the rotation cannot fix that: it decides the ORDER of the
    # groups, not how many get a turn.
    #
    # ONLY WHEN THE BATCH SURVIVES IT. Below that, the demoted tracks come back:
    # a short station is worse than an imperfect one, and on a thin catalogue
    # the only upload of a song may be the flagged one — the same reason the
    # score demotes rather than deletes.
    # KEYED ON THE VERDICT, NOT THE SCORE. A score floor looks equivalent and
    # is not: position alone sinks the tail of a 30-track pool below any useful
    # threshold, so a floor of 0.35 discarded everything past index ~24 —
    # which is exactly where the OTHER artists were. Measured: a sertanejo
    # station came back 5 of 8 Luan Santana, the original complaint, caused by
    # the fix for a different problem.
```

```
# (linha 3964)
        # ⚠️ TODO O LOTE REPROVADO: servir é pior que não servir, e esta
        # conclusão JÁ FOI TOMADA no outro caminho.
        #
        # `station_pool.load` tem a guarda, com a medição anotada: *"'um pool
        # mal julgado ainda é melhor que silêncio' vale para um pool
        # PARCIALMENTE ruim, e se inverte quando ele é 100% lixo"*. Foi
        # aplicada na LEITURA e esquecida aqui — a quinta ocorrência de
        # "consertei uma saída e esqueci a irmã" neste arquivo.
        #
        # MEDIDO em `forro`, banco vazio, cota viva: o pool gravado tinha 5
        # envelopes e 5 em `notTheRecord` — o juiz acertou as cinco — e o
        # ouvinte recebeu as cinco, todas funk/eletro:
        #
        #     🎭 Eletro Funk Luiz Gonzaga - Pagode Russo
        #     FUNK TIKTOK - ONTEM SONHEI QUE ESTAVA EM MOSCOU
        #
        # Rebaixar 5 de 5 é o mesmo que não rebaixar ninguém: a ordem muda e
        # todas são servidas. A regra `len(keepers) >= b.limit` acima protege
        # o caso PARCIAL, que é certo (invariante 4, "rebaixar nunca apagar") —
        # e deixa passar justamente o caso de 100%, onde ela se inverte.
        #
        # ⚠️ É UMA CONTAGEM, NÃO UMA LISTA DE GÊNEROS: N de N reprovados, em
        # qualquer tamanho. Vale igual para `qawwali`, `enka` e `joik`.
        #
        # ⚠️ E NÃO HÁ SILÊNCIO: a escada de `_completa_a_fila` continua depois
        # daqui (índice, cena vizinha, mercado), e o chamador lê fila curta
        # como "gaste cota" no próximo refil. Preso por
        # `test_tudo_reprovado_nao_e_servido.py`.
```

```
# (linha 3998)
    # ⚠️ MAS UM VÍDEO QUE NÃO É MÚSICA NUNCA VOLTA, e é aqui que a regra acima
    # precisa parar. "Uma estação curta é pior que uma imperfeita" vale para um
    # COVER ou para o único upload de uma música — os dois ainda são a música
    # pedida. Um vídeo de compilação não é faixa nenhuma, e devolvê-lo por
    # falta de material entrega ao ouvinte algo que ele não pode escutar.
    #
    # MEDIDO em `hits de 2010`: `pool: 7, demoted: 7` — o juiz reprovou TODAS,
    # `keepers` ficou em 0, a condição acima falhou e as 7 voltaram inteiras:
    #
    #     Top 100 Songs From 2010 To 2020            610s
    #     DECADE OF POP • 100 Song Mashup            180s
    #     2010s Summer Mix ~Nostalgia Playlist     2.074s
    #
    # `classify.non_song_indexes` acerta 18 de 18 nesse conjunto — marca as 10
    # compilações e mantém 石川さゆり, Nusrat Fateh Ali Khan e Luiz Gonzaga.
    #
    # ⚠️ FALHA ABERTA: `non_song_indexes` devolve vazio em QUALQUER erro, então
    # uma queda do modelo não esvazia a fila — ela só deixa de podar.
```

```
# (linha 4038)
    # FAIXA SEM PÚBLICO NENHUM SAI — mas só se ainda sobrar lote, exatamente
    # como a linha acima faz com as rebaixadas.
    #
    # A REGRA DO FUNDADOR é "só música famosa e de boa qualidade". O que
    # aparecia contra ela era, por exemplo, "Come On Summer (It's Party Time)"
    # do Roger Taylor numa estação do Queen. Ele é integrante e a Last.fm o
    # devolve como artista similar, o que está certo — a faixa é que tem ZERO
    # ouvintes.
    #
    # ⚠️ O SINAL É OUVINTES, NUNCA "está na tabela de top tracks". Medido, e a
    # diferença é a distância entre um filtro e um desastre: 15 das 17 faixas
    # de uma fila do Queen caem como `MISSING_FROM_TABLE`, porque o
    # `clean_title` dos dois lados não casa — Bohemian Rhapsody, Radio Ga Ga,
    # A Kind of Magic e Under Pressure inclusive. Filtrar por isso apagaria o
    # Queen inteiro. Por OUVINTES a separação é limpa e sem zona cinzenta:
    #
    #     Bohemian Rhapsody   2.293.890      Let Me Entertain You  116.082
    #     Under Pressure      1.090.920      Father To Son          88.219
    #     Radio Ga Ga           711.399      Come On Summer              0
    #
    # GRÁTIS e do lado certo: Last.fm não tem cota diária e a resposta fica 7
    # dias em cache; nenhuma unidade do YouTube é gasta aqui.
```

```
# (linha 4061)
    # THE BAND, NOT THE RAW SCORE, and `party/jukebox.py` learned this first:
    # its own comment records that "fame rank gives every song a DIFFERENT
    # score (0.700, 0.688, 0.676…), so sorting on it picks the same winner
    # every single gap".
    #
    # `round_robin_by_key` promises that "equal scores keep their shuffled
    # order and two visits still differ" — but a score with no ties makes that
    # promise vacuous. Measured on the live index before this line: asking for
    # Queen three times returned THE SAME QUEUE all three times, because every
    # track had a distinct fame score and the sort was total.
    #
    # Collapsing to the band restores the ties the shuffle needs: quality
    # decides WHICH band, chance decides within it.
    # QUEM CONCORRE ÀS VAGAS — o mesmo sorteio do caminho do pool, pela mesma
    # razão. Ver `_quem_toca_hoje`: a banda cria empates, mas os bem ranqueados
    # são poucos e entram sempre, então ordenar-e-cortar serve a mesma fila.
    #
    # COM O SCORE, ao contrário do caminho do pool: aqui o lote vem do fan-out,
    # onde a diferença de qualidade entre candidatos é real e o vencedor que a
    # busca nomeou não pode ser descartado por acaso.
    # ⚠️ O QUE RESPONDE O PEDIDO NÃO ENTRA NO SORTEIO CONTRA O RESTO. O
    # sorteio existe para a variedade entre duas visitas, e ele corta 148 para
    # 30 — as 18 músicas do top 200 desta busca competiam por acaso com 166
    # faixas de catálogo e saíam 2. Elas SÃO a resposta; o sorteio decide o
    # que preenche o que sobrar.
    #
    # A variedade sobrevive porque o pedido devolve mais que `limit`: MEDIDO,
    # classic rock tem 135 tocáveis do top 200 para 20 vagas.
    # ⚠️ E O SORTEIO ACONTECE DENTRO DA RESPOSTA, não contra o pool. Proteger
    # a resposta e servir as 20 primeiras dá a MESMA fila em toda visita —
    # medido, 0% de variação, que é o defeito que `_quem_toca_hoje` existe
    # para evitar. Sorteando entre as 135 que respondem `classic rock`, as duas
    # coisas coexistem: tudo que sai responde o pedido, e duas visitas diferem.
    # ⚠️ COM RESERVA, porque `_spaced` roda DEPOIS e precisa de folga para
    # rodar por artista. Cortar em `limit` aqui deixava a rotação sem material
    # e a fila saía com Queen quatro vezes — é o mesmo defeito que
    # `_com_reserva` documenta: um filtro depois do corte não tem de onde
    # tirar.
    # ⚠️ UM SORTEIO SÓ, e ele decide entre QUEM RESPONDE O PEDIDO. Sortear a
    # resposta contra o pool inteiro a dilui — medido, 18 músicas do top 200
    # de `forró` competiam com 166 faixas de catálogo e saíam 2. Quando a
    # resposta enche as vagas, o resto do pool nem concorre.
    #
    # ⚠️ COM RESERVA, porque `_spaced` roda logo abaixo e precisa de folga
    # para rodar por artista: cortar em `limit` aqui deixava a rotação sem
    # material e a fila saía com Queen quatro vezes.
    # ⚠️ O QUE RESPONDE O PEDIDO NUNCA CONCORRE COM O CATÁLOGO — e a
    # prioridade entra no SCORE, não numa segunda chamada. O sorteio tem de
    # ser um só e colado em `_spaced`: sortear e não ordenar depois faz a
    # qualidade se perder, e `test_o_sorteio_vem_ANTES_da_ordenacao` prende
    # isso. Duas chamadas também davam duas listas que `_spaced` via
    # separadas.
    #
    # MEDIDO: 18 músicas do top 200 de `forró` competiam com 166 faixas de
    # catálogo e saíam 2; e uma resposta de 1 faixa perdia para 40.
```

```
# (linha 4117)
    # ⚠️ A RESPOSTA É SEPARADA ANTES DO SORTEIO, e não pontuada dentro dele:
    # `_quem_toca_hoje` colapsa o score em BANDAS e `band_of` satura na banda
    # 4, então somar prioridade ao score empata a resposta com qualquer faixa
    # de catálogo bem pontuada — a prioridade se perde no colapso.
    #
    # O sorteio continua sendo UM só, e colado em `_spaced` logo abaixo: o que
    # muda é QUEM entra nele. Quando a resposta enche as vagas, o catálogo nem
    # concorre; quando não enche, ele completa por trás dela.
```

```
# (linha 4126)
    # ⚠️ A RESERVA É PARA `_spaced`, NÃO PARA DILUIR A RESPOSTA. `_com_reserva`
    # pede o DOBRO das vagas para a rotação por artista ter de onde tirar; mas
    # completar essa folga com catálogo faz o catálogo competir no `_spaced` e
    # vencer. MEDIDO em `jazz`: 25 do top 200 numa reserva de 40, e a fila saía
    # com 4.
    #
    # Então o catálogo só entra para o que a resposta NÃO alcança — e quando
    # ela cobre `limit`, a reserva vira o tamanho dela.
```

```
# (linha 4140)
    # ⚠️ O SORTEIO TAMBÉM PRECISA VER O VEREDITO — e a premissa dele caiu hoje.
    #
    # O docstring desta função diz "A FAMA NÃO É O PREÇO DISTO... `fora-da-
    # tabela = 0`", e estava certo QUANDO a ENTRADA do pool era filtrada por
    # `_so_os_famosos`/`_so_as_conhecidas`. Essas duas eram réguas de ARTISTA e
    # foram apagadas (ver `station_pool.save`), então o lote que chega aqui já
    # NÃO é garantidamente famoso — e o sorteio cortava 143 para 60 sem saber
    # disso. MEDIDO no funil de `forró`: 19 famosas entravam, 14 sobreviviam.
    #
    # ⚠️ NÃO É UM FILTRO NEM UM LIMIAR, que é o overfit que esta função já
    # rejeitou ("banda > 0 é um limiar sobre um score derivado"). `_banda_da_fama`
    # só põe o veredito como degrau de FORA: o sorteio continua inteiro DENTRO
    # de cada tier, então a variedade entre duas visitas é preservada onde ela
    # importa — entre as famosas, que é o que o ouvinte vai receber.
```

```
# (linha 4189)
        # ⚠️ POR QUE, E NÃO SÓ QUANTO. O evento dizia `pool=0 returned=0` — que
        # a fila veio vazia, nunca o motivo. As recusas de `admit` são as três
        # regras que TODA fonte atravessa, então esta é a primeira pergunta de
        # qualquer investigação: caiu por duplicata, por teto de artista ou por
        # qualidade estrutural? São consertos opostos.
```

### _completa_a_fila

```
# (linha 4220)
    """A QUARTA fase: da fila ordenada até as 20 que o ouvinte recebe.

    ⚠️ ISTO ESTAVA DENTRO DE `_ordered`, E O DOCSTRING DELE MENTIA. Ele se
    anuncia como "a terceira fase: pontuar, julgar, e rodar por artista" — e
    seguia fazendo mais cinco coisas depois de rodar: tirar quem ninguém ouve,
    manter só as famosas, decidir quem completa a lacuna, agendar colheita,
    comprar busca extra e, em último caso, repetir.

    Um nome que para de dizer o que a função faz é o defeito de legibilidade
    mais caro que existe, porque ele não quebra nada — só faz todo leitor
    seguinte gastar 553 linhas para descobrir que o resumo estava velho.

    A REGRA QUE ESTA FASE SERVE, nas palavras do fundador: *"as 20 músicas
    famosas precisam sempre ser retornadas, o mais similar possível"*. Degradar
    pela SIMILARIDADE, nunca pelo comprimento — por isso a escada termina em
    `_completa_repetindo` e não numa fila curta.

    `pool` é ENTRADA PURA: lido uma vez, nunca reescrito. Medido antes de
    cortar, junto com os oito parâmetros que atravessam — é o que fez desta
    divisão um recorte e não um redesenho.
    """
```

```
# (linha 4241)
    # ⚠️ COM RESERVA, e cortar aqui era jogar fora o material da promoção.
    #
    # `pool` chegou com `_com_reserva(b.limit)` candidatos — 40 para 20 vagas,
    # pedidos pelo `_spaced` logo acima. Cortar para `b.limit` AGORA faz
    # `_so_as_famosas` (34 linhas abaixo) escolher as melhores 20 de 20, não de
    # 40: uma famosa que `_spaced` empurrou para a posição 25 nunca é
    # considerada.
    #
    # E `_spaced` empurra POR CONSTRUÇÃO — ele intercala por artista, então a
    # segunda famosa de um artista já representado vai para a cauda.
    #
    # ⚠️ TRÊS DE QUATRO SÍTIOS JÁ PASSAVAM RESERVA, e este era o único fora:
    #
    #     quente       `_so_as_famosas(espacado, …, _com_reserva(b.limit))`
    #     publicação   `fila._publica_as_famosas`, reserva nos dois argumentos
    #     ordenação    `ordenacao.ordena_a_fila`, reserva e devolve sem truncar
    #     FRIO         aqui, `[:b.limit]` cru
    #
    # É a quinta recorrência da armadilha que este arquivo declara resolvida:
    # uma regra corrigida num retorno e esquecida no outro.
    #
    # MEDIDO com a distribuição real de um pool vivo (15 famosas, 25 fundas):
    # entrada de 20 serve 7 famosas; entrada de 40 serve 15.
    #
    # ⚠️ NÃO CORTA AQUI, e isso é o contrato que `ordenacao.ordena_a_fila` já
    # declara: *"devolve sem truncar; quem chama corta em `limit`"*. O corte
    # final vive em `queue_builder`, DEPOIS do filtro de `exclude` — assim a
    # folga é comida pelo filtro e não pela fila.
    #
    # Prende: `test_a_reserva_chega_na_promocao.py`.
```

```
# (linha 4273)
    # ⚠️ SÓ MÚSICA FAMOSA OCUPA VAGA — e até aqui o veredito só PONTUAVA.
    #
    # A regra do produto não tem exceção: *"esse app só pode retornar música
    # famosa, que todos conhecem; do banco só retorna as famosas que tem, se
    # tiver, e o resto completa do YouTube, mas só famosa"*.
    #
    # O que existia era peso, não porta: `_fame_score_of` soma
    # `_PESO_DO_VEREDITO` (0,5) ao score e deixa audiência e POSIÇÃO no pool
    # disputarem a vaga. Uma `funda` com muitos ouvintes ganhava de uma
    # `famosa` sem número — e "sem número" é o caso comum justamente no
    # cânone não anglófono, onde o Last.fm não cataloga a grafia do upload.
    #
    # MEDIDO no pool de `forro`, sem gastar cota nenhuma:
    #
    #     famosas GUARDADAS no banco   21
    #     famosas SERVIDAS na fila      6
    #
    # Quinze vagas foram para faixa funda enquanto quinze famosas estavam
    # paradas no banco. `git log -S` prova que um filtro por veredito nunca
    # existiu neste arquivo: as quatro leituras de `"famosa"` pontuam, contam
    # ou logam — nenhuma remove faixa.
    #
    # ⚠️ ABSTENÇÃO NÃO É REPROVAÇÃO, e esta é a linha que impede o filtro de
    # virar um apagador de cena. Uma faixa sem veredito ("não sei") NÃO é
    # removida aqui: ela perde a PREFERÊNCIA para quem tem `famosa`, e só
    # ocupa vaga quando as famosas não enchem o lote. Filtrar `!= "famosa"`
    # apagaria enka, qawwali e fado inteiros no dia em que o juiz ficar mudo —
    # o defeito que `_pelo_reconhecimento` já registra ter custado 20 de 27
    # linhas do forró.
    #
    # ⚠️ E A FILA PODE SAIR CURTA, por decisão explícita do fundador: *"fila
    # curta vinda do banco de dados é aceitável, melhor que música
    # desconhecida, daí o YouTube preenche o resto se tiver quota"*. Quem
    # preenche é `quem_completa` logo abaixo — COLHEITA quando há cota,
    # O_QUE_TEM quando não há.
```

```
# (linha 4311)
    # ⚠️ CONTA SOBRE AS QUE VÃO TOCAR, não sobre a reserva.
    #
    # `servidas` agora carrega folga (ver o bloco de `_drop_unheard` acima), e
    # `quem_completa` logo abaixo compara este número com `b.limit` para
    # decidir se vale esperar a colheita. Contar as 40 responderia "já tenho
    # famosas de sobra" quando a fila de 20 não tem — e o degrau que existe
    # para buscar as que faltam nunca rodaria.
```

```
# (linha 4319)
    # ⚠️ A DECISÃO CORRE NOS DOIS RETORNOS, o completamento só num.
    #
    # `completar_do_indice` diz se ESTE caminho tem o degrau do índice — o
    # caminho frio acabou de rodar o fan-out e não tem. Mas a pergunta "faltam
    # famosas, vale esperar a colheita?" vale para os dois, e este arquivo já
    # registra quatro bugs de uma regra corrigida num retorno e esquecida no
    # outro.
```

```
# (linha 4327)
        # ⚠️ COMPLETAR COM FAIXA FUNDA É PIOR QUE ESPERAR A COLHEITA, e a
        # diferença dura: o que entra aqui vai para o pool GUARDADO e volta a
        # cada refil. Se ainda há busca no dia, as vagas ficam para a colheita,
        # que traz música que alguém reconhece. Ver `quem_completa`.
        #
        # ⚠️ SÓ QUE A FILA NUNCA SAI CURTA POR ISSO. Sem cota — ou num `/play`,
        # que tem 2,5s e não pode esperar — completa-se com o melhor que há.
        # "escassez nunca é problema neste app": ele entrega 20 para qualquer
        # pedido.
```

```
# (linha 4341)
            # A COLHEITA É AGENDADA — e ela serve a PRÓXIMA visita, não esta.
            #
            # ⚠️ E A FILA DE AGORA CONTINUA SENDO PREENCHIDA. Pular o
            # completamento aqui devolvia 11 de 20 e deixava o ouvinte com uma
            # fila curta esperando por algo que só chega depois: "escassez
            # nunca é problema neste app". O que a colheita muda é o que a
            # PRÓXIMA fila terá para oferecer.
```

```
# (linha 4364)
    # ⚠️ E SE AINDA FALTA, BUSCA-SE MAIS — o degrau que faltava na cadeia.
    #
    # A REGRA DO FUNDADOR: "se algo foi filtrado em algum lugar precisa pegar
    # mais até chegar ao resultado... se foi da colheita busca mais da
    # colheita". Ate aqui a cadeia era banco -> indice -> REPETIR: nada voltava
    # ao YouTube depois que os filtros cortaram, mesmo com cota na mao.
    #
    # A ORDEM E A QUE ELE DESCREVEU, e ja era a do codigo ate este ponto:
    #
    #     1. BANCO      o pool guardado (`_do_pool_guardado`), zero cota
    #     2. LAST.FM    os nomes da cena (`tag_top_artists`), cacheado 7 dias
    #     3. BANCO      o catalogo desses nomes (`_completa_do_indice`), grátis
    #     4. YOUTUBE    <- ESTE DEGRAU, e so o que os tres acima nao cobriram
    #
    # ⚠️ UMA RODADA SO, e o teto e a diferenca entre corrigir e esgotar. Uma
    # busca custa 100 unidades de um balde de ~100 CHAMADAS/dia do produto
    # INTEIRO; um laco sem teto transforma uma fila curta de um ouvinte na
    # ausencia de musica para todos ate meia-noite. `_MAX_SEED_SET` ja limita
    # cada rodada a 4 sementes, entao o pior caso desta linha e +4 buscas.
    #
    # ⚠️ E O `try_spend` DE `search_youtube` E A REDE REAL: com a reserva no
    # fim ele recusa sozinho e esta chamada vira um no-op. Nao ha caminho em
    # que este degrau gaste a cota que um usuario esperando precisaria.
```

```
# (linha 4399)
            # PELAS MESMAS REGRAS, e nao anexadas no fim. Sem isto as faixas
            # novas entram DEPOIS do rodizio por artista e a fila vira o
            # catalogo do primeiro nome — o mesmo defeito que
            # `_completa_do_indice` ja documenta ter tido.
```

```
# (linha 4414)
    # A PREFERÊNCIA CEDE ANTES DA FILA CURTA — ver `_completa_repetindo`.
    #
    # O histórico é relido aqui em vez de atravessar a assinatura: esta função
    # já recebe `user_sub`, a leitura é uma consulta projetada de ~1 RRU, e ela
    # só acontece quando a fila REALMENTE saiu curta — o caso raro. Passar mais
    # um parâmetro por uma função que o plano acabou de reduzir de 15 para 6
    # argumentos seria pagar em toda chamada por algo que quase nunca é usado.
    #
    # ⚠️ O UNIVERSO É O POOL GRAVADO, e não `b.pool`.
    #
    # `b.pool` é o que sobrou DESTA requisição, já sem tudo que o histórico
    # excluiu. Usá-lo como fonte de repetição é circular: na 7ª volta ele chega
    # com 3 faixas, exatamente as que já não bastavam. Medido: `todas=3 -> 3`.
    #
    # O pool gravado tem o universo inteiro e não encolhe: medido em `forro`,
    # 181 guardadas / 45 julgadas ruins = 136 boas, constantes, enquanto a fila
    # caía para 6. A música nunca deixou de existir — só estava proibida.
```


---

## `docs/as-musicas-certas.md` (arquivado em 2026-11-21)

O diário de sessão de 2026-11-01. O que ainda vale está em
`decisoes-medidas.md §11` e no FAÇA/NÃO FAÇA do `CLAUDE.md`.

```
# As músicas certas — o estado aberto (2026-11-01)

A regra do fundador, que governa tudo neste documento:

> *"as 20 músicas famosas precisam sempre ser retornadas, o mais similar
> possível"*

E **famosa é a MÚSICA que todo mundo conhece**, nunca "artista famoso". O maior
sucesso de um desconhecido não é famoso; a 10ª do Queen também não.

⚠️ **ESTE ARQUIVO É O ESTADO ABERTO, NÃO A EVIDÊNCIA.** Os números medidos
vivem em `docs/decisoes-medidas.md` (1.922 linhas) — §1 fama, §4 pool/escrita,
§5 a fila, §6 Last.fm e cenas. Aqui fica só o que ainda não está resolvido e
por onde continuar. Duplicar número é como ele diverge.

---

## A pergunta tem DUAS metades, e só uma está resolvida

### Metade 1 — "sempre voltam 20": FECHADA

Medido offline nas três formas de esgotamento (sem cena vizinha; cena existe
mas o banco não a tem; vizinha existe mas o banco não a tem): a fila voltava
com **11 de 20**. A escada terminava em `return servidas` e o terceiro degrau
prometido no plano nunca havia sido construído.

A escada hoje, em ordem:

```
1. famosas do próprio pedido
2. índice                              _completa_do_indice
3. busca extra (se há cota)            _from_fanout
4. cena vizinha → cena do artista → O MERCADO    <- degrau novo
5. repetir o mais antigo               _completa_repetindo
```

O degrau 4 vive em `home/discovery/similaridade.py`:

| função | o que faz |
|---|---|
| `completa_a_fila` | a porta de entrada; o ramo das cenas vizinhas vive DENTRO dela, via `cena_vizinha.cenas_parecidas` (o modelo propõe, o Last.fm confirma) |
| `_do_estilo_do_artista` | `artist_top_tag` deriva a cena do ARTISTA pedido |
| `_do_que_o_mercado_conhece` | `stations_for(country)` — regionais, depois universais |

São só **três** funções no módulo. Não existe `_da_cena_vizinha` como função de
topo — uma versão anterior deste documento a citava, e era ponteiro morto.

**Zero cota e zero modelo nos três.** O caso que motivou o degrau do artista:
Kash Doll → rap → 13 famosas no banco; Cartola → samba → 60; Saxon → heavy
metal → 50. As vizinhas partem do PEDIDO, e para um nome pouco catalogado
devolvem outros nomes igualmente desconhecidos — nenhum caminho derivava a
cena dela.

⚠️ **COMPLETA, NUNCA SUBSTITUI.** Com a fila **vazia**, encher do mercado
responde outra coisa inteira: o ouvinte pediu *joik* e recebe a prateleira do
país dele, anunciada como "algo parecido". A guarda é literal:

```python
if not servidas:
    return servidas
```

"As 20 sempre" governa **degradar uma fila que existe**, não inventar uma do
nada. Sem nada do pedido, vazio é a resposta honesta e a colheita da próxima
visita conserta. Preso por `tests/home/test_o_ultimo_degrau.py`
(`TestCompletaNuncaSubstitui`) — mutação mata 2 testes.

⚠️ **E `country` VIAJA NOS DOIS RETORNOS de `build_radio_batch`.** Passar só num
deles fazia o caminho QUENTE (quase toda requisição) cair na prateleira
universal: um ouvinte no Brasil recebia pop global em vez de samba. Foi a
**quinta** ocorrência de "consertei uma saída e esqueci a irmã" neste arquivo;
`tests/home/test_as_duas_saidas.py` prende as quatro repetições por AST.

### Metade 2 — "as 20 são as CERTAS": ABERTA

Esta é a linha de trabalho a retomar.

A métrica que quase sempre falha é o **cânone** — *"um fã diria que é a melhor
lista?"*. As outras passam e enganam:

> `fama = 1.0` com `canone = 0.0` é o estado NORMAL de uma estação ruim. O
> filtro de fama pergunta "é hit do próprio artista?", então o maior sucesso de
> um desconhecido passa igual ao de Bob Marley.

⚠️ **NUNCA RELATE A FRAÇÃO SOZINHA.** `canone 0.33` não diz de quantos, quais,
nem quem faltou. Diga os NOMES: *"4 dos 12 do topo; faltam Dominguinhos e
Falamansa"*.

---

## A causa varia por cena — por isso o funil existe

```bash
# a ferramenta (de dentro de hearqa-ai/)
cd hearqa-ai
# ⚠️ NÃO EXISTE MAIS AWS. O banco é local (ver docs/o-algoritmo-sem-nuvem.md):
export HEARQA_LOCAL_STORE=~/.hearqa/local.db
export $(grep -E "^YOUTUBE_API_KEY=|^LASTFM_API_KEY=|^GROQ_API_KEY=|^AI_PROVIDER=" .env | xargs)
uv run python scripts/why_station.py --funil samba --tecnico

# o relatório do fundador: o atalho vive na RAIZ do monorepo, não em hearqa-ai/
#   /hea-estacao "rock classico"      <- como comando, o jeito normal
#   ../.claude/bin/hea-estacao "rock classico"
```

`stdout` é o relatório para o fundador; `stderr` (com `--tecnico`) é o funil por
degrau. Uma execução, dois canais: `2>/dev/null` deixa só o relatório,
`>/dev/null` só o técnico.

| o funil mostra | causa | onde agir |
|---|---|---|
| cânone alto no **índice**, baixo no **pool** | ESCRITA | `station_pool.save` |
| alto no **pool**, baixo na **fila** | SELEÇÃO | `_quem_toca_hoje` / `_spaced` |
| baixo já no **índice** | **DESCOBERTA** | nenhum ajuste de seleção resolve |

Medido: **reggae 1/12 já no índice** (descoberta); **samba 12/12 no índice com
5 fora do pool** (escrita).

⚠️ **Três correções de ordenação já foram revertidas** por mexerem na SELEÇÃO
com o defeito na ESCRITA. Rode o funil antes de propor conserto.

⚠️ **`entraram == sairam` no sorteio é alarme**: o pool tem candidatos de menos
e a estação serve quase a mesma fila sempre. Nenhuma métrica de qualidade vê
isso.

⚠️ **Leia os títulos.** Nenhuma métrica vê "Ivete Sangalo numa estação de
forró" — `genre_share` julga o ARTISTA, não a faixa.

---

## O passivo que não volta

O reparo de chaves rodou em produção: **2.360 chaves reescritas**, **1.325
nomes crus restaurados**. Mas **1.956 linhas perderam o nome de vez** — o
`refresh_sweep` já havia levado o último candidato que o carregava. A
hemorragia parou (o campo cru agora é gravado verbatim, e o portão da colheita
pergunta `performs_track` antes de cunhar chave degenerada); aquelas 1.956 não
voltam.

---

## O teto que governa tudo

`search.list` = **100 CHAMADAS/dia para o produto inteiro**. Uma cena fria
custa até `_MAX_SEED_SET` buscas (leia a constante, não este número). Não
existe tier pago: o único caminho para mais cota é uma auditoria de compliance
que o Google revisa no ritmo dele.

- **100% da chave de DEV, 80% da de produção** — os últimos 20% em produção são
  de quem está esperando.
- `--funil` e `--probe` **gastam**; `--stats`, `--compare` e `--content` leem
  log e custam **zero**.
- Por padrão use a chave de dev: `export $(grep -E "^YOUTUBE_API_KEY=" .env | xargs)`

⚠️ **Nenhum cron de colheita, nenhum pré-aquecimento, nenhum piso de
audiência.** Invariante 6 do `CLAUDE.md`. Toda busca de usuário já colhe;
escolher o que encher é escolher a dedo, e o mundo tem milhões de pedidos.

---

## Por onde continuar

1. **Ler o log de produção primeiro** (custo zero): `--stats` e `--content`
   dizem quais sementes o tráfego real repetiu e o que a fila entregou. O
   `--compare` só enxerga código publicado.
2. **Rodar o funil numa cena de cada tipo** — uma com defeito de descoberta
   (reggae) e uma de escrita (samba) — e classificar antes de mexer.
3. **Se for descoberta**, o alvo é a cobertura do índice, não a ordenação.
4. **Se for seleção**, relatar SEMPRE as duas: cânone servido (por nome) e
   variação entre dois cliques. Fama e variedade brigam pelo mesmo mecanismo —
   proteger duas bandas do sorteio levou classic rock de 51% para 10%.

## Estado do código em 2026-11-01

`main`, árvore limpa, `acf46dc6`, 0/0 com o remoto. Suíte **1.672 verdes** em
~37s (`uv run pytest tests/ -q -m "not live and not lento"` — repita sempre o
`not live`, porque `-m` na linha de comando SUBSTITUI o do `addopts`).

    radio.py 4.240 | ordenacao.py 1.183 | fila.py 453 | similaridade.py 324

---

## O banco frio NÃO é defeito de descoberta (medido 2026-11-01)

Com a AWS cancelada e o banco vazio, a primeira estação de `samba` devolveu **3
de 20, todas a mesma música**, gastando **1 busca** com 100 de cota livre. Isso
lê como quatro defeitos e eu persegui o errado primeiro — concluí que
`named_seeds._vale_comprar` estava podando as sementes. **Não estava.**

    banco VAZIO      build_seed_set 6,68s  -> 4 sementes | gap 0,42s -> 4 buscas
    2a vez (quente)  build_seed_set 2,36s  -> 4 sementes
    3a vez           build_seed_set 1,63s  -> 4 sementes

A causa é o **prazo**: `QUEUE_DEADLINE_S` = 2,5s, e num banco frio a montagem
das sementes sozinha leva 6,68s — o `wait_for` corta antes do fan-out. Com o
cache do Last.fm no banco, o gap-seeding devolve **4 buscas em 4 artistas
diferentes** (Alcione, Cartola, Jorge Ben, Arlindo Cruz).

⚠️ **ENTÃO NUNCA CONCLUA DE UMA CENA FRIA MEDIDA UMA VEZ SÓ.** Num banco novo
toda cena parece DESCOBERTA (índice em zero) e a primeira fila parece
SUPRIMENTO. Peça a mesma cena uma segunda vez antes de classificar.

Preso por `tests/home/test_o_banco_frio_nao_e_defeito.py`.

---

## O ÍNDICE É DESEQUILIBRADO, e é isso que faz a fila repetir (2026-11-01)

A prioridade do fundador: *"preciso que todas as faixas alcancem sucesso"*.
Medido, com o banco local aquecido por 3 visitas a `samba`:

```
Cartola            25        Adoniran Barbosa    1
Alcione             6        Clara Nunes         1
Mart'nália          4        Arlindo Cruz        1
Beth Carvalho       2        Seu Jorge           0
Martinho Da Vila    2        Novos Baianos       0
Jorge Ben           2        TOTAL              44
```

A fila que sai disso é **6 Cartola + 6 Trio Mocoto + 4 Mart'nália = 16 de 20**,
com 15 nomes canônicos ausentes. O teto por artista (6) está funcionando — ele
é o único motivo de não serem 20 Cartola.

⚠️ **O DEFEITO NÃO É DE ESCRITA NEM DE SELEÇÃO.** O funil dizia ARMAZENAMENTO
("temos as músicas e a estação recusa guardar") e isso estava ERRADO: Seu Jorge
e Novos Baianos têm **ZERO** músicas no índice. O pool não pode recusar o que
não existe. O relatório mandava consertar `station_pool.save`, onde não havia
nada para consertar — corrigido, ver abaixo.

### O que o funil passou a distinguir

```
não está no ÍNDICE       -> DESCOBERTA   (falta buscar)
no índice, fora do POOL  -> ARMAZENAMENTO (`station_pool.save` recusou)
no pool, fora da FILA    -> ESCOLHA      (o sorteio deixou de fora)
```

A versão anterior tinha só os dois últimos, e jogava o primeiro grupo dentro de
ARMAZENAMENTO. Agora a DESCOBERTA é testada PRIMEIRO, porque nenhum ajuste de
escrita ou de escolha cria uma música que não foi buscada.

### A busca FUNCIONA — eu medi errado antes

Registrando para não ser re-investigado: eu reportei que
`find_all('Adoniran Barbosa Trem das Onze')` gastava 1 cota e devolvia **0
faixas**. Falso. `find_all` devolve uma **tupla** `(vencedor, alternativas)`, e
eu lia `.tracks` de uma tupla — que não existe, e dava 0. O log da mesma
chamada já dizia `achou=True winner='Trem Das Onze'`.

### O caminho para "todas as faixas"

O índice enche ~1 artista por visita (medido: `Martinho Da Vila` 1 → 2 numa
corrida de 3 buscas). Com `_MAX_SEED_SET = 4` e 100 buscas/dia, encher 20 nomes
canônicos de UMA cena custa ~5 visitas — e o produto atende qualquer cena do
mundo.

⚠️ **ISTO NÃO SE RESOLVE PRÉ-AQUECENDO** (invariante 6: nenhum cron de
colheita).

### ⚠️ E A MINHA PROPOSTA ERA OVERFIT — RETIRADA

Eu propus "mandar as 4 buscas para nomes AUSENTES em vez de aprofundar quem já
tem 25". Fui conferir antes de implementar, e **já é o que acontece**:

```
Jorge Ben Take It Easy My Brother Charles   índice tem 2
Seu Jorge Amiga da Minha Mulher             índice tem 0
Casuarina Disritmia                         índice tem 0
Beth Carvalho Vou Festejar                  índice tem 2
```

Nenhuma das quatro foi para Cartola (25). `seeds_from_gap` recebe só o que o
banco NÃO cobre e usa `per_artist=1` numa cena — o docstring dele já diz:
*"pegar os primeiros de um só gastaria as vagas todas aprofundando quem já está
no lote"*.

**E o Cartola 25 não vem de busca: vem de COLHEITA.** O banco tem 5 canais
colhidos, e `TRACKS_PER_HARVEST = 22` — um canal rende ~22 faixas por **2
unidades de 10.000**. O desequilíbrio é o efeito esperado da ferramenta barata
funcionando: quem tem canal próprio e organizado ganha profundidade; quem não
tem, depende de busca a 1 cota por alvo.

Então o que eu chamaria de defeito é, medido, **o desenho operando como
documentado**. Mudar a prioridade da busca não consertaria nada — ela já está
certa — e teria introduzido um número novo para um problema que não existe.

### O que a medição REALMENTE recomenda

Um fato que o teto não cobre: `MAX_POR_ARTISTA_GENERO = 6` impede 20 Cartola,
mas **não impede 3 artistas × 6 = 18 de 20**. A fila medida foi Cartola 6 +
Trio Mocoto 6 + Mart'nália 4 = 16, com 15 nomes canônicos ausentes.

A pergunta honesta para o fundador não é sobre a busca — é sobre a FILA:

> **quantos ARTISTAS DISTINTOS uma estação de cena deve ter?**

Não existe constante para isso hoje. `CATALOGUE_MAX_SHARE` (0,4 → 8 vagas) e
`MAX_POR_ARTISTA_GENERO` (6) limitam o quanto UM enche; nenhum dos dois exige um
PISO de variedade. Um piso de artistas distintos seria um mecanismo (não uma
lista de nomes), mediria o que o fundador pediu ("um fã diria que é a melhor
lista?"), e é a única mudança que a medição de hoje sustenta.

⚠️ **E ELE BRIGA COM A FAMA**, que o `station-quality-gate` registra: proteger
duas bandas do sorteio levou classic rock de 51% para 10% de variedade. Então
exige medir AS DUAS — cânone servido por nome e variação entre dois cliques —
antes e depois.

---

## PISO NÃO É O MELHOR JEITO — o app já recusou pisos DUAS vezes (2026-11-01)

Eu propus "um piso de artistas distintos na fila". Fui ao registro antes de
implementar, e o app **já tentou piso e mediu que é pior que o defeito**:

**§4.1 — o piso de TAMANHO foi pior que o defeito.** Um piso de 30 faixas
descartava 6 de 16 pools vivos, e era armadilha permanente (uma semente que
rende 21 nunca chega a 30, então as 21 guardadas nunca podiam ser lidas). E a
prova de que tamanho era a pergunta errada nos dois sentidos:
`rock classics|us` passava com **37 faixas e 6 artistas** (24 deles Red Hot
Chili Peppers) — menos estação que os 21/13 do sertanejo que ele rejeitava.

**§5.13 — o piso de lixo RECRIOU o bug da variedade.** Uma estação de sertanejo
voltou 8 faixas / 3 artistas / 6× Luan Santana. Foi consertada, e **quebrada de
novo por um piso de score** dois commits depois: o score cai com a posição,
então o piso descartava a CAUDA — e *a cauda é onde estavam os outros
artistas*. Medido: 5 de 8 Luan Santana.

⚠️ **A LIÇÃO É ESTRUTURAL: todo piso corta a cauda, e a cauda é a variedade.**
Um piso de artistas distintos faria o mesmo — recusaria a escrita de uma cena
magra inteira em vez de deixá-la crescer.

### O que o app usa em vez de piso, e está certo

Uma guarda **RELATIVA**, em `station_pool.save`: *"uma captura não pode deixar o
pool com MENOS artistas distintos do que ele já tinha"*. Ela não exige um
número — exige não piorar. Funciona para `qawwali` com 3 artistas e para
`classic rock` com 128.

### ⚠️ O DEFEITO REAL, e não é o que eu propus consertar

O pool está SAUDÁVEL e a fila não:

```
pool guardado        29 faixas / 15 artistas
após dedupe música   25 faixas / 12 artistas
após sorteio         25 faixas / 12 artistas     <- as guardas preservam variedade
fila servida         20 faixas /  7-10 artistas  <- 9x, 9x, 6x Cartola em 3 corridas
```

Por AST, `_do_pool_guardado` — o caminho que serve **46% das estações** — não
chama NENHUMA das sete guardas de variedade:

```
_uma_musica_por_artista  nao chama      artista_cheio    nao chama
_uma_vaga_por_musica     nao chama      _cap_por_artista nao chama
_quem_toca_hoje          nao chama      _spaced          nao chama
admit                    nao chama
```

Elas rodam só em `_ordered` (linhas 3799 e 4030), o caminho das FONTES. E
`per_artist_cap = ceil(limit/6) = 4` é calculado e passado — mas só `admit` o
lê, e `admit` não roda aqui.

⚠️ **É A QUARTA OCORRÊNCIA DA MESMA ARMADILHA**, e o próprio `radio.py` já
escreve na linha 2672: *"TERCEIRA VEZ desta armadilha neste arquivo — toda
regra que decide o CONTEÚDO da fila precisa correr nos dois retornos"*.

### A recomendação, então

**Não** um piso novo. Fazer o teto que JÁ EXISTE correr no caminho do pool —
nenhuma constante nova, nenhum número a calibrar, e é a correção que o próprio
arquivo prescreve para esta família.

⚠️ **E MEDIR AS DUAS**: cânone servido por nome e variação entre dois cliques.
O `station-quality-gate` registra que proteger duas bandas do sorteio levou
classic rock de 51% para 10% de variedade — um teto aplicado no caminho quente
pode cobrar esse preço, e ele tem de aparecer antes de virar permanente.

---

## ⚠️ BANCO VAZIO TEM DE FUNCIONAR — e NÃO funciona (2026-11-01)

Correção do fundador, e ela derruba a minha recomendação anterior:

> *"quando te falei sobre faixas era sobre banco vazio, precisa ter sucesso
> assim como banco cheio, mas você me falou que tem que encher o banco, o que
> não faz o menor sentido"*

**Ele está certo.** O primeiro pedido de qualquer usuário tem banco vazio para
aquela cena. Se só funciona depois de "encher", o produto está quebrado para
**todo pedido novo** — que é a maioria dos pedidos, sempre. "Encher o banco"
não é conserto: é a descrição do defeito.

### Medido, cena `forro`, banco 100% vazio

```
chave de DEV (cota ESGOTADA)   fila 0 de 20, gastou 8 buscas, 39s
chave de PROD (cota ok)        fila 5 de 20, 173s
```

E as cinco faixas que saíram:

```
1. DJ JM da Igreja      LUIZ GONZAGA - PAGODE RUSSO, VERSÃO BH (DJ...)
2. DJ HS PÂNICO X ALE   🎭 Eletro Funk Luiz Gonzaga - Pagode Russo
3. DJ Iuri Teixeira     Eletrofunk #2023 - Pagode Russo
4. DJ JM DA IGREJINHA   Luiz Gonzaga | Pagode Russo (Versão BH) DJ...
5. Luiz Gonzaga & DJ    FUNK TIKTOK - ONTEM SONHEI QUE ESTAVA EM...
```

**Cinco de vinte, e as cinco são funk/eletro — nenhuma é forró.**

### Onde o defeito NÃO está

Investiguei degrau por degrau, e três suspeitos estão inocentes:

| degrau | estado |
|---|---|
| sementes | **certas** — Luiz Gonzaga, Falamansa, Calcinha Preta, Clara Nunes |
| busca crua do YouTube | **certa** — 8 resultados, `luizgonzagaVEVO` e `- Topic` entre eles |
| `find_all` (com filtros) | **certa** — vencedor é `luizgonzagaVEVO`, "Áudio Oficial" |

Então o funk entrou **DEPOIS** de `find_all` eleger o vencedor correto. O
defeito está entre a busca e a fila, não na descoberta.

### Dois achados de infraestrutura no caminho

⚠️ **O CONTADOR DE COTA MENTE.** Ele dizia "91 restantes" e o Google
respondia **429 `rateLimitExceeded`** para a mesma chave. O
`youtube_budget` já avisa por escrito que a linha do DynamoDB é *"nossa
contabilidade, não o medidor do Google"* — mas o pipeline decide gastar com base
nela, então ele acha que tem orçamento quando não tem, e queima 8 buscas para
devolver fila ZERO.

⚠️ **`is_quota_tripped()` fica `True` e nada no relatório diz isso.** Com a
cota estourada a busca devolve vazio em silêncio — e vazio se parece com
"quebrado", "não existe" e "o filtro rejeitou". Foi exatamente o que me levou a
diagnosticar "falta encher o banco".

### O que isso muda no `/hea-faixas`

O comando pergunta ao NOSSO contador, então herda a mentira. Ele precisa
perguntar ao Google — uma chamada de 1 unidade do balde de 10.000 responde se a
chave está viva. Enquanto não perguntar, o relatório pode dizer "cota 91" com a
cota esgotada, que é o pior estado possível: medir e dar nota sobre o nada.

---

## Por que o cânone não enche repetindo a cena (2026-11-02)

Medido com a chave de PRODUÇÃO (a de dev deu `rateLimitExceeded`; o contador é
por chave, `_grant_id()` no SK, e isso é por desenho — ver o incidente de
2026-08-07 anotado em `youtube_budget`).

Uma rodada de `samba` gastou **1 busca** e trouxe **zero** dos 9 nomes
faltantes. Investigado degrau por degrau, e **o sistema está correto**:

```
Jorge Ben    Take It Easy...   rank=0
Casuarina    Disritmia         rank=0
Jorge Aragão Eu e Você         rank=0
Arlindo Cruz Será que é amor   rank=1
```

O gap compra os **rank 0-1** de cada artista — a ordenação por fama funciona.

⚠️ **E EU DIAGNOSTIQUEI ERRADO ANTES DE CONFERIR.** Chamei `coverage.measure`
direto, vi "Cartola rank 14-24 primeiro" e conclui que a ordenação estava
quebrada. Estava olhando a entrada **não ordenada** — o `sorted` do
`seeds_from_gap` roda depois. A lição é a de sempre: medir o degrau, não o
vizinho dele.

### O limite é ARITMÉTICO, não um defeito

```
rank 0  Adoniran  Trem das Onze     NO ÍNDICE  ✓
rank 1  Adoniran  Saudosa Maloca    falta      ← o que o cânone quer
rank 2  Adoniran  Prova de Carinho  NO ÍNDICE  ✓
```

A rotação leva **1 alvo por artista** (variedade) e **4 artistas por rodada**
(`_MAX_SEED_SET`). Adoniran é o 6º da fila: só é alcançado quando os 5 antes
dele já têm o rank 0 no índice.

### ⚠️ SUBIR `_MAX_SEED_SET` NÃO É OVERFIT — mas também não resolve

O fundador perguntou se há risco de overfit. Testado nas quatro FORMAS de cena,
não só em samba:

| forma | artistas | rodadas com teto 4 | com teto 8 |
|---|---|---|---|
| MAGRA (`qawwali`) | 3 | 1 | **1** (igual) |
| média (`forró`) | 8 | 2 | 1 |
| FUNDA (`samba`) | 12 | 3 | 2 |
| PLANA (`rock`) | 20 | 5 | 3 |

Ajuda cena média e grande, é **inerte** em cena magra — então não é ajuste
para um caso. Mas a conta do custo desfaz o ganho:

```
teto   estações-frias/dia   buscas p/ encher uma cena de 12
 4           25                        12
 6           16                        12
 8           12                        16
```

⚠️ **O TOTAL DE BUSCAS É O MESMO.** Subir o teto não economiza cota — ele a
CONCENTRA em menos visitas, e paga com estações frias por dia para a base
inteira. Com 100/dia, ir de 25 para 12 estações frias é metade do alcance do
produto para encher o cânone de uma cena uma visita mais cedo.

E o comentário de `_MAX_SEED_SET` registra que ele **já foi 8 e foi baixado**,
com a razão escrita: 4 buscas × 25 candidatos = 100 por lote, "far more than a
15-track batch needs". A premissa segue válida para ENCHER A FILA (20 de 20,
medido) — ela nunca foi sobre o cânone.

### A recomendação

**Não mexer no teto.** O cânone enche com USO, que é o desenho: cada ouvinte
que pede samba paga 4 buscas e o catálogo melhora para todos. A invariante 6
existe para não escolher a dedo o que encher, e o mundo tem milhões de pedidos.

O que vale medir, se um dia houver tráfego real: **quantas visitas distintas
uma cena recebe por semana**. Se for ≥3, o cânone enche sozinho e não há
problema a resolver. Se for 1, o teto é a conversa certa — e aí com dado de
tráfego, não com uma cena medida à mão.

```
