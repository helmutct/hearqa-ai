"""O rastro decide "é gênero?" com a pergunta do PRODUTO, não com uma lista.

⚠️ O DEFEITO MEDIDO, e ele é do INSTRUMENTO, não do app. Pedi `maracatu`:

    o produto    `router._is_station_ask("maracatu", vencedor)` → True (é cena),
                 e quando essa resposta diverge de `seed_for`, ele REFAZ a fila
                 pelo ramo da estação
    o rastro     decidia por `semente_declarada()`, uma lista fixa do catálogo.
                 "maracatu" não está nela → `station=""` → `seed_for` sozinho,
                 que olha o canal do 1º vídeo ("Maracatu Águia Dourada - Topic")
                 e devolve aquele GRUPO como semente

Resultado: 45 faixas gravadas no pool de `maracatu` vieram de buscas por
"Maracatu Águia Dourada 2010s/2020s" — um conjunto específico, não a cena. O
rastro mediu um caminho que o produto não toma, que é a única coisa que uma
ferramenta de medição não pode fazer.

⚠️ E O APP ESTAVA CERTO: `router.play` já tem a correção (`station = req.query
if station_ask`). Por isso o conserto é aqui, e nenhuma linha do produto mudou.
"""

from __future__ import annotations

import ast
import pathlib

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
_RASTRO = _RAIZ / "scripts" / "rastro.py"


def _fonte() -> str:
    return _RASTRO.read_text(encoding="utf-8")


def _corrida() -> ast.AsyncFunctionDef:
    for no in ast.walk(ast.parse(_fonte())):
        if isinstance(no, ast.AsyncFunctionDef) and no.name == "corrida":
            return no
    raise AssertionError("`corrida` sumiu do rastro.py")


def _chamadas(no: ast.AST) -> set[str]:
    return {
        getattr(c.func, "id", "") or getattr(c.func, "attr", "")
        for c in ast.walk(no)
        if isinstance(c, ast.Call)
    }


class TestADecisaoVemDoProduto:
    def test_a_corrida_pergunta_is_station_ask(self) -> None:
        """⚠️ ANCORADO POR AST, não por texto: o nome da função aparece no
        comentário que explica o defeito, então um `in fonte` passaria com a
        chamada apagada."""
        assert "_is_station_ask" in _chamadas(_corrida()), (
            "`corrida` não pergunta mais ao produto se a semente é uma cena — "
            "voltou a decidir por conta própria, e volta a medir um caminho "
            "que o produto não toma"
        )

    def test_a_pergunta_recebe_o_VENCEDOR_da_busca(self) -> None:
        """Sem o vencedor a pergunta é outra: `_is_station_ask(q, None)` cai no
        catálogo e no modelo de intenção, que é o caminho da ABSTENÇÃO (quando
        a busca não elegeu ninguém), não o caminho comum."""
        for no in ast.walk(_corrida()):
            chamado = (
                getattr(no.func, "id", "") or getattr(no.func, "attr", "")
                if isinstance(no, ast.Call) else ""
            )
            if chamado == "_is_station_ask":
                assert len(no.args) == 2, (
                    "a pergunta foi feita sem o vencedor da busca — é outra "
                    "pergunta, com outra resposta"
                )
                return
        raise AssertionError("nenhuma chamada a `_is_station_ask`")

    def test_a_lista_fixa_NAO_decide_mais_o_tipo(self) -> None:
        """`semente_declarada` é uma lista do catálogo: ela não conhece
        `maracatu`, e tratá-la como a resposta é overfit às cenas listadas."""
        arvore = ast.parse(_fonte())
        for no in ast.walk(arvore):
            if isinstance(no, ast.FunctionDef) and no.name == "main":
                assert "semente_declarada" not in _chamadas(no), (
                    "`main` voltou a decidir o tipo por uma lista fixa; a "
                    "pergunta é do produto e mora na corrida"
                )


class TestOTipoForcadoContinuaValendo:
    def test_auto_e_None_e_os_outros_sao_booleanos(self) -> None:
        """`--tipo genero|artista` força a resposta (útil para medir um caminho
        de propósito); `auto`, o padrão, pergunta ao produto."""
        fonte = _fonte()
        assert "genero = None if args.tipo" in fonte, (
            "o 'auto' deixou de ser o 'ainda não sei' que a corrida resolve"
        )

    def test_a_corrida_aceita_o_None(self) -> None:
        assert "genero: bool | None" in _fonte(), (
            "a assinatura não aceita mais 'ainda não sei', então o tipo volta "
            "a ser decidido antes da busca"
        )


class TestARodadaQueBuscaSempreRoda:
    """⚠️ O MESMO DEFEITO DESTE ARQUIVO, segunda vez: o instrumento media um
    caminho que o produto não serve.

    `/play` tem 2,5s para a primeira música e por isso NÃO busca no YouTube —
    monta a fila só com o banco (`no_spend=True`). O cliente chama `/radio` em
    seguida, e é essa que busca e devolve a fila de verdade.

    O rastro conferia "cheguei a 20 vagas" ANTES de rodar a rodada 1. Com o
    banco enchendo as 20, ele saía do laço e imprimia a fila do BANCO como se
    fosse a estação — `cota: 29 (não gastou)`. Quatro diagnósticos desta
    sessão saíram daí; o fundador: *"se o hea-estacao tem proibição de buscar
    no YouTube, isso é um bug critico, nunca vai funcionar"*.

    O app estava certo: `/radio` não passa `no_spend`. O conserto é só aqui.
    """

    def test_a_guarda_de_20_vagas_nao_bloqueia_a_rodada_1(self) -> None:
        """A parada do cliente vale do REFIL em diante, nunca antes da busca."""
        laco = next(
            no for no in ast.walk(_corrida())
            if isinstance(no, ast.For)
            and any(
                isinstance(x, ast.Name) and x.id == "rodada"
                for x in ast.walk(no.target)
            )
        )
        # A primeira decisão dentro do laço tem de distinguir a rodada 1.
        primeiro = laco.body[0]
        assert isinstance(primeiro, ast.If), (
            "o laço das rodadas abre sem separar a rodada 1 — a guarda de "
            "vagas volta a impedir a única rodada que busca"
        )
        fonte_do_teste = ast.unparse(primeiro.test)
        assert "rodada" in fonte_do_teste, (
            f"a guarda do laço é `{fonte_do_teste}` e não olha a rodada: com "
            "o banco cheio o rastro sai antes de buscar, e mede o banco"
        )

    def test_a_rodada_1_substitui_a_fila_do_banco(self) -> None:
        """`/radio` devolve as 20 que o ouvinte recebe; somá-las à fila do
        banco imprimiu 37 faixas para um pedido de 20."""
        assert "fila.clear()" in _fonte(), (
            "a rodada 1 não substitui a fila da rodada 0 — o rastro soma as "
            "duas e reporta mais faixas do que o ouvinte vê"
        )

    def test_o_docstring_diz_que_a_rodada_1_busca(self) -> None:
        """Quem lê o arquivo tem de ver qual rodada gasta busca."""
        topo = ast.get_docstring(ast.parse(_fonte())) or ""
        assert "SEMPRE RODA" in topo and "busca" in topo.casefold(), (
            "o cabeçalho não avisa que a rodada 1 é a única que busca e que "
            "ela sempre roda — foi a confusão que causou o defeito"
        )


class TestORastroRespeitaOTeto:
    """⚠️ O TETO É DO PEDIDO, e o rastro estava estourando.

    O fundador pediu a fila *"dentro da faixa de numero de musicas (piso
    teto)"*. Medido, o rastro imprimia **26** faixas para `rock classico` e
    **32** para `anos 80`, num pedido de 20.

    A causa: a guarda `len(fila) >= VAGAS` roda ANTES da rodada, então uma
    rodada que passa do teto já foi servida quando ela confere. O cliente para
    em 20; o instrumento tem de parar onde o cliente para, senão mede uma fila
    que ninguém recebe.

    A 21ª é legítima e o rodapé a declara: *"as 20 do pedido mais a que já
    tocava"*.
    """

    def test_o_refil_corta_no_teto(self) -> None:
        fonte = _fonte()
        assert "teto_da_fila" in fonte, (
            "o refil não corta mais no teto — o rastro volta a imprimir 26 "
            "ou 32 faixas para um pedido de 20"
        )

    def test_a_faixa_que_ja_tocava_e_a_unica_extra(self) -> None:
        """O teto é `VAGAS`, mais UMA quando havia faixa tocando."""
        fonte = _fonte()
        assert "VAGAS + (1 if shown else 0)" in fonte, (
            "o teto deixou de contar a faixa que já tocava como a 21ª — ou "
            "ele corta o que o rodapé declara, ou ele deixa passar mais"
        )

    def test_as_DUAS_rodadas_cortam(self) -> None:
        """A rodada 0 servia `shown` + tudo que `queue_for` devolvesse; o
        refil somava por cima. Os dois pontos precisam cortar."""
        arv = _corrida()
        import ast as _ast

        cortes = [
            _ast.unparse(n.slice.upper)
            for n in _ast.walk(arv)
            if isinstance(n, _ast.Subscript)
            and isinstance(n.slice, _ast.Slice)
            and n.slice.upper is not None
            and any(
                marca in _ast.unparse(n.slice.upper)
                for marca in ("VAGAS", "teto_da_fila")
            )
        ]
        assert len(cortes) >= 2, (
            f"só {len(cortes)} corte(s) por teto na corrida ({cortes}) — a "
            "rodada 0 e o refil precisam dos dois"
        )
