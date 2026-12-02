# Os níveis de banco × cota, e como testar um por um (2026-11-01)

O pedido que isto atende:

> *"a gente nunca pode ter falhas, entenda todos os níveis de banco e como
> corretamente testar um por 1 e por onde começar, se um nível de estado de
> banco e quota não funcionar o outro não vai"*

A observação do fundador é a chave do documento: **os níveis são ENCADEADOS**.
Não é uma matriz de casos independentes — é uma escada, e um degrau só existe
porque o anterior escreveu.

---

## A dependência, verificada no código

`station_pool.load` só acha linha se uma visita anterior chamou
`station_pool.save`. Então:

```
nível 0 (vazio)        nenhum pool, nenhum índice
      ↓ a 1ª visita ESCREVE (save)
nível 1 (índice raso)  índice tem algo, pool ainda não serve
      ↓ a 2ª visita lê o índice, completa, e ESCREVE pool
nível 2 (pool quente)  station_pool.load acerta
      ↓ 21 dias
nível 3 (pool velho)   refresh_sweep revalida
```

⚠️ **TESTAR FORA DE ORDEM GASTA COTA PROVANDO NADA.** Medir o nível 2 num
banco vazio mede o nível 0 — e foi exatamente o erro que custou um diagnóstico
errado nesta sessão (acusei `named_seeds._vale_comprar` de podar sementes; a
medição refutou).

---

## As três dimensões independentes

O código distingue estes estados, e não outros:

| dimensão | valores | onde se decide |
|---|---|---|
| **caminho** | `/play` (`no_spend=True`) · refil (pode gastar) | `queue_builder` passa a flag |
| **banco** | `cold` · `topping_up` · `index_rich` | `plan.plan_for` → `reason` |
| **cota** | livre · abaixo da reserva (20) · esgotada | `youtube_budget` |

3 × 3 × 3 = 27 combinações, mas **a maioria é impossível ou irrelevante**. As
que decidem o produto são as nove abaixo.

---

## ⚠️ O ACHADO QUE MUDA O NÍVEL 0

Medido com banco vazio, semente `samba`:

```
prazo da primeira música:  2,5s   (QUEUE_DEADLINE_S)
build_seed_set:            4,44s  -> 4 sementes
_seeds_do_gap:             0,52s  -> 4 buscas PLANEJADAS, cobertura=0
TOTAL:                     4,97s
```

**O plano pede 4 buscas e NENHUMA acontece.** Duas razões independentes, e as
duas precisam ser ditas:

1. **O prazo.** `asyncio.wait_for` cancela em 2,5s; o planejamento sozinho leva
   4,97s. A busca estava no fim da fila.
2. **`no_spend=True`.** No `/play` a busca é **proibida por design** — o
   módulo diz: *"the listener is waiting on their FIRST track and must not wait
   on 4-8 provider calls"*. O gasto é do refil.

Então a 1ª estação de uma cena nova é curta **por projeto**, e melhora na 2ª
porque o **cache do Last.fm** ficou gravado (368 linhas, custo ZERO de cota) —
não porque as buscas aconteceram.

⚠️ **Eu afirmei antes que "o banco frio se cura sozinho" e isso estava
INCOMPLETO.** Cura-se a latência (4,44s → 1,63s), não o gasto. Quem gasta é o
refil, e isso ainda não foi medido ponta a ponta.

---

## A escada de teste, em ordem

Cada degrau tem um **critério de passagem** e um **custo**. Não suba antes de o
anterior passar.

### Degrau 0 — a aritmética, sem banco e sem rede · custo ZERO

```bash
uv run pytest tests/home/test_o_plano_da_cota.py -q -m "not live and not lento"
```

29 testes sobre `plan.plan_for`, que é **puro**. Responde: *"dado este estado
de banco e de cota, quantas buscas o plano pede?"* — nas três faixas (`cold`,
`topping_up`, `index_rich`), com a reserva e com a cota esgotada.

**Passa quando:** monotonicidade vale (cobrir mais nunca compra mais busca) e a
cota nunca é furada.

⚠️ **ISTO NÃO PROVA QUE A BUSCA ACONTECE** — só que o plano é coerente. É o
degrau mais barato e o único que pode rodar mil vezes por dia.

### Degrau 1 — o nome existe em todo ramo · custo ZERO

```bash
uv run pytest tests/home/test_o_nome_sempre_existe.py tests/home/test_o_modulo_nao_e_sombreado.py -q -m "not live and not lento"
```

Análise de FLUXO por AST. Pega `UnboundLocalError` nos ramos que nenhum teste
percorre — e **três defeitos desta família apareceram em um dia**, todos no
caminho quente, todos invisíveis a 1.800 testes verdes.

**Passa quando:** nenhum nome é lido sem ligação garantida em 8 módulos.

### Degrau 2 — banco local VAZIO, sem cota · custo ZERO

```bash
export HEARQA_LOCAL_STORE=~/.hearqa/nivel2.db   # arquivo NOVO
uv run python scripts/banco_local.py --info      # deve dizer VAZIO
```

**Passa quando:** o `--info` avisa que está vazio e explica que toda cena vai
parecer DESCOBERTA. Um banco vazio que não se declara é o que produz
diagnóstico errado.

### Degrau 3 — a 1ª visita, com cota · custo ~1-4 BUSCAS

```bash
uv run python scripts/banco_local.py --estacao <cena>
```

**Passa quando:** a fila volta com ALGO (pode ser curta — ver o achado acima), e
o banco **cresce**: `--info` tem de mostrar `HOME#LASTFM`, `HOME#SONG` e
`HOME#STATION` onde antes não havia nada.

⚠️ **O critério é o BANCO CRESCER, não a fila ter 20.** Com `no_spend` e o
prazo de 2,5s, 20 na 1ª visita não é a promessa.

### Degrau 4 — a 2ª visita na MESMA cena · custo 0-4 buscas

```bash
uv run python scripts/banco_local.py --estacao <a mesma cena>
```

**Passa quando:** a fila chega a 20 **e** o tempo cai (medido em samba: 4,44s →
1,63s). Se a 2ª visita não melhora, o problema é de ESCRITA — a 1ª não gravou.

### Degrau 5 — o funil classifica · custo 1-4 buscas

```bash
uv run python scripts/why_station.py --funil <cena> --tecnico
```

**Passa quando:** o relatório sai SEM `ERRO`/`não deu para medir`, e o funil
nomeia os três degraus (índice → pool → fila). Só agora a tabela de causas
(ESCRITA / SELEÇÃO / DESCOBERTA) significa algo.

### Degrau 6 — cota esgotada · custo ZERO (é o fim do dia)

**Passa quando:** `--funil` **RECUSA** dar nota e diz `COTA ESGOTADA`. Uma nota
produzida sem busca é uma nota sobre prova incompleta — e o script já sabe
disso.

---

## Por onde começar, concretamente

**Degraus 0, 1 e 2, hoje, agora.** Custam zero cota, rodam em segundos, e os
três defeitos reais de hoje (o `fame` sombreado no caminho quente desde
setembro, o `alvos_pedidos` solto, a aridade do `_seeds_do_gap`) seriam pegos
por eles.

Só depois o degrau 3 — e numa cena **de cada tipo**, nunca na mesma duas vezes
seguidas, porque a 2ª visita mede outro nível.

---

## O que ainda NÃO está provado

Sendo explícito, para não virar promessa:

| afirmação | estado |
|---|---|
| o plano pede o número certo em cada faixa | **provado** (degrau 0, 29 testes) |
| nenhum nome solto nos 8 módulos | **provado** (degrau 1) |
| a 1ª visita grava e a 2ª melhora | **medido uma vez**, em samba |
| **o refil de fundo gasta de verdade** | **MEDIDO** — sim: 1 busca no vazio, 4 no morno (ver o fim deste doc) |
| `index_rich` acontece numa cena real | ⚠️ **NÃO MEDIDO** (banco local tem 92 músicas) |

O `index_rich` ainda precisa de banco cheio — que só se consegue pedindo a
mesma cena várias vezes, porque **não há cron de colheita** (invariante 6).

⚠️ E A MEDIÇÃO DO REFIL ABRIU UMA PERGUNTA MAIOR QUE A QUE ELA FECHOU: a fila
boa custa **69 segundos**. Ver o fim deste documento.

---

## MEDIDO: o refil gasta — mas leva 69-196s (2026-11-01)

A pergunta aberta deste documento (*"o refil de fundo gasta de verdade?"*) foi
medida. Resposta: **sim, e o número depende do nível** — o que confirma a
observação do fundador de que um nível não funciona sem o anterior.

```
banco VAZIO   (1a corrida)   196,7s   gastou 1 busca   fila  4
banco MORNO   (2a corrida)    69,2s   gastou 4 buscas  fila 20
```

⚠️ **AS DUAS LINHAS SÃO O MESMO CÓDIGO.** A diferença é só o estado do banco —
e ela muda o gasto por **4x** e o tempo por **3x**.

### Por que a 1ª corrida gasta 1 e a 2ª gasta 4

Chamadas DIRETO, as quatro buscas do gap funcionam e cada uma gasta 1:

```
Cartola Preciso Me Encontrar       gastou=1   6,9s   2 faixas
Alcione Nao Deixe O Samba Morrer   gastou=1   3,2s   2 faixas
Jorge Ben Mas Que Nada             gastou=1   2,9s   2 faixas
Arlindo Cruz Meu Lugar             gastou=1   2,6s   2 faixas
```

Então a busca não está quebrada. Na 1ª corrida o gap-seeding **ainda não tem o
cache do Last.fm** para resolver os alvos, então `b.seeds` chega ao fan-out com
nomes de artista em vez dos 4 alvos nomeados — e a maior parte do tempo (196s)
é o pipeline consultando provedor para construir o que a 2ª corrida já lê do
banco.

### O tempo NÃO é a prioridade — e eu errei ao tratá-lo como problema

`69,2s` no refil, rodando LOCAL. Não há mais nuvem nem prazo de execução: o
processo roda até terminar, e o refil não tem `wait_for`. Então 69s é custo de
desenvolvimento, não defeito de produto.

⚠️ **EU RECOMENDEI PERFILAR ESSES 69s, E ERA A RECOMENDAÇÃO ERRADA.** O
fundador corrigiu: *"minha prioridade é que as faixas de música funcionem"*.
Latência de um processo local não impede faixa nenhuma de chegar — o que
impede é a faixa certa não existir no catálogo.

### O que isto NÃO prova

- Não foi medido com um banco cheio (o índice local tem ~90 músicas), que era o
  estado em que as medições antigas de qualidade foram feitas.

---

## ⚠️ O QUE MUDAR NA INVESTIGAÇÃO: medir FORMA, não cena (2026-11-01)

O defeito de método desta sessão, e ele quase me escapou: **todas as minhas
conclusões vieram de UMA cena** (`samba`). O banco local tem **um** pool
guardado, então era a única medível a custo zero — e eu tratei "funciona em
samba" como "funciona".

A memória do projeto registra o mesmo erro numa sessão anterior:

> *"corrigi a chave do pool usando `lang_for`, medi no Brasil (1 pool),
> declarei consertado. `lang_for` conhece 24 países: na Islândia, na Tailândia
> e em ~170 outros ela devolve `None` e a correção DESLIGAVA."*

### O que isso custou hoje, concretamente

O teto por artista que eu apliquei no caminho do pool passava em samba e
**quebrava o pedido por um nome**: 20 faixas do artista pedido caíam para 4.
`Livro.artista_cheio` já exempta a âncora por escrito — *"capar a âncora
responderia 'toca Queen' com duas músicas do Queen"* — e eu reproduzi o teto
sem a guarda.

Medido depois da correção:

```
pedido "Cartola" (genre=False)   20 faixas / 7 artistas / maior 14x   <- âncora livre
pedido "samba"   (genre=True)    20 faixas / 10 artistas / maior 6x   <- teto aplica
```

### A regra que passa a valer

**Teste FORMAS de cena, não cenas.** Nomes de gênero são uma lista finita;
formas são estruturais e cobrem o mundo:

| forma | exemplo | o que ela pega |
|---|---|---|
| MAGRA | 3 artistas, 9 faixas (`qawwali`) | regra que exige volume |
| FUNDA | 1 domina 24 de 30 (`classic rock`) | regra que não corta o abuso |
| PLANA | 20 artistas, 1 faixa cada | regra que corta sem motivo |
| **ANCORADA** | pedido por UM nome | regra que trata pedido como cena |

A quarta linha é a que achou o bug, e ela não existia em nenhum teste meu até
agora. Preso por `tests/home/test_o_teto_vale_nos_dois_retornos.py`, classe
`TestAsFORMASDeCenaNaoSoUMA` — custo ZERO de cota, porque as quatro formas são
construídas em memória.

### Por onde continuar

1. **Aplicar a tabela de FORMAS às regras que já existem.** `_spaced`,
   `_quem_toca_hoje`, `_uma_vaga_por_musica` e `station_pool.save` nunca foram
   testados contra a forma ANCORADA nem contra a MAGRA. Custo zero.
2. **Só depois medir uma segunda cena de verdade** (`forró`, `rock clássico`) —
   e aí o custo é de 1-4 buscas por cena, e serve para CONFIRMAR, não para
   descobrir.

⚠️ **A ordem importa:** medir cena nova antes de cobrir as formas gasta cota
para achar o que uma função pura revelaria de graça.

---

## A matriz de FORMAS está de pé (2026-11-01)

`tests/home/test_as_formas_de_cena.py` — **37 testes, 0,07s, custo ZERO de
cota.** Quatro formas × quatro regras, mais as propriedades que valem em todas:

| | `_spaced` | `_quem_toca_hoje` | `_uma_vaga_por_musica` | teto |
|---|---|---|---|---|
| nunca devolve VAZIO | ✅ | ✅ | ✅ | ✅ |
| nunca CRESCE | ✅ | ✅ | ✅ | ✅ |
| cena MAGRA intacta | ✅ | ✅ | ✅ | ✅ |
| cena FUNDA contida | — | — | — | ✅ |
| ANCORADA preservada | ✅ | — | — | ✅ (guarda) |

Mais a guarda de variedade da ESCRITA (relativa, não piso) e o determinismo do
sorteio com semente fixa.

### ⚠️ DUAS ASSERÇÕES MINHAS NÃO MEDIAM NADA, e a mutação provou

**1. O fixture da âncora não discriminava.** Eu afirmava `do_pedido >= 2` com
20 faixas do pedido e **10** vizinhos. Mutei `_spaced` para APAGAR a âncora e o
teste passou. Medido:

```
20 pedido + 10 vizinhos   com_anchor=10   sem_anchor=10   <- nao distingue
20 pedido + 30 vizinhos   com_anchor=10   sem_anchor= 1   <- distingue
```

Com dez vizinhos o rodízio chega a 10 de qualquer jeito. O fixture media uma
coincidência. Corrigido para 30 vizinhos e `== fatia`, e a mutação morre.

**2. `_ANCHOR_SHARE` é um TETO da fatia, não uma garantia.** Eu tinha lido como
"o pedido leva pelo menos metade". É `take = min(len(mine), int(limit *
share))` — o pedido leva ATÉ metade, e se não houver vizinho ele enche o lote.
As duas metades estão presas agora.

⚠️ **A LIÇÃO VALE PARA QUALQUER TESTE DE FORMA: um fixture que não
DISCRIMINA é um teste que não mede.** Antes de confiar numa forma, mute a regra
que ela deveria proteger e exija vermelho.

### Mutação: 4 aplicadas, 4 mortas

```
_quem_toca_hoje -> []                    5 testes mortos
teto vira PISO (corta a cauda)           2 testes mortos  (MAGRA e FUNDA)
_uma_vaga_por_musica -> pool[:1]         2 testes mortos
_spaced ignora anchor                    1 teste morto    (depois do conserto)
```

A segunda é a que importa mais: ela reproduz §4.1 e §5.13 — o piso que corta a
cauda — e agora fica vermelha mecanicamente, em vez de depender de alguém
lembrar de ler o registro.
