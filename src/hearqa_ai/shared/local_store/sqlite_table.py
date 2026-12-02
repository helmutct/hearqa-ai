"""Um objeto que fala o protocolo da `Table` do boto3, sobre SQLite.

⚠️ FALA O PROTOCOLO DO BOTO3, NÃO UMA API NOVA. É isto que permite o enxerto
sem tocar em `shared/dynamodb.py` nem nos 34 módulos que o chamam: os nomes dos
argumentos (`Key`, `Item`, `KeyConditionExpression`, `ExpressionAttributeNames`,
`ProjectionExpression`, `ScanIndexForward`, `ExclusiveStartKey`,
`ReturnValues`) são os do boto3, porque é o `shared/dynamodb.py` de produção que
os monta.

⚠️ `Decimal`, E NÃO `float`. O boto3 devolve todo número como `Decimal`, e o
código de produção foi escrito contra isso. Um SQLite que devolvesse `float`
funcionaria em quase tudo e divergiria exatamente onde dói — comparar
`Decimal("1") == 1.0` dá certo, mas `json.dumps(Decimal)` levanta, e um
`refreshedAt` que vira `1.7e9` perde precisão. Então números voltam `Decimal`,
como lá.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Onde fica o arquivo do banco. Vale um CAMINHO.
#:
#: ⚠️ É UM CAMINHO, NÃO UM BOOLEANO, de propósito. Um `LOCAL_STORE=1` obrigaria
#: o código a inventar onde o arquivo mora, e um dia dois processos inventariam
#: diferente. O caminho explícito também deixa você ter bancos separados por
#: experimento (`samba.db`, `vazio.db`) e comparar.
ENV_CAMINHO = "HEARQA_LOCAL_STORE"

#: O caminho padrão, usado quando ninguém pediu outro.
#:
#: ⚠️ ISTO INVERTEU A CATRACA, E A DIREÇÃO IMPORTA.
#:
#: Antes: sem a variável, o store falava com o DynamoDB. A ausência significava
#: AWS — uma guarda deliberada, para que um deploy não gravasse num SQLite do
#: contêiner, que morre com ele.
#:
#: A guarda protegia um cenário que não existe mais: a conta da AWS foi
#: cancelada em 2026-11-01 e não há deploy. O que ela produzia, em 2026-12, era
#: o contrário do que prometia: QUALQUER rota com persistência devolvia 500 com
#: `UnrecognizedClientException` até alguém exportar a variável à mão — e o
#: `.env`, onde o `.env.example` manda escrevê-la, não servia (o
#: `pydantic-settings` carrega o `.env` para o objeto de settings, não para
#: `os.environ`).
#:
#: Agora: sem a variável, o banco é LOCAL, no diretório de dados do usuário.
#: Quem quiser outro caminho exporta `HEARQA_LOCAL_STORE`. O DynamoDB deixou de
#: ser alcançável por omissão — e passou a exigir `HEARQA_STORE_BACKEND=aws`,
#: que é a forma honesta de pedir a nuvem num projeto que não a tem.
_PADRAO = "~/.hearqa/local.db"

#: A saída de emergência: `HEARQA_STORE_BACKEND=aws` devolve o store ao
#: DynamoDB. Existe para que a inversão acima seja reversível SEM editar
#: código — não porque exista uma conta para falar com.
ENV_BACKEND = "HEARQA_STORE_BACKEND"


class LocalStoreUnsupported(RuntimeError):
    """A expressão recebida está fora da gramática medida.

    ⚠️ LEVANTA, NUNCA IGNORA. Um remendo que engolisse o que não entende faria
    a escrita desaparecer sem erro — e o sintoma seria "a estação está ruim",
    a 20 passos da causa. O texto da expressão vem na mensagem para que o
    conserto seja ler esta classe e acrescentar o caso.
    """


def local_store_path() -> Path | None:
    """O arquivo do banco, ou `None` quando a AWS é quem responde.

    A ordem é: pedido explícito de AWS → caminho no ambiente → caminho no
    `.env` → o padrão. Só o primeiro devolve `None`.
    """
    if os.environ.get(ENV_BACKEND, "").strip().lower() == "aws":
        return None

    bruto = os.environ.get(ENV_CAMINHO, "").strip()
    if not bruto and ENV_CAMINHO not in os.environ:
        # O `.env` também conta — é onde o `.env.example` manda escrever.
        try:
            from hearqa_ai.config import get_settings

            bruto = (get_settings().hearqa_local_store or "").strip()
        except Exception:
            # Settings indisponível (import circular num teste) não pode virar
            # erro aqui: cai no padrão, que é um caminho válido.
            bruto = ""
    return Path(bruto or _PADRAO).expanduser()


def usando_banco_local() -> bool:
    return local_store_path() is not None


# --- serialização ------------------------------------------------------------
# Uma linha é `(pk, sk, documento JSON)`. O JSON é deliberado: o esquema é de
# fato livre (cada tipo de linha tem seus campos) e um arquivo que você abre no
# `sqlite3` e LÊ vale mais aqui que colunas tipadas.


def _para_json(valor: Any) -> Any:
    if isinstance(valor, Decimal):
        # ⚠️ INTEIRO QUANDO É INTEIRO. `Decimal("1")` virando `1.0` faria
        # `ttl` e `refreshedAt` voltarem como float, e um epoch em float perde
        # segundos nas pontas.
        return int(valor) if valor == valor.to_integral_value() else float(valor)
    if isinstance(valor, (set, frozenset)):
        # O DynamoDB tem tipo conjunto; o JSON não. Marcamos para desfazer na
        # volta, senão um `set` voltaria como `list` e um `.add()` quebraria.
        return {"__set__": sorted(_para_json(v) for v in valor)}
    if isinstance(valor, dict):
        return {k: _para_json(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_para_json(v) for v in valor]
    if isinstance(valor, bytes):
        return {"__bytes__": valor.hex()}
    return valor


def _do_json(valor: Any) -> Any:
    if isinstance(valor, dict):
        if "__set__" in valor and len(valor) == 1:
            return {_do_json(v) for v in valor["__set__"]}
        if "__bytes__" in valor and len(valor) == 1:
            return bytes.fromhex(valor["__bytes__"])
        return {k: _do_json(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_do_json(v) for v in valor]
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return Decimal(valor)
    if isinstance(valor, float):
        # `Decimal(str(x))` e não `Decimal(x)`: o segundo arrasta o lixo binário
        # do float (`Decimal(0.1)` tem 55 dígitos).
        return Decimal(str(valor))
    return valor


# --- a gramática das expressões ----------------------------------------------
# Medida no código, não imaginada. Ver o docstring do pacote.

_SET = re.compile(r"^\s*SET\s+(.*)$", re.IGNORECASE | re.DOTALL)
_ADD = re.compile(r"^\s*ADD\s+(.*?)(?:\s+SET\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_ATRIBUICAO = re.compile(r"^\s*([#\w.]+)\s*=\s*(:\w+)\s*$")
_SOMA = re.compile(r"^\s*([#\w.]+)\s+(:\w+)\s*$")
_EXISTE = re.compile(r"attribute_exists\s*\(\s*([#\w.]+)\s*\)", re.IGNORECASE)
_NAO_EXISTE = re.compile(
    r"attribute_not_exists\s*\(\s*([#\w.]+)\s*\)", re.IGNORECASE
)
_IGUAL = re.compile(r"^\s*([#\w.]+)\s*=\s*(:\w+)\s*$")
_BEGINS_WITH = re.compile(
    r"begins_with\s*\(\s*([#\w.]+)\s*,\s*(:\w+)\s*\)", re.IGNORECASE
)


def _resolve(nome: str, nomes: dict[str, str]) -> str:
    """`#u` -> `usados`. Um alias não declarado é erro, como no DynamoDB."""
    if not nome.startswith("#"):
        return nome
    if nome not in nomes:
        raise LocalStoreUnsupported(
            f"alias {nome!r} usado e não declarado em ExpressionAttributeNames "
            f"({sorted(nomes)}) — o DynamoDB rejeita isto também"
        )
    return nomes[nome]


def _aplica_update(
    item: dict[str, Any],
    expressao: str,
    nomes: dict[str, str],
    valores: dict[str, Any],
) -> dict[str, Any]:
    """Aplica `SET`/`ADD` sobre o item, devolvendo o item novo."""
    novo = dict(item)

    add_m = _ADD.match(expressao)
    if add_m and add_m.group(1) and not expressao.strip().upper().startswith("SET"):
        trecho_add, trecho_set = add_m.group(1), add_m.group(2)
        for parte in trecho_add.split(","):
            som = _SOMA.match(parte)
            if not som:
                raise LocalStoreUnsupported(f"ADD não suportado: {parte!r}")
            campo = _resolve(som.group(1), nomes)
            quanto = valores[som.group(2)]
            # ⚠️ `ADD` CRIA O CAMPO quando ele não existe (parte do contrato do
            # DynamoDB). É nisso que o contador de cota do YouTube se apoia:
            # o primeiro uso do dia não precisa inicializar nada.
            atual = novo.get(campo, Decimal(0))
            novo[campo] = Decimal(str(atual)) + Decimal(str(quanto))
        if trecho_set:
            return _aplica_update(novo, f"SET {trecho_set}", nomes, valores)
        return novo

    set_m = _SET.match(expressao)
    if not set_m:
        raise LocalStoreUnsupported(
            f"UpdateExpression fora da gramática medida: {expressao!r}. "
            "Suportado: SET a = :x[, ...] e ADD #c :n [SET ...]. "
            "Acrescente o caso em local_store/sqlite_table.py se for legítimo."
        )

    # ⚠️ `split(",")` BASTA E ISTO FOI CONFERIDO: as atribuições do caminho de
    # música são todas `campo = :valor`, sem `list_append(...)` nem
    # `if_not_exists(...)`, que são as formas que trariam vírgula interna.
    # Qualquer uma delas cai no `raise` abaixo em vez de ser mal interpretada.
    for parte in set_m.group(1).split(","):
        atr = _ATRIBUICAO.match(parte)
        if not atr:
            raise LocalStoreUnsupported(
                f"atribuição não suportada: {parte!r} (em {expressao!r}). "
                "Formas como list_append/if_not_exists ainda não aparecem no "
                "caminho de música — se passaram a aparecer, implemente aqui."
            )
        campo = _resolve(atr.group(1), nomes)
        if atr.group(2) not in valores:
            raise LocalStoreUnsupported(
                f"valor {atr.group(2)!r} não declarado em "
                f"ExpressionAttributeValues ({sorted(valores)})"
            )
        novo[campo] = valores[atr.group(2)]
    return novo


def _desembrulha(termo: str) -> str:
    """Remove só os parênteses que ENVOLVEM o termo inteiro.

    `(attribute_exists(PK))` -> `attribute_exists(PK)`, mas
    `attribute_exists(PK)` fica intacto — que é o caso que o `.strip("()")`
    ingênuo quebrava.
    """
    termo = termo.strip()
    while termo.startswith("(") and termo.endswith(")"):
        # Só desembrulha se o primeiro `(` fecha no último `)`; senão
        # `(a) AND (b)` perderia os parênteses do meio.
        nivel = 0
        for i, ch in enumerate(termo):
            nivel += (ch == "(") - (ch == ")")
            if nivel == 0:
                if i != len(termo) - 1:
                    return termo
                break
        termo = termo[1:-1].strip()
    return termo


def _condicao_passa(
    item: dict[str, Any] | None,
    expressao: str | None,
    nomes: dict[str, str],
    valores: dict[str, Any],
) -> bool:
    """`attribute_exists`, `attribute_not_exists`, `campo = :v`, e `OR`/`AND`.

    ⚠️ O `OR` É NECESSÁRIO, não enfeite: `song_store` escreve com
    `"attribute_not_exists(updatedAt) OR updatedAt = :prev"`, que é o
    controle de concorrência do índice de músicas. Sem ele, ou a escrita nunca
    passa, ou passa sempre — e os dois são o defeito que a condição existe
    para impedir.
    """
    if not expressao:
        return True

    item = item or {}

    def _um(termo: str) -> bool:
        # ⚠️ NÃO USE `.strip("()")`. Ele arranca o parêntese de FECHAMENTO de
        # `attribute_not_exists(PK)` e o termo chega como
        # `attribute_not_exists(PK` — nenhum padrão casa, e a escrita vira
        # `LocalStoreUnsupported`. Foi o primeiro bug que o smoke test pegou,
        # e ele só apareceu porque esta classe levanta em vez de ignorar.
        termo = _desembrulha(termo)
        if m := _NAO_EXISTE.match(termo):
            return _resolve(m.group(1), nomes) not in item
        if m := _EXISTE.match(termo):
            return _resolve(m.group(1), nomes) in item
        if m := _IGUAL.match(termo):
            campo = _resolve(m.group(1), nomes)
            if m.group(2) not in valores:
                raise LocalStoreUnsupported(
                    f"valor {m.group(2)!r} não declarado (condição {termo!r})"
                )
            return campo in item and item[campo] == valores[m.group(2)]
        raise LocalStoreUnsupported(
            f"ConditionExpression fora da gramática medida: {termo!r}. "
            "Suportado: attribute_exists, attribute_not_exists, campo = :v, "
            "combinados por AND/OR."
        )

    # Precedência: OR por cima de AND, como no DynamoDB.
    for ramo in re.split(r"\s+OR\s+", expressao, flags=re.IGNORECASE):
        if all(
            _um(t) for t in re.split(r"\s+AND\s+", ramo, flags=re.IGNORECASE)
        ):
            return True
    return False


# --- a tabela ----------------------------------------------------------------

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS itens (
    pk   TEXT NOT NULL,
    sk   TEXT NOT NULL,
    doc  TEXT NOT NULL,
    ttl  INTEGER,
    PRIMARY KEY (pk, sk)
);
-- A consulta é sempre `pk = ? AND sk LIKE 'prefixo%'`, então a chave primária
-- (pk, sk) já é o índice certo. Nenhum índice secundário: medido, o caminho de
-- música não usa GSI nenhum.
CREATE INDEX IF NOT EXISTS itens_ttl ON itens(ttl) WHERE ttl IS NOT NULL;
"""


class _BatchWriter:
    """O `async with table.batch_writer()` que `put_items` usa."""

    def __init__(self, tabela: LocalTable) -> None:
        self._t = tabela

    async def __aenter__(self) -> _BatchWriter:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def put_item(self, *, Item: dict[str, Any]) -> None:
        await self._t.put_item(Item=Item)


class LocalTable:
    """A `Table` do boto3, sobre um arquivo SQLite.

    ⚠️ UMA CONEXÃO POR THREAD. O SQLite proíbe compartilhar conexão entre
    threads, e o `asyncio.to_thread`/executor do pydantic-ai pode muito bem
    atender duas chamadas em threads diferentes. `check_same_thread=False` com
    uma conexão só pareceria funcionar e corromperia sob concorrência.
    """

    def __init__(self, caminho: Path) -> None:
        self._caminho = caminho
        self._local = threading.local()
        caminho.parent.mkdir(parents=True, exist_ok=True)
        with self._conexao() as c:
            c.executescript(_ESQUEMA)

    # -- infraestrutura --
    def _conexao(self) -> sqlite3.Connection:
        c = getattr(self._local, "conexao", None)
        if c is None:
            c = sqlite3.connect(self._caminho, isolation_level=None)
            # WAL: leitura e escrita concorrentes sem travar, que é o padrão de
            # uso aqui (o pipeline lê o índice enquanto a colheita escreve).
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conexao = c
        return c

    def _vivo(self, linha: tuple[str, str, str, int | None]) -> bool:
        """⚠️ O TTL DO DYNAMODB, APLICADO NA LEITURA.

        Medido: nenhum leitor de `home/` confere `ttl` — todos confiam na
        evicção do banco. Sem isto, todo cache local (Last.fm, oEmbed, pool de
        estação) responderia com dado vencido PARA SEMPRE, e os caminhos que
        economizam cota se comportariam diferente de produção.
        """
        venc = linha[3]
        return venc is None or venc > int(time.time())

    def _carrega(self, linha: tuple[str, str, str, int | None]) -> dict[str, Any]:
        doc = _do_json(json.loads(linha[2]))
        doc["PK"], doc["SK"] = linha[0], linha[1]
        return doc

    # -- o protocolo --
    async def get_item(
        self, *, Key: dict[str, str], **_kw: Any
    ) -> dict[str, Any]:
        c = self._conexao()
        linha = c.execute(
            "SELECT pk, sk, doc, ttl FROM itens WHERE pk = ? AND sk = ?",
            (Key["PK"], Key["SK"]),
        ).fetchone()
        if linha is None:
            return {}
        if not self._vivo(linha):
            c.execute(
                "DELETE FROM itens WHERE pk = ? AND sk = ?",
                (Key["PK"], Key["SK"]),
            )
            return {}
        return {"Item": self._carrega(linha)}

    async def query(self, **kw: Any) -> dict[str, Any]:
        nomes: dict[str, str] = kw.get("ExpressionAttributeNames") or {}
        valores: dict[str, Any] = kw.get("ExpressionAttributeValues") or {}
        cond: str = kw.get("KeyConditionExpression") or ""

        pk = valores.get(":pk")
        if pk is None:
            raise LocalStoreUnsupported(
                f"query sem :pk não é suportada (KeyCondition {cond!r}) — o "
                "caminho de música sempre consulta uma partição"
            )

        prefixo = ""
        if m := _BEGINS_WITH.search(cond):
            prefixo = str(valores.get(m.group(2), ""))
        elif "begins_with" in cond.lower():
            raise LocalStoreUnsupported(f"begins_with não entendido: {cond!r}")

        ordem = "ASC" if kw.get("ScanIndexForward", True) else "DESC"
        sql = "SELECT pk, sk, doc, ttl FROM itens WHERE pk = ?"
        args: list[Any] = [str(pk)]
        if prefixo:
            # `GLOB` e não `LIKE`: `LIKE` trata `%` e `_` do PREFIXO como
            # curinga, e as chaves daqui contêm `_` de verdade
            # (`HOME#STATION`, `s1|jazz||`). `GLOB` escapa só `*?[`.
            sql += " AND sk GLOB ?"
            args.append(_glob_escape(prefixo) + "*")
        sql += f" ORDER BY sk {ordem}"

        linhas = [r for r in self._conexao().execute(sql, args) if self._vivo(r)]

        # ⚠️ PAGINAÇÃO DE VERDADE, porque o chamador de produção a usa: ele
        # lê `LastEvaluatedKey` em laço. Devolver tudo de uma vez funcionaria
        # hoje e esconderia um bug de laço infinito para sempre.
        inicio = 0
        if esk := kw.get("ExclusiveStartKey"):
            alvo = esk.get("SK")
            for i, r in enumerate(linhas):
                if r[1] == alvo:
                    inicio = i + 1
                    break
        limite = kw.get("Limit")
        fatia = linhas[inicio : inicio + limite] if limite else linhas[inicio:]

        itens = [self._carrega(r) for r in fatia]
        if proj := kw.get("ProjectionExpression"):
            campos = {
                _resolve(p.strip(), nomes) for p in proj.split(",") if p.strip()
            }
            itens = [{k: v for k, v in it.items() if k in campos} for it in itens]

        saida: dict[str, Any] = {"Items": itens, "Count": len(itens)}
        if limite and len(fatia) == limite and inicio + limite < len(linhas):
            saida["LastEvaluatedKey"] = {"PK": fatia[-1][0], "SK": fatia[-1][1]}
        return saida

    async def put_item(self, *, Item: dict[str, Any], **_kw: Any) -> None:
        doc = {k: v for k, v in Item.items() if k not in ("PK", "SK")}
        ttl = doc.get("ttl")
        self._conexao().execute(
            "INSERT INTO itens (pk, sk, doc, ttl) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(pk, sk) DO UPDATE SET doc = excluded.doc, "
            "ttl = excluded.ttl",
            (
                str(Item["PK"]),
                str(Item["SK"]),
                json.dumps(_para_json(doc), ensure_ascii=False),
                int(ttl) if isinstance(ttl, (int, float, Decimal)) else None,
            ),
        )

    async def update_item(self, **kw: Any) -> dict[str, Any]:
        key = kw["Key"]
        pk, sk = str(key["PK"]), str(key["SK"])
        nomes = kw.get("ExpressionAttributeNames") or {}
        valores = _do_json(_para_json(kw.get("ExpressionAttributeValues") or {}))

        c = self._conexao()
        # ⚠️ IMMEDIATE: a leitura-modificação-escrita tem de ser atômica, ou
        # dois `ADD` concorrentes no contador de cota perdem um incremento — e
        # o contador de cota é justamente o que não pode errar para baixo.
        c.execute("BEGIN IMMEDIATE")
        try:
            linha = c.execute(
                "SELECT pk, sk, doc, ttl FROM itens WHERE pk = ? AND sk = ?",
                (pk, sk),
            ).fetchone()
            atual = (
                self._carrega(linha) if linha and self._vivo(linha) else None
            )

            if not _condicao_passa(
                atual, kw.get("ConditionExpression"), nomes, valores
            ):
                c.execute("ROLLBACK")
                # O `shared/dynamodb.update_item` traduz isto em `None`, que é
                # o contrato que os chamadores conhecem.
                raise _erro_condicional()

            base = dict(atual or {})
            base.pop("PK", None)
            base.pop("SK", None)
            novo = _aplica_update(
                base, kw["UpdateExpression"], nomes, valores
            )
            ttl = novo.get("ttl")
            c.execute(
                "INSERT INTO itens (pk, sk, doc, ttl) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(pk, sk) DO UPDATE SET doc = excluded.doc, "
                "ttl = excluded.ttl",
                (
                    pk,
                    sk,
                    json.dumps(_para_json(novo), ensure_ascii=False),
                    int(ttl) if isinstance(ttl, (int, float, Decimal)) else None,
                ),
            )
            c.execute("COMMIT")
        except Exception:
            # ⚠️ O `raise` DEPOIS É O PONTO: a exceção original tem de subir
            # (é ela que o chamador traduz em `None` quando a condição falha).
            # O `suppress` cobre só o ROLLBACK de uma transação que o COMMIT já
            # fechou — nunca o erro que trouxe a gente até aqui.
            with contextlib.suppress(sqlite3.OperationalError):
                c.execute("ROLLBACK")
            raise

        completo = dict(novo)
        completo["PK"], completo["SK"] = pk, sk
        return {"Attributes": completo}

    async def delete_item(
        self, *, Key: dict[str, str], **_kw: Any
    ) -> None:
        self._conexao().execute(
            "DELETE FROM itens WHERE pk = ? AND sk = ?",
            (str(Key["PK"]), str(Key["SK"])),
        )

    def batch_writer(self) -> _BatchWriter:
        return _BatchWriter(self)

    # -- utilidades de inspeção (é para isto que o arquivo é local) --
    def contagem(self) -> int:
        return int(
            self._conexao().execute("SELECT COUNT(*) FROM itens").fetchone()[0]
        )

    def particoes(self) -> list[tuple[str, int]]:
        return [
            (r[0], int(r[1]))
            for r in self._conexao().execute(
                "SELECT pk, COUNT(*) FROM itens GROUP BY pk ORDER BY 2 DESC"
            )
        ]


def _glob_escape(s: str) -> str:
    """`*`, `?` e `[` são curingas do GLOB; as chaves daqui podem contê-los."""
    return s.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]")


def _erro_condicional() -> Exception:
    """Um `ClientError` de verdade, porque é isso que o chamador captura.

    ⚠️ TEM DE SER A EXCEÇÃO DO BOTOCORE, não uma nossa: o
    `shared/dynamodb.update_item` faz `except ClientError` e olha
    `exc.response["Error"]["Code"] == "ConditionalCheckFailedException"` para
    devolver `None`. Uma exceção diferente escaparia do `except` e viraria erro
    duro — invertendo exatamente o comportamento que a condição pede.
    """
    from botocore.exceptions import ClientError

    return ClientError(
        {
            "Error": {
                "Code": "ConditionalCheckFailedException",
                "Message": "The conditional request failed",
            }
        },
        "UpdateItem",
    )


# --- o recurso (para `get_items`, que não passa por `_table()`) --------------


class LocalResource:
    """O `_resource()` do boto3 — só o `batch_get_item`, que é o que se usa.

    ⚠️ ISTO É UM SEGUNDO PONTO DE ENXERTO, e eu quase não vi. `get_items`
    chama `await _resource()` e usa `batch_get_item` DIRETO no recurso, sem
    passar por `_table()`. Remendar só `_table()` deixaria `get_items` tentando
    falar com a AWS — e ele é usado pelos caches de veredito (oEmbed, saúde de
    stream), que falham abertos. O sintoma seria lentidão e cache frio, nunca um
    erro.
    """

    def __init__(self, tabela: LocalTable, nome: str) -> None:
        self._t = tabela
        self._nome = nome

    async def batch_get_item(
        self, *, RequestItems: dict[str, Any]
    ) -> dict[str, Any]:
        achados: list[dict[str, Any]] = []
        for nome, pedido in RequestItems.items():
            if nome != self._nome:
                raise LocalStoreUnsupported(
                    f"batch_get_item em tabela desconhecida {nome!r}"
                )
            for chave in pedido.get("Keys", []):
                r = await self._t.get_item(Key=chave)
                if item := r.get("Item"):
                    achados.append(item)
        return {"Responses": {self._nome: achados}, "UnprocessedKeys": {}}

    async def Table(self, _nome: str) -> LocalTable:
        return self._t
