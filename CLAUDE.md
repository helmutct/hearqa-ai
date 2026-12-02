# HearQA AI — o motor de música, e o ciclo para trabalhar nele

Python 3.13 / FastAPI, rodando **local** (a AWS foi cancelada em 2026-11-01; o
banco é um arquivo SQLite em `HEARQA_LOCAL_STORE`). Este documento é a ÚNICA
entrada: o objetivo, o ciclo, o que fazer e o que não fazer, e onde está cada
coisa. Cabe num prompt junto com `docs/mapa/caixas.csv` e um rastro.

## O objetivo

**20 músicas famosas, o mais parecidas possível com o pedido.** Famosa é a
MÚSICA que todo mundo conhece — nunca "artista famoso": o maior sucesso de um
desconhecido não é famoso, e a 10ª do Queen também não. Vale para qualquer
pedido do mundo, em qualquer língua.

## O CICLO

```
1. PEDIDO    o fundador nomeia a estação e a música errada — ou roda
             .claude/bin/hea-estacao "semente"   (sem semente: o estado, zero cota)
2. RASTRO    lê a trilha da música errada → o id da CAIXA que a deixou passar
3. CAIXA     abre docs/mapa/caixas.csv na linha dessa caixa:
             o que decide · quando roda · sintoma · funcoes · medidas
4. FUNÇÃO    abre SÓ a função da coluna `funcoes`. Mede a afirmação do
             mecanismo com dado real ANTES de mudar
5. CONSERTO  escrita antes de leitura · nada que decida vira régua ·
             o rastro nunca decide (observa)
6. PROVA     teste do fio · scripts/mutar.py na função (e UM mutante à mão) ·
             suíte idêntica · rastro de novo · não-destruição em 3 mercados
7. REGISTRO  a medição vai para docs/decisoes-medidas.md e a coluna `medidas`
             do CSV — NÃO para um comentário de 40 linhas, NÃO para a memória
8. REVISÃO   nada chega ao fundador sem o bloco; a proposta passa por
             scripts/revisa.py (vermelho = não mostra)
9. LEITURA   o fundador lê os títulos. Ele julga; o rastro localizou.

passos 1-3 = skill `hea-analisar`   ·   passos 4-8 = skill `hea-consertar`
```

## FAÇA / NÃO FAÇA

**Objetivo**
- Famosa é a música, relativa ao catálogo do próprio artista: o nº 0 de um artista pouco escutado e o nº 0 de um global marcam igual. A medição está em `decisoes-medidas §1`.
- Qualquer pedido do mundo. Uma regra que só vale para uma cena é overfit.

- Analisar e consertar são respostas SEPARADAS: quem analisa não propõe conserto na mesma resposta. Foi assim que a varredura chegou ao fundador.
- A IRMÃ: antes de mudar uma função, quem mais responde a mesma pergunta? Nomear, ou escrever "não há". Três reversões vieram daí.
- Banco raso é ESTADO, não defeito: ele cresce das buscas dos ouvintes. Não se enche — mede-se o mecanismo rodando nele.

**Régua — NÃO**
- NÃO: lista de músicas ou cenas, piso de ouvintes/views/qualquer contagem, baseline, piso de ruído, nota, número-alvo, cena de calibração. Rejeitado quatro vezes: todo piso vira filtro de idioma (Amália 30.239 ouvintes, Nusrat 29.620) — `test_as_invariantes_do_motor.py`.
- Fração só com denominador E nomes: "4 dos 12 do topo; faltam Dominguinhos e Falamansa". `canone 0.33` é rumor.
- Todo piso corta a cauda, e a cauda é a variedade. A guarda que ficou é RELATIVA: uma escrita não deixa o pool com menos artistas do que tinha.

**Escrita × leitura**
- A escrita (`escrita no banco` no CSV) decide o estoque de TODOS; a leitura decide esta visita. Defeito na escrita nunca se conserta na seleção — três correções de ordenação já foram revertidas.
- Nível 2 não se mede em banco vazio: cena fria na 1ª visita passa só pelas caixas sólidas do desenho; lixo ali é caixa que não rodou. `test_o_banco_frio_nao_e_defeito.py`, `docs/os-niveis-do-banco.md`.
- O pool é cross-user e sem TTL: nunca grave um pool com o histórico de UM ouvinte excluído.

**Abstenção**
- "Não sei" fica no MEIO; "sei que não está" vai para o fim. O estado ausente nunca pontua menos que o pior estado conhecido (C418: conhecer deixava a faixa pior que desconhecer).
- Rebaixar, nunca apagar; promover, nunca punir (`_so_as_famosas`). O lote inteiro reprovado é jogado fora — `test_tudo_reprovado_nao_e_servido.py`.

**Identidade**
- O canal não é o artista; o título do YouTube não é o nome da música. Sobrescrever um nome já gravado exige apoio do catálogo (`performs_track`); manter não exige nada — só 19 de 45 atribuições de um pool real são corroboradas, e `Falamansa` está entre as 26. Dobre a chave de um lado só; a grafia do catálogo vence a digitada (forró × forro).

**O modelo (LLM)**
- O LLM é parte do mecanismo, não enfeite: **19 perguntas** passam por `tier1_agent`/`judge_agent` em `shared/agents.py`. Antes de decidir fama, gênero, artista ou cover, veja de quem é a pergunta: `scripts/perguntas.py <tema>`.
- **Contagem não é fama, e não se cita contagem para falar de fama** — nem para criticá-la: repetir o número é como ele volta a decidir. Quem responde é `shared/reconhecimento.py`; a medição está em `decisoes-medidas §4.11` (`test_a_revisao_pega.py`). **Em dúvida sobre uma música, verifique FORA do app** — uma busca responde o que nenhuma contagem interna responde, e custa zero cota.
- **`AI_PROVIDER=gemini`** (Vertex, `GOOGLE_PROJECT_ID`, auth por `gcloud auth application-default login`). Groq saiu: falhava a saída estruturada sob carga. Cada provedor nomeia o SEU model id em `agents._model_id` — um ternário binário fez o ramo `anthropic` nascer 404 (`test_agents.py`).
- Falha de modelo NUNCA cai para outro fornecedor sozinho: trocar é decisão de quem lê. Os call sites falham ABERTO ("nada a relatar"), `ai_provider_unavailable` é `warning`, e **toda ferramenta declara se o modelo respondeu** — um juiz que não rodou lê igual a um que aprovou, e foi assim que uma estação errada foi chamada de boa (`§4.14`).
- **A FRONTEIRA: o modelo responde SIGNIFICADO, o código responde IDENTIDADE — e o código garante que o modelo foi perguntado.** Trocar o modelo por regra de texto perde na SEGUNDA LÍNGUA, sempre: mesma composição 3/7 × 7/7; "é música?" cega em 2 de 8 idiomas; lotear o juiz de gravação mata 23 de 152 reais contra 1. O código ganha onde a pergunta é "são o mesmo registro": a chave, `clean_title` (2.400 entradas, 6 escritas, zero fusões falsas). Nunca ponha regra de texto NA FRENTE do modelo: um filtro de palavra compartilhada cegava `川の流れのように` × `Kawa no Nagare no You ni`.

**AWS: não existe**
- A conta foi cancelada em 2026-11-01. O banco é SQLite local por PADRÃO (`~/.hearqa/local.db`; `HEARQA_LOCAL_STORE` troca o caminho), via `shared/dynamodb`. A nuvem exige pedido escrito: `HEARQA_STORE_BACKEND=aws`. Até 2026-12 era o contrário — a ausência da variável significava DynamoDB, e o sintoma era 500 de credencial em qualquer rota com persistência. `home/` não importa `boto3` — `test_o_motor_nao_depende_de_aws.py`. Módulos fora do motor ainda citam a nuvem morta; nada disso volta ao caminho da música.

**Colheita e cota**
- Toda busca de usuário colhe; não existe "falta de catálogo". NUNCA cron, NUNCA pré-aquecimento: escolher o que encher é escolher a dedo.
- **PROCURAR é caro e escasso; ENUMERAR o que já se conhece é quase grátis.** Procurar (`search.list`) = 100 chamadas/dia para o produto INTEIRO. Enumerar um canal (`playlistItems`+`videos.list`) sai de outro balde, de 10.000, e paga **29× menos** (`§3.2`). Conte chamadas, não assuma; imprima a cota antes e depois. **Busca a zero NÃO é motivo para parar: sobram 10.000 unidades para enumerar.**
- **Mas enumerar só alcança canal que a requisição já trouxe** (medido: 160 dos 177 canais do banco nunca foram colhidos), e o custo que importa não é a cota: **cada canal colhido é uma ESCRITA** — colher canal já no pool sobe faixas sem subir artistas, e a guarda de variedade recusa a escrita inteira. Nunca recuse testar por cota curta: declare a prova parcial, porque busca sem orçamento devolve vazio em silêncio.

**Medição**
- Meça o PRODUTO, não um probe: `/play` → `/radio` → refis com as duas paradas. O rastro já faz isso.
- Meça o recurso, não um proxy; antes/depois com dado real, em 3 mercados (um não-anglófono). Fama e variedade disputam o mesmo mecanismo: relate as DUAS — melhora de uma às custas da outra é troca, e se declara.

**Teste**
- Âncora por AST (`tests/ast_helpers.py`), nunca por texto: o nome aparece no comentário antes de aparecer no código.
- `scripts/mutar.py` em toda função tocada — e confira UM mutante à mão: ele já reportou "morreu" para remoção que deixava a suíte verde.
- Teste o fio, não só a função; a asserção tem de poder ficar vermelha; sem regex em asserção; um fixture que não discrimina é um teste que não mede.
- Antes de mexer em regra de fila: `test_as_formas_de_cena.py` (magra, funda, plana, ancorada — 0,07s). `-m` na linha de comando SUBSTITUI o do `addopts`: repita sempre `not live`.

**Documentação**
- Cite por conteúdo, nunca por linha. Teste citado tem de existir (`test_os_ponteiros_do_claude_md.py`).
- Medição → `decisoes-medidas.md` + coluna `medidas`; regra → este arquivo; memória só o que não cabe nos dois. O CSV é o que se lê; o `radio.py` abre na função que ele aponta.

## Onde está

| pergunta | onde |
|---|---|
| o caminho da estação, caixa por caixa | `docs/mapa/caixas.csv` (para o fundador: `docs/mapa/index.html`, gerado por `scripts/gera_mapa.py`) |
| o rastro de uma estação | `.claude/bin/hea-estacao "semente"` → as 4 perguntas do fundador numa tela (famosa · duplicação · onde deu o erro · estraga outras buscas); `--tecnico` a trilha por id, `--so-primeira`, `--estado`, `--json` |
| a ficha de uma caixa e o alcance | `scripts/ficha.py <ID>` — decide, quando, sintoma, funções, e QUEM depende delas |
| o que o produto sabe PERGUNTAR | `scripts/perguntas.py <tema>` — as 19 perguntas ao modelo, geradas do código |
| a revisão da minha proposta | `scripts/revisa.py <arquivo>` — id de caixa, régua, aquecimento, seção vazia |
| o instrumento no código | `home/discovery/funil.py` — `passo(funil, "<caixa>", antes, depois)`; `None` em produção |
| o registro de medições | `docs/decisoes-medidas.md` (9 seções por tema + §10, o que saiu daqui) |
| as invariantes, presas | `tests/home/test_as_invariantes_do_motor.py` |
| o mapa não apodrece | `tests/docs/test_o_mapa_bate_com_o_codigo.py` (mmd ↔ CSV ↔ `passo`, contagem por sítio) |
| o rastro não muda a fila | `tests/home/discovery/test_o_funil_nao_muda_a_fila.py` |
| a arquitetura local e a escada do banco | `docs/o-algoritmo-sem-nuvem.md`, `docs/os-niveis-do-banco.md` |
| os caps que decidem a playlist | `discovery/policy.py` (`test_os_caps_estao_presos.py`) |

## Comandos

```bash
uv run pytest tests/home/test_x.py -q                 # um arquivo: ~4s
uv run pytest tests/ -q -m "not live and not lento"   # a suíte: ~40s
uv run ruff check src/ tests/
uv run python scripts/mutar.py <arquivo> <funcao> <teste>
export $(grep -E "^(YOUTUBE_API_KEY|LASTFM_API_KEY|GROQ_API_KEY|AI_PROVIDER)=" .env | xargs)   # o banco local já é o padrão
.claude/bin/hea-estacao "forró"                       # da raiz do monorepo; sem semente = estado
```
