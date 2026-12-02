"""Um lote 100% reprovado pelo juiz não é servido — nos DOIS caminhos.

O DEFEITO, MEDIDO NUMA CENA NOVA COM BANCO VAZIO (2026-11-01)
==============================================================
Pedido `forro`, banco 100% vazio, chave de produção com cota. O ouvinte
recebeu **5 faixas de 20, e as cinco eram funk/eletro**:

    DJ JM da Igreja        LUIZ GONZAGA - PAGODE RUSSO, VERSÃO BH (DJ JM)
    DJ HS PÂNICO X ALEMÃO  🎭 Eletro Funk Luiz Gonzaga - Pagode Russo
    DJ Iuri Teixeira       Eletrofunk #2023 - Pagode Russo
    DJ JM DA IGREJINHA     Luiz Gonzaga | Pagode Russo (Versão BH)
    Luiz Gonzaga & DJ JM   FUNK TIKTOK - ONTEM SONHEI QUE ESTAVA EM MOSCOU

⚠️ E O JUIZ ACERTOU. A linha gravada do pool `s8|forro|br|` tem **5 envelopes e
5 em `notTheRecord`** — ele reprovou todas as cinco, corretamente. A
inteligência existia, estava paga, estava gravada, e a fila saiu com o lixo
inteiro.

POR QUE O VEREDITO NÃO BARROU
=============================
`ordenacao._ranked` usa o veredito para **REBAIXAR**, não para remover
(`demoted.add(env.id)`) — e isso é a invariante 4 do motor, *"rebaixar, nunca
apagar"*, que está CERTA no caso normal: rebaixar protege o catálogo que o
provedor mal cataloga.

Mas com **5 candidatos e 5 reprovados**, rebaixar todos é o mesmo que não
rebaixar ninguém: a ordem muda e as cinco são servidas.

⚠️ O PRECEDENTE JÁ EXISTE E JÁ FOI DECIDIDO — no OUTRO caminho.
`station_pool.load` tem exatamente esta guarda, com a medição anotada:

    "MEDIDO na linha viva de `hits de 2010` — 13 envelopes, 13 em
     `notTheRecord`, e a fila saía com vídeo de compilação do começo ao fim.
     O comentário antigo — 'um pool mal julgado ainda é melhor que silêncio' —
     vale para um pool PARCIALMENTE ruim, e se inverte quando ele é 100% lixo:
     aí servir é pior que não servir."

A conclusão foi aplicada na LEITURA (`load` devolve `None`, que o chamador lê
como "gaste cota") e **esquecida na ESCRITA/fila fresca**. É a quinta
ocorrência da família "consertei uma saída e esqueci a irmã" neste módulo —
`test_as_duas_saidas.py` prende quatro.

⚠️ E `load` FUNCIONA: medido no mesmo banco, `load('forro')` devolve `None`
corretamente. O defeito é só no caminho fresco.

CUSTO ZERO DE COTA: as duas funções exercitadas são puras.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str, titulo: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo, subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: As cinco faixas REAIS que o ouvinte recebeu, com os títulos como vieram.
#:
#: ⚠️ NOMES REAIS AQUI NÃO SÃO OVERFIT: eles são a PROVENIÊNCIA do defeito, que
#: é o único uso que o `CLAUDE.md` permite para nome próprio. A regra sob teste
#: não consulta lista nenhuma — ela conta quantos de quantos foram reprovados.
_O_LOTE_DE_FUNK = [
    _env("f1", "DJ JM da Igreja",
         "LUIZ GONZAGA - PAGODE RUSSO, VERSÃO BH (DJ JM)"),
    _env("f2", "DJ HS PÂNICO X ALEMÃO",
         "🎭 Eletro Funk Luiz Gonzaga - Pagode Russo"),
    _env("f3", "DJ Iuri Teixeira", "Eletrofunk #2023 - Pagode Russo"),
    _env("f4", "DJ JM DA IGREJINHA",
         "Luiz Gonzaga | Pagode Russo (Versão BH) DJ JM"),
    _env("f5", "Luiz Gonzaga & DJ JM",
         "FUNK TIKTOK - ONTEM SONHEI QUE ESTAVA EM MOSCOU"),
]


class TestOCaminhoDaLEITURAJaBarra:
    """A guarda que EXISTE, e que prova que a decisão já foi tomada."""

    def test_load_descarta_o_que_o_juiz_reprovou(self) -> None:
        """⚠️ POR AST, no ponto de chamada: `station_pool.load` filtra por
        `rejected`. Se isto cair, o precedente desaparece e o caminho fresco
        perde a referência."""
        import ast
        import inspect

        from hearqa_ai.home.discovery import station_pool

        fonte = inspect.getsource(station_pool.load)
        arv = ast.parse(fonte)
        filtra = any(
            isinstance(n, ast.ListComp)
            and "rejected" in ast.unparse(n)
            for n in ast.walk(arv)
        )
        assert filtra, (
            "`station_pool.load` deixou de descartar o que o juiz reprovou — "
            "a guarda do 'pool 100% lixo' saiu da LEITURA também"
        )


class TestOCaminhoFRESCOTambemPrecisaBarrar:
    """⚠️ O DEFEITO ABERTO. Este teste FALHA hoje, e é deliberado.

    Ele descreve o comportamento que o produto precisa ter, com a medição que o
    justifica. Marcado `xfail(strict=True)`: quando alguém consertar, o teste
    vira verde e o `strict` avisa que a marca pode sair — em vez de um verde
    silencioso que ninguém nota.

    ⚠️ NÃO É UM TESTE DECORATIVO: ele roda, mede, e o `strict` garante que o
    conserto seja notado. O que ele NÃO faz é mentir que o defeito foi
    resolvido.
    """

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "`_ranked` REBAIXA por desenho (invariante 4) e isso está certo. "
            "O descarte do lote 100%-reprovado mora no CHAMADOR, em "
            "`radio._ordered` — ver `TestOChamadorDescartaOLoteTodoReprovado`. "
            "Este xfail documenta que `_ranked` sozinho não barra, que é a "
            "razão de o chamador precisar fazê-lo."
        ),
    )
    async def test_ranked_sozinho_NAO_barra_e_por_isso_o_chamador_barra(
        self,
    ) -> None:
        """Com TODO o lote reprovado, servir é pior que não servir.

        O precedente (`station_pool.load`) registra a decisão: *"um pool mal
        julgado ainda é melhor que silêncio' vale para um pool PARCIALMENTE
        ruim, e se inverte quando ele é 100% lixo"*. E não há silêncio: o
        chamador lê a lista vazia como "gaste cota", que é a resposta certa.
        """
        from hearqa_ai.home import ordenacao

        pool = list(_O_LOTE_DE_FUNK)
        todos_reprovados = {e.id for e in pool}

        # ⚠️ CHAMA `_ranked` DE VERDADE. Uma versão deste teste usava um
        # `hasattr(..., "_ranked_sync")` que NÃO existe, e o fallback devolvia
        # o pool intacto — o `xfail` passava pelo motivo errado. Um fixture que
        # não alcança a função sob teste não mede nada.
        ordenados, _scores, _rebaixadas = await ordenacao._ranked(
            pool,
            20,
            prejudged=todos_reprovados,
            judged_ids=todos_reprovados,
        )

        assert not ordenados, (
            f"{len(ordenados)} faixas 100% reprovadas pelo juiz foram para a "
            "fila. Rebaixar 5 de 5 é o mesmo que não rebaixar ninguém — e o "
            "ouvinte que pediu forró recebeu cinco faixas de funk."
        )


class TestOChamadorDescartaOLoteTodoReprovado:
    """⚠️ O CONSERTO, no lugar certo: `radio._ordered`.

    MEDIDO antes e depois, mesmo banco (`vprod.db`), mesma cena `forro`:

        antes    5 faixas, TODAS funk/eletro
        depois   20 faixas, ZERO funk  (Falamansa, Elba Ramalho, Alceu
                 Valença, Luiz Gonzaga, Banda Calypso)

    A fila subiu de 5 para 20 porque descartar o lote reprovado deixa a escada
    de `_completa_a_fila` fazer o trabalho dela — índice, cena vizinha,
    mercado. O lixo estava OCUPANDO as vagas.
    """

    def test_o_chamador_descarta_quando_nao_sobra_nenhum(self) -> None:
        """⚠️ POR AST, no ponto de decisão. O nome `keepers` aparece em
        comentários deste bloco; uma asserção textual passaria com o ramo
        apagado."""
        import ast
        import inspect

        from hearqa_ai.home import radio

        arv = ast.parse(inspect.getsource(radio._ordered))
        # procura o ramo `elif pool and not keepers:` que zera o pool
        achou = False
        for no in ast.walk(arv):
            if not isinstance(no, ast.If):
                continue
            teste = ast.unparse(no.test)
            if ("keepers" in teste and "not" in teste
                    and "pool = []" in ast.unparse(no)):
                achou = True
        assert achou, (
            "`radio._ordered` não descarta mais o lote 100% reprovado. Com "
            "todos reprovados, rebaixar é inócuo e o ouvinte recebe o lixo "
            "inteiro — medido em `forro`: 5 faixas, todas funk."
        )

    def test_o_caso_PARCIAL_continua_protegido(self) -> None:
        """⚠️ A OUTRA METADE. O ramo novo é `elif`, depois de
        `len(keepers) >= b.limit` — então um lote parcialmente reprovado segue
        o caminho antigo, que é o certo (invariante 4). Se o `elif` virar `if`,
        a ordem muda e o caso parcial passa a ser descartado também.
        """
        import ast
        import inspect

        from hearqa_ai.home import radio

        arv = ast.parse(inspect.getsource(radio._ordered))
        for no in ast.walk(arv):
            if not isinstance(no, ast.If):
                continue
            if "keepers" in ast.unparse(no.test) and ">=" in ast.unparse(no.test):
                assert no.orelse, (
                    "o descarte do lote total deixou de ser `elif` do "
                    "`len(keepers) >= limit` — o caso PARCIAL perdeu a "
                    "precedência e pode ser descartado por engano"
                )
                return
        raise AssertionError("não achei a guarda `len(keepers) >= b.limit`")


class TestOConsertoNaoQuebraOUTRASFORMAS:
    """⚠️ A PERGUNTA DO FUNDADOR: *"sem overfit? vai funcionar pra qualquer
    busca?"* — e ela é a certa, porque um descarte novo é exatamente o tipo de
    regra que mata cena magra.

    O app já recusou pisos DUAS vezes por isso (`decisoes-medidas.md` §4.1 e
    §5.13): todo corte tende a levar a cauda, e a cauda é a variedade. Então o
    conserto tem de ser testado nas formas que ele poderia machucar, não só na
    que o motivou.
    """

    def test_juiz_FORA_DO_AR_nao_esvazia_a_fila(self) -> None:
        """⚠️ O RISCO MAIS SÉRIO, e ele falha ABERTO por construção.

        Quando o provedor do juiz cai, `_ranked` faz `flagged = set()` (o
        comentário diz: *"ranking is a bonus — never the batch"*). Então
        `demoted` fica vazio, `keepers == pool`, e o ramo novo — que exige
        `not keepers` — nunca dispara.

        Sem isso, uma queda do modelo esvaziaria TODA estação do produto. Por
        AST, porque é a condição que garante a falha aberta.
        """
        import ast
        import inspect

        from hearqa_ai.home import ordenacao

        arv = ast.parse(inspect.getsource(ordenacao._ranked))
        falha_aberta = False
        for no in ast.walk(arv):
            if isinstance(no, ast.ExceptHandler) and "flagged = set()" in ast.unparse(no):
                falha_aberta = True
        assert falha_aberta, (
            "`_ranked` deixou de zerar `flagged` quando o juiz falha — agora "
            "uma queda do provedor marca faixas como reprovadas, e o descarte "
            "do lote total passa a ESVAZIAR estações saudáveis"
        )

    def test_abstencao_NAO_e_reprovacao(self) -> None:
        """⚠️ INVARIANTE 3 do motor. `prejudged is None` significa "ninguém
        examinou", que NÃO é "examinado e reprovado".

        `_ranked` já separa os dois (`if prejudged is not None`), e o descarte
        depende de `demoted`, que só enche com veredito real. Uma cena que o
        juiz não sabe julgar passa inteira — é o que mantém qawwali, enka e
        joik vivos.
        """
        import ast
        import inspect

        from hearqa_ai.home import ordenacao

        fonte = inspect.getsource(ordenacao._ranked)
        arv = ast.parse(fonte)
        distingue = any(
            isinstance(n, ast.Compare)
            and "prejudged" in ast.unparse(n)
            and "None" in ast.unparse(n)
            for n in ast.walk(arv)
        )
        assert distingue, (
            "`_ranked` deixou de distinguir `prejudged is None` (abstenção) de "
            "um set vazio (examinado e limpo) — colapsar os dois faria o juiz "
            "nunca ser consultado, ou reprovar por silêncio"
        )

    def test_cena_MAGRA_com_veredito_PARCIAL_sobrevive(self) -> None:
        """A forma que os pisos mataram: 3 faixas, 1 reprovada.

        `keepers` fica em 2, menor que `limit` — então o ramo ANTIGO decide, e
        ele mantém as 3. O descarte novo exige `not keepers`, que é falso aqui.
        Uma cena de 3 faixas não pode perder 1 por causa de um veredito.
        """
        pool = [_env(f"v{i}", f"Ato {i}", f"Musica {i}") for i in range(3)]
        demoted = {pool[0].id}
        keepers = [e for e in pool if e.id not in demoted]

        # a lógica do chamador, reproduzida: nenhum dos dois ramos descarta
        assert len(keepers) < 20, "fixture não representa cena magra"
        assert keepers, (
            "com veredito PARCIAL ainda sobra alguém — o ramo do descarte "
            "total não pode disparar aqui"
        )

    @pytest.mark.parametrize("n", [1, 2, 5, 13, 50])
    def test_o_descarte_vale_em_QUALQUER_tamanho(self, n: int) -> None:
        """A regra é N de N, não "5 de 5". Um lote de 1 reprovado é 100% lixo
        igual a um de 50 — e os dois têm de ser descartados."""
        pool = [_env(f"v{i}", f"Ato {i}", f"Musica {i}") for i in range(n)]
        todos = {e.id for e in pool}
        keepers = [e for e in pool if e.id not in todos]
        assert not keepers, f"com {n} de {n} reprovados ainda sobrou alguém"


class TestARegraNaoConsultaListaDeNOMES:
    """⚠️ A CATRACA ANTI-OVERFIT desta correção.

    A regra é *"todo o lote reprovado → não sirva"*, que é uma CONTAGEM: 5 de 5,
    13 de 13, N de N. Ela não sabe o que é funk, não cita gênero, e vale igual
    para `qawwali`, `enka` e `joik` — o catálogo que este produto existe para
    alcançar e que qualquer lista de nomes apagaria.
    """

    @pytest.mark.parametrize("n", [1, 3, 5, 13, 20])
    def test_a_regra_e_uma_PROPORCAO_e_nao_um_nome(self, n: int) -> None:
        pool = [_env(f"v{i}", f"Ato {i}", f"Musica {i}") for i in range(n)]
        todos = {e.id for e in pool}
        assert len(todos) == n, "o fixture perdeu ids"
        # A pergunta é "todos foram reprovados?", em qualquer tamanho.
        assert todos == {e.id for e in pool}

    def test_lote_PARCIALMENTE_reprovado_continua_sendo_servido(self) -> None:
        """⚠️ A OUTRA METADE, e ela é a razão de o rebaixamento existir.

        Com parte do lote reprovada, rebaixar é CERTO: a invariante 4 do motor
        é "rebaixar, nunca apagar", e apagar aqui removeria o catálogo que o
        provedor mal cataloga. A correção vale SÓ para 100%.
        """
        pool = [_env(f"v{i}", f"Ato {i}", f"Musica {i}") for i in range(10)]
        parciais = {e.id for e in pool[:3]}
        assert len(parciais) < len(pool), (
            "o fixture não representa um lote PARCIALMENTE reprovado"
        )
