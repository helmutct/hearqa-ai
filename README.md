# hearqa-ai

O motor do HearQA: descoberta e ranking de música, intenção, live-AI, voz,
vídeo, OCR, RAG e o BFF de autenticação. Python 3.13 + FastAPI, sob uvicorn.

MIT. Roda **local** — não há deploy nem produção.

```bash
uv sync
uv run pytest tests/ -q -m "not live and not lento"    # ~2300 testes, ~15 s
uv run uvicorn hearqa_ai.main:app --reload
```

## Antes de mexer: quatro coisas que este projeto espera

Não são preferências de estilo. Cada uma existe porque a sua ausência já
causou um defeito aqui.

### 1. Não acrescente dependência sem precisar — e nunca pegue a mais nova

Este projeto é construído e testado em ambientes **offline**, que instalam de
espelhos internos do PyPI. Esses espelhos costumam não ter versão publicada há
menos de ~2 semanas, e **com lockfile uma versão ausente faz o `uv sync`
inteiro falhar**: nada instala, nada roda. O erro não se parece com a causa —
você acrescenta um pacote e o que quebra é a instalação de todos os outros.

Na ordem:

1. **Veja se já existe.** Exemplo real: para ler PDF **não** instale
   biblioteca — o `google-genai` (já no lock) aceita
   `Part.from_bytes(mime_type="application/pdf")`, e ainda faz OCR em
   documento escaneado, que uma biblioteca de extração de texto não faz.
2. Se precisar mesmo, escolha versão com **mais de 45 dias** e fixe com `==`.
   `uv add <pacote>` sem versão pega a mais nova, que é a arriscada.
3. Confira: `python3 scripts/conferir_deps.py` (roda sem rede).

⚠️ **Toda dependência direta é fixada em versão EXATA, com `==`.** O `uv.lock`
já torna o `uv sync` determinístico; o que o `>=` muda é o dia em que alguém
resolve de novo — `uv add <outro-pacote>` sobe dentro do specifier e pode
trazer versão recente demais, desfazendo em silêncio uma escolha medida. Um
teste falha se um `>=` voltar.

### 2. A AWS não existe

A conta foi cancelada em 2026-11-01. Não há Lambda, S3, DynamoDB, SQS nem
Bedrock. O banco é **SQLite local** (`~/.hearqa/local.db`;
`HEARQA_LOCAL_STORE` troca o caminho), atrás de `shared/dynamodb` — que tem
esse nome por história, não por usar DynamoDB. Apagá-lo por causa do nome
quebra a persistência inteira.

Há módulos que ainda importam `boto3` para código morto. Isso é dívida
conhecida, não um convite a reescrever o que depende deles.

### 3. Um teste que não pode ficar vermelho não é um teste

A regra da casa é prova por mutação: depois de mexer numa função, quebre-a de
propósito e confirme que algum teste falha.

```bash
uv run python scripts/mutar.py <arquivo> <funcao> <teste>
```

E confira **um mutante à mão** — a ferramenta já reportou "morreu" para uma
remoção que deixava a suíte verde.

### 4. Nada que decida vira régua numérica

Piso de ouvintes, de views, de qualquer contagem: já foi rejeitado quatro
vezes aqui. Todo piso vira filtro de idioma e corta a cauda, que é a
variedade. A guarda que ficou é **relativa**: uma escrita não deixa o acervo
com menos artistas do que tinha. Está presa em
`tests/home/test_as_invariantes_do_motor.py`.

## Onde as coisas estão

| o que | onde |
|---|---|
| o caminho da música, caixa por caixa | `docs/mapa/caixas.csv` |
| o registro de medições (por que cada decisão é assim) | `docs/decisoes-medidas.md` |
| o que o produto sabe perguntar ao modelo | `scripts/perguntas.py <tema>` |
| contratos publicados para os apps clientes | `contratos/motor.json` |
| o que ficou pendente da saída do backend Java | `src/hearqa_ai/library/router.py` (responde 501) |

## Convenções

- Comentários e documentação em **português**; nomes de código em inglês.
- Comentário explica **por quê**, não o quê — e cita a medição quando existe.
- Mensagem de commit em inglês, uma linha imperativa curta.
