# Pendências — motor de música

O que está **feito**, o que está **aberto**, e o que foi **deliberadamente não
feito** (com a razão, para não voltar sozinho).

---

## Duas premissas que valem para tudo aqui

**1. Tudo acontece na requisição do usuário. Não existe batch.**
A primeira música toca em segundos (`/play`, `no_spend=True`, prazo de 2,5s) e a
fila se completa enquanto ela toca (`/v1/home/radio`, até 6 rodadas do cliente,
~15s cada). Qualquer desenho que adie trabalho para uma agenda está fora — e
uma execução já inventou exatamente isso, defendendo com uma cadência que não
existia em lugar nenhum.

**2. O app não está em produção, e isso limita o que pode ser medido.**
O índice contém só o que os testes escreveram; latências saem de um laptop.
Números assim descrevem o AMBIENTE, não o produto. Vale como evidência o que é
**estrutural** — verificável lendo o código e verdadeiro em qualquer máquina.

---

## O objetivo

Três coisas que precisam ser **sempre** alcançadas, em qualquer busca:

1. **Artistas e músicas famosas** — não o lado B
2. **Coisa nova** — o banco sempre cresce; ele nunca é suficiente sozinho
3. **Randomicidade** — dois cliques em "rock clássico" têm de diferir

E a regra do gasto: *"o banco NUNCA é suficiente para uma busca, sempre queremos
processar mais conteúdo — a exceção é quando a cota diária do YouTube acabou."*

---

## Feito

| passo | o que mudou |
|---|---|
| A/1-5 | limpeza; `_harvest_one` → `harvest_and_bank` (destravou o `channelId`) |
| B/6-8 | `Source`/`Yield`: toda fonte contribui catálogo, não só a busca paga |
| C/9-11 | `Target`, `coverage.measure`, `plan_for` — o gap vira aritmética |
| C/12 | **`plan_for` decide** — substituiu `enough`; o pool serve **e** o banco cresce |
| C/13 | **colheita dirigida pelo plano** — `plan.harvests`, no refil, nunca no `/play` |
| C/14 | buscas perseguem alvos **nomeados** (`"Dire Straits Sultans of Swing"`) |
| C/15 | **rotação por ouvinte** — dois cliques diferem, derivada de `(user_sub, seed, dia)` |
| — | **o artista de verdade** — `shared/artist_of_upload.py`; o `subtitle` era o nome do canal |

### As decisões que custaram mais para acertar

**Colher é a descoberta barata; buscar é a cara.** `search.list` são 100
CHAMADAS/dia para o produto inteiro; `playlistItems` são 10.000 unidades que a
busca nunca toca. Então quando o pool já serve o pedido, `plan_for` devolve
`searches=0, harvests=1`: o banco cresce sem gastar o recurso escasso. O piso
de descoberta é sobre DESCOBERTA, não sobre busca.

**`max_tracks` da colheita caiu de 50 para 5.** `performs_track` é uma chamada
de modelo por faixa (`harvest.py`), então o custo escala com esse número —
cinquenta em série não cabem numa rodada de refil em ambiente nenhum, e a
colheita era iniciada e abandonada (cota gasta, zero linhas). Cinco cabe, e o
cliente faz até 6 rodadas por música.

**Nunca envolver a colheita em `wait_for`.** `harvest_and_bank` grava tudo no
fim; um timeout descarta o trabalho inteiro. O controle limita o trabalho ANTES
de começar.

**O `subtitle` é o nome do CANAL, e três regras o liam como artista.** Fama
(procura a tabela do próprio artista), variedade (conta artistas distintos) e a
rotação entre eles. `ClaraNunes` e `BezerraDaSilva` não são reconhecidos por
nada; `Indie Records` e `Cleo Costa` nem são artistas. Separar por maiúscula é
uma regra que só meio funciona — conserta `ClaraNunes` e não `claradobrasil`
nem `tony713elo`, ambos no mesmo pool. `shared/artist_of_upload.py` pergunta ao
modelo. ⚠️ NÃO use `canonical_artist` para limpar o título antes: ele responde
"quem é famoso por este título" e devolveu *Jorge Aragão* para uma gravação do
Exaltasamba.

**O prazo do cliente separou-se em dois.** `REQUEST_TIMEOUT_MS` (15s) existe
para conexão pendurada; montar a playlist é trabalho real e longo com ninguém
esperando. `PLAYLIST_TIMEOUT_MS` (60s) só para `fetchRadio`. Um prazo curto ali
não entregava a fila mais tarde — o `catch` em `refillRadio` DESCARTAVA o lote
inteiro.

---

## Aberto

### 1. Covers no lugar do original

Com o artista resolvido, o que sobra fora da tabela de fama são covers REAIS:
Céline Dion cantando *Beautiful Boy*, Black Stone Cherry cantando ELO. O nome
está certo; a música não é do repertório deles.

Isso agora é **ordenável** — `_fame_score_of` encontra a tabela do artista e o
cover pontua baixo — mas não foi medido se a estação de fato os empurra para o
fim da fila.

### 2. Tags não-anglófonas mal povoadas

`80년대 록` existe como tag no Last.fm — então a escada nunca chega ao LLM — e
devolve artistas americanos genéricos. Pré-existente, verificado isolando
`artists_for_genre`. Enka, fado e samba passam bem.

### 3. `_seeds_do_gap` mede o gap duas vezes

O passo 14 chama `targets_for` + `coverage.measure` na rota de gênero, e
`_from_banked_names` já leu as mesmas tabelas do Last.fm logo antes. Não é
incorreto (o cache absorve), mas é a mesma pergunta feita duas vezes.

---

## Deliberadamente NÃO feito

- **Agenda / varredura de colheita** — rejeitada pelo plano por medição (colhia
  `1kilo`, `8d bollywood gaana`, artistas que ninguém pediu) e reinventada por
  engano numa execução. Revertida em `ad3a5006`.
- **Colher no `/play`** — o caminho da primeira música tem 2,5s; colher é uma
  chamada de modelo por faixa. Os canais são coletados lá (grátis) e colhidos
  no refil.
- **Piso de ouvintes** — rejeitado 3×. Rejeita Amália Rodrigues e aceita lixo.
- **Desligar `verify_attribution`** para ganhar tempo — é o portão que barrou
  bandas cover se passando por originais, e o índice não tem TTL.
- **Fundir `by_artist` com `coverage.measure`** — parecem a mesma leitura e não
  são: presença vs. presença **do que importa**.

---

## Catracas que protegem isto

- `test_module_layering.py` — L0 não importa L2
- `test_one_rule_per_question.py` — uma regra por pergunta
- `test_named_seeds.py` / `test_rotation.py` — nenhum gênero, artista, idioma ou
  país dentro do mecanismo
- `test_radio_seeds.py::TestTheStationPoolRefreshActuallyRuns` — um pool quente
  **nunca** paga busca
- `test_radio_cached_only.py` — o caminho barato não expande sementes e ainda
  assim contribui
