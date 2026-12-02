"""O refil de rádio NÃO é interativo — e omitir isso deixava a reserva inerte.

O DEFEITO, RASTREADO SALTO POR SALTO
====================================
`youtube_budget` guarda os últimos **20** das 100 buscas/dia para quem está
ESPERANDO uma resposta, e cita "radio refills" em **três** lugares como o
exemplo canônico do que deve ser recusado nessa faixa:

    docstring do módulo   "callers that can degrade (radio refills,
                           background revalidation) are refused"
    INTERACTIVE_RESERVE   "Um refil de rádio pode servir um pool levemente
                           velho"
    try_spend             "Everything else (radio refills, prewarm,
                           background revalidation) is refused once the
                           reserve is reached"

Mas a cadeia inteira chegava a `try_spend` com `interactive=True`:

    POST /v1/home/radio      router.py        NÃO passava o argumento
    build_radio_batch        radio.py         interactive: bool = True  <- default
    _from_fanout             radio.py         interactive=interactive   -> True
    find_all                 radio.py         interactive=interactive   -> True
    search_youtube           youtube.py       try_spend(interactive=True)
    try_spend                youtube_budget   floor = 0 if interactive  -> 0

Com `floor = 0` a reserva é literalmente ignorada no caminho de MAIOR VOLUME
do produto.

⚠️ E O CONSERTO ESTAVA PELA METADE, documentado no próprio código. O comentário
em `radio._from_fanout` diz:

    "THE BIGGEST QUOTA CONSUMER IN THE PRODUCT, and it was spending as
     INTERACTIVE — the default, because the parameter was simply omitted.
     [...] Now the CALLER decides, because only the caller knows."

A decisão foi terceirizada ao chamador — e o chamador nunca decidiu.

⚠️ QUE ERA DESCUIDO, NÃO DESENHO: os outros dois chamadores do mesmo
`_from_fanout` passam `False` explicitamente (`radio.py`, o degrau extra de
`_completa_a_fila`, e `_refresh_station_pool`). Só o refil passava `True`.

A ARITMÉTICA DO ESTRAGO
=======================
O cliente insiste até `RADIO_FILL_ROUNDS = 6` rodadas
(`hearqa-music/src/player/musicPlayerSingleton.ts`), cada uma pedindo até
`plan.MAX_SEARCHES = 4` — **24 buscas por escuta** no pior caso. Com 100/dia
para o produto inteiro, **~4 escutas esgotavam o dia INCLUINDO a reserva**, e
aí o convidado que digita o título de uma música recebe outra coisa. O
docstring do orçamento diz, sobre esse cenário: *"This has happened."*

E a cena FRIA é justamente a que bate o teto: `plan_for(hits=0)` força
`searches = MAX_SEARCHES` pela regra "banco vazio gasta o teto".

POR QUE ESTE ARQUIVO EXISTE (e não existia)
===========================================
O commit `03f4d632` deletou `test_youtube_budget.py`,
`test_youtube_budget_scale.py` e `test_youtube_quota.py` — os três testes do
balde de cota. Sem eles, o conserto pela metade passou verde.

⚠️ ÂNCORA POR AST, NUNCA POR TEXTO. `assert "interactive" in fonte` passa com
a linha comentada, porque a palavra fica no comentário que a explica.
"""

from __future__ import annotations

import ast
import pathlib

from tests.ast_helpers import argumentos_de

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "hearqa_ai"


def _fonte_de(relativo: str) -> str:
    """O texto de um arquivo do pacote. `argumentos_de` aceita fonte crua."""
    return (_SRC / relativo).read_text(encoding="utf-8")


def _arvore_de(relativo: str) -> ast.Module:
    """A árvore de um arquivo do pacote, lida do DISCO.

    ⚠️ Não usa `inspect.getsource(modulo)`: `home/router.py` exporta um nome
    `router` (o `APIRouter`) que sombreia o módulo, e `inspect` levanta
    `TypeError`. O arquivo é a fonte de verdade e não depende de import.
    """
    return ast.parse((_SRC / relativo).read_text(encoding="utf-8"))


def _chamada_do_refil() -> set[str]:
    """Os argumentos que o endpoint do refil passa a `build_radio_batch`.

    Lê a ÁRVORE do router, não o texto: o nome `interactive` aparece em vários
    comentários deste caminho, e um teste de texto passaria com a linha morta.
    """
    chamadas = argumentos_de(_fonte_de("home/router.py"), "build_radio_batch")
    assert chamadas, (
        "nenhuma chamada a `build_radio_batch` encontrada em `home/router.py` — "
        "o endpoint foi renomeado ou movido, e esta guarda parou de olhar para "
        "o lugar certo"
    )
    # O refil é a chamada que passa `page` — é ela que o cliente repete em
    # rodadas enquanto a música toca.
    por_pagina = [c for c in chamadas if "page" in c]
    assert por_pagina, (
        f"nenhuma chamada a `build_radio_batch` passa `page`. Argumentos vistos: "
        f"{[sorted(c) for c in chamadas]}"
    )
    return por_pagina[0]


class TestORefilDeclaraQueNaoEInterativo:
    """A guarda central: o endpoint tem de DIZER que não é interativo."""

    def test_o_refil_passa_interactive(self) -> None:
        """⚠️ OMITIR É O DEFEITO. O default de `build_radio_batch` é `True`,
        então não passar o argumento não é neutro — é escolher gastar a
        reserva."""
        args = _chamada_do_refil()
        assert "interactive" in args, (
            "o endpoint do refil não passa `interactive` a `build_radio_batch`, "
            "e o default é `True`. A reserva de 20 buscas/dia volta a ser "
            "ignorada no caminho de maior volume do produto — ~4 escutas "
            "esgotam o dia inteiro."
        )

    def test_o_valor_passado_e_False(self) -> None:
        """Não basta passar: tem de passar `False`. A música já está tocando
        quando o refil roda — ninguém espera por ele."""
        arvore = _arvore_de("home/router.py")
        valores: list[object] = []
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            nome = no.func.id if isinstance(no.func, ast.Name) else getattr(
                no.func, "attr", ""
            )
            if nome != "build_radio_batch":
                continue
            passa_page = any(k.arg == "page" for k in no.keywords)
            if not passa_page:
                continue
            for k in no.keywords:
                if k.arg == "interactive":
                    valores.append(
                        k.value.value
                        if isinstance(k.value, ast.Constant)
                        else None
                    )
        assert valores, "a chamada do refil não passa `interactive`"
        assert valores[0] is False, (
            f"o refil passa `interactive={valores[0]!r}`. Tem de ser `False`: "
            "`youtube_budget` cita 'radio refills' em três lugares como o "
            "exemplo do que a reserva deve recusar."
        )


class TestOsOutrosCaminhosNaoRegridem:
    """⚠️ A OUTRA METADE. Dois caminhos já passavam `False`, e eles são a
    prova de que o `True` do refil era descuido e não desenho. Se um deles
    virar `True`, o mesmo defeito volta por outra porta."""

    def test_a_busca_extra_do_fim_da_fila_nao_e_interativa(self) -> None:
        """O degrau que volta ao YouTube quando a fila saiu curta. Ele roda
        depois de a fila já ter sido montada — ninguém espera."""
        arvore = _arvore_de("home/radio.py")
        achou_false = False
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            nome = getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            if nome != "_from_fanout":
                continue
            for k in no.keywords:
                if (
                    k.arg == "interactive"
                    and isinstance(k.value, ast.Constant)
                    and k.value.value is False
                ):
                    achou_false = True
        assert achou_false, (
            "nenhuma chamada a `_from_fanout` passa `interactive=False`. O "
            "degrau extra de `_completa_a_fila` e o refresh do pool são "
            "trabalho de fundo por definição — se os dois passaram a gastar a "
            "reserva, ela não protege mais nada."
        )

    def test_o_refresh_do_pool_nao_e_interativo(self) -> None:
        """`_refresh_station_pool` roda em segundo plano, depois de o ouvinte
        já ter a música. O código diz que este caminho 'got this right'."""
        arvore = _arvore_de("home/radio.py")
        alvo = next(
            (
                n
                for n in ast.walk(arvore)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == "_refresh_station_pool"
            ),
            None,
        )
        assert alvo is not None, "`_refresh_station_pool` não existe mais"
        for no in ast.walk(alvo):
            if not isinstance(no, ast.Call):
                continue
            for k in no.keywords:
                if k.arg == "interactive" and isinstance(k.value, ast.Constant):
                    assert k.value.value is False, (
                        "`_refresh_station_pool` passou a gastar a reserva — é "
                        "trabalho de fundo e o próprio comentário do módulo o "
                        "cita como o caminho que acertou."
                    )


class TestAReservaTemEfeito:
    """⚠️ E A RESERVA PRECISA MESMO RECUSAR. Prender o `False` no chamador não
    serve se o guarda do orçamento deixar passar de qualquer jeito."""

    def test_o_piso_so_vale_para_quem_nao_e_interativo(self) -> None:
        """A linha que o `False` do refil liga: `floor = 0 if interactive`."""
        arvore = _arvore_de("home/providers/youtube_budget.py")
        alvo = next(
            (
                n
                for n in ast.walk(arvore)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == "try_spend"
            ),
            None,
        )
        assert alvo is not None, "`try_spend` não existe mais em youtube_budget"
        achou = False
        for no in ast.walk(alvo):
            # `floor = 0 if interactive else _reserva()`
            if (
                isinstance(no, ast.IfExp)
                and isinstance(no.test, ast.Name)
                and no.test.id == "interactive"
            ):
                achou = True
        assert achou, (
            "`try_spend` não decide mais o piso a partir de `interactive`. A "
            "reserva deixou de distinguir quem espera de quem não espera, e o "
            "`interactive=False` do refil passou a não ter efeito nenhum."
        )

    def test_a_reserva_e_menor_que_a_cota(self) -> None:
        """Uma reserva do tamanho da cota recusaria tudo; zero não protege
        ninguém."""
        from hearqa_ai.home.providers import youtube_budget

        assert 0 < youtube_budget.INTERACTIVE_RESERVE < youtube_budget.DAILY_SEARCHES
