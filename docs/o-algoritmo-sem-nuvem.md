# O algoritmo sem nuvem — a arquitetura local (2026-11-01)

O pedido que isto atende:

> *"nao tenho mais aws, cancelei, eu gostaria de continuar no app de musicas,
> mas ter toda infra na nuvem e testar por frontend é muito burocratico, eu
> quero uma arquitetura local enxuta desenvolver e testar as musicas [...] o
> importante pra mim primeiro é o algoritmo funcionar, nao frontend ou api"*

E o fato que decide o resto: **os dados se foram.** O banco de 729k itens era da
conta cancelada.

---

## A medição que escolheu a arquitetura

Medido ANTES de escrever uma linha — é isto que fez a mudança ser pequena:

| o que se mediu | resultado |
|---|---|
| módulos de `home/` que importam `boto3` direto | **NENHUM** |
| módulos que passam por `shared/dynamodb.py` | 34 |
| verbos do DynamoDB usados | `get_item`, `query_by_pk_with_sk_prefix`, `put_item`, `update_item`, `delete_item` |
| `scan` | **ZERO** |
| GSI / `IndexName` | **ZERO** |
| a suíte com a AWS inalcançável | **1.668 de 1.672 passavam já** |

Cinco verbos, chave de partição mais prefixo, nenhuma varredura, nenhum índice
secundário. Isso não é um banco distribuído — é um **dicionário ordenado**.

E as 4 que falhavam (`category`, `ocr`, `summary`) **já falhavam antes** de
qualquer mudança minha: conferido com `git stash`. Nenhuma é do caminho de
música.

---

## As três peças

### 1. O banco: SQLite num arquivo

`src/hearqa_ai/shared/local_store/` — ~600 linhas, incluindo o porquê de cada
decisão.

Liga-se por **variável de ambiente com o CAMINHO** do arquivo:

```bash
export HEARQA_LOCAL_STORE=~/.hearqa/local.db
```

⚠️ **É um caminho, não um booleano**, de propósito: um `LOCAL_STORE=1`
obrigaria o código a inventar onde o arquivo mora. O caminho explícito também
deixa ter bancos por experimento (`samba.db`, `vazio.db`) e comparar.

⚠️ **Sem a variável, é a AWS** — a catraca que protege produção. Se o enxerto
valesse por omissão, um deploy gravaria num SQLite do container, que morre com
ele. Preso por `test_o_banco_local.py::TestADesligaELigaPeloAmbiente`.

### 2. O modelo: Anthropic direto, sem Bedrock

Bedrock é AWS. O `pydantic-ai` é agnóstico de provedor, então isto foi **uma
cláusula** em `shared/agents.py::_build_model` — não uma reescrita:

```bash
export AI_PROVIDER=anthropic     # já havia `bedrock` e `groq`
export ANTHROPIC_API_KEY=...     # `anthropic_api_key` já existia em config.py
```

### 3. Os provedores: nada a fazer

YouTube, Last.fm e Jamendo são **HTTP com chave**, nunca foram AWS. Continuam
iguais, inclusive o teto de **100 buscas/dia para o produto inteiro**.

---

## Onde o enxerto entra, e por que ali

**`_table()`**, em `shared/dynamodb.py`. Eu não escolhi o lugar — o
`tests/conftest.py` já o havia encontrado, com o raciocínio registrado:

> *"33 modules do `from hearqa_ai.shared.dynamodb import put_items`, which binds
> the function into their OWN namespace at import time, so patching the source
> module changes nothing they call. `_table()` is the single object every read
> AND write must go through, it is looked up at call time, and it cannot be
> bypassed by an import style."*

⚠️ **E HÁ UM SEGUNDO PONTO, que eu quase não vi.** `get_items` usa
`batch_get_item` DIRETO no recurso, sem passar por `_table()`. Remendar só a
tabela deixaria essa função falando com uma AWS que não existe — e como seus
chamadores (caches de veredito) **falham abertos**, o sintoma seria lentidão e
cache frio, nunca um erro. Por isso `_resource()` também é interceptado.

O objeto devolvido **fala o protocolo do boto3** (`KeyConditionExpression`,
`ExpressionAttributeNames`, `ProjectionExpression`, `LastEvaluatedKey`,
`batch_writer()`), então os 34 módulos e o `shared/dynamodb.py` seguem
intocados: o código de produção continua sendo o código de produção.

---

## O bug que eu quase entreguei: TTL

Medido: **nenhum leitor de `home/` confere `ttl`** — zero ocorrências de
`get("ttl")`. Todos confiam na EVICÇÃO do DynamoDB para o cache expirar.

Num SQLite ingênuo nada expira. O cache do Last.fm, o do oEmbed e o do pool de
estação responderiam com dado velho **para sempre**, e os caminhos que economizam
cota se comportariam diferente de produção. O sintoma apareceria meses depois
como *"a estação nunca atualiza"*, a vinte passos da causa.

A linha vencida é filtrada na leitura e apagada preguiçosamente — a semântica
que o DynamoDB promete. Preso por `TestOTtlEvicta`, e a mutação mata.

---

## O que NÃO entendo, eu LEVANTO

A gramática suportada foi **medida no código**, não imaginada:

```
SET a = :x, b = :y          (inclusive montada dinamicamente pelo song_store)
ADD #contador :n [SET ...]  (o orçamento do YouTube)
attribute_exists / attribute_not_exists / campo = :v / AND / OR
```

Qualquer coisa fora disso levanta `LocalStoreUnsupported` **com o texto
recebido**. Um remendo que ignorasse o desconhecido faria a escrita
DESAPARECER sem erro — e o sintoma seria "a estação está ruim".

---

## Uma guarda de segurança foi afrouxada, e está provado que sobrevive

`conftest._no_production_writes` existe por causa de um incidente real: uma
faixa falsa (`yt-99 / Real Artist - Real Song`) foi servida na estação de jazz
VIVA, para ouvintes reais.

Para testar o banco local eu precisei abrir uma exceção nela. Uma exceção numa
guarda de segurança é dívida, então as duas metades estão presas por teste
(`test_a_guarda_de_producao_sobrevive.py`):

| estado | comportamento |
|---|---|
| com `HEARQA_LOCAL_STORE` | escreve (é um arquivo, não a nuvem) |
| **sem a variável** | **BLOQUEIA os quatro verbos mutantes, como sempre** |

⚠️ **A decisão é na hora da CHAMADA, não no setup da fixture.** A guarda é
`autouse` e roda antes da fixture que aponta o banco; decidir cedo fazia as 23
escritas do teste falharem como se fossem para a nuvem. Medido — foi exatamente
o que aconteceu.

**Mutação: 5 testes mortos** ao abrir a guarda incondicionalmente.

---

## ⚠️ O banco está VAZIO, e isso muda como ler toda medição

A tabela de causas do funil separa ESCRITA de SELEÇÃO de DESCOBERTA comparando
índice → pool → fila. **Com o índice em zero, os três degraus dão zero**, e a
leitura *"baixo já no índice → DESCOBERTA"* fica verdadeira e inútil: não é
defeito do código, é um banco novo.

As medições de `decisoes-medidas.md §11` — **reggae 1/12**, **samba 12/12 com 5
fora do pool** — eram daquele banco e **não se reproduzem aqui**. Elas seguem
válidas como história do defeito, não como estado atual.

O jeito de sair do zero é o do produto: **toda busca de usuário colhe**
(invariante 5). Enche-se pedindo estações, nunca com um colhedor — invariante 6
proíbe cron de colheita e pré-aquecimento. Por isso o script abaixo **não tem**
comando de colheita.

---

## Como usar

```bash
cd hearqa-ai
export HEARQA_LOCAL_STORE=~/.hearqa/local.db
export AI_PROVIDER=anthropic
export $(grep -E "^YOUTUBE_API_KEY=|^LASTFM_API_KEY=|^ANTHROPIC_API_KEY=" .env | xargs)

uv run python scripts/banco_local.py            # o que o banco tem (zero cota)
uv run python scripts/banco_local.py --estacao samba   # ⚠️ GASTA COTA
uv run python scripts/banco_local.py --zerar    # apaga o arquivo
```

`--estacao` chama `build_radio_batch` — **a mesma função que a rota chama**. A
rota só valida JWT e plano antes disso, então o que roda ali é o produto, sem
HTTP, sem token e sem frontend.

Inspeção direta, que é a razão de ser um arquivo:

```bash
sqlite3 ~/.hearqa/local.db "SELECT pk, COUNT(*) FROM itens GROUP BY pk"
```

---

## O que ficou de fora, e é honesto dizer

| o que | por quê |
|---|---|
| `why_station.py --stats` / `--compare` / `--content` | leem **CloudWatch** e fazem `scan` com boto3 próprio. Morreram com a AWS. |
| `--funil` | **vive** — só precisa de DynamoDB e provedores. Os dois degraus (índice, pool) foram verificados contra o banco local. |
| as 4 falhas de `category`/`ocr`/`summary` | **pré-existentes**, conferidas com `git stash`. Nenhuma é do caminho de música. |
| S3, Cognito, Polly, Bedrock streaming, auth BFF | AWS, e nenhum participa do algoritmo de música. Não foram tocados. |

⚠️ **O laço `--probe --accept` / `--compare` precisa de revisão**: a base de
comparação pressupunha tráfego de produção, e não há produção. Ainda não mexi
nisso — é a próxima decisão, não um esquecimento.

---

## Estado

```
suíte: 1.701 verdes (1.668 de antes + 33 novos), as mesmas 4 falhas pré-existentes
mutação: 4 mortes no banco local (TTL, ADD, OR, GLOB) + 5 na guarda de produção
```

Arquivos novos:

```
src/hearqa_ai/shared/local_store/__init__.py       o porquê
src/hearqa_ai/shared/local_store/sqlite_table.py   o motor
scripts/banco_local.py                             ligar, olhar, zerar
tests/shared/test_o_banco_local.py                 26 testes do contrato
tests/shared/test_a_guarda_de_producao_sobrevive.py 7 testes da guarda
```

Tocados (cirurgicamente):

```
src/hearqa_ai/shared/dynamodb.py   o enxerto em `_table()` e `_resource()`
src/hearqa_ai/shared/agents.py     a cláusula `anthropic`
tests/conftest.py                  a exceção na guarda, decidida na chamada
```
