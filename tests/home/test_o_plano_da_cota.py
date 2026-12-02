"""Quantas buscas este pedido compra — a regra da cota, em números.

POR QUE ISTE ARQUIVO EXISTE
===========================
`discovery/plan.py` decide o gasto do recurso mais escasso do produto:
`search.list`, **100 chamadas/dia para a base inteira**. E tinha **um** teste
vivo, cobrindo só o ramo da cota esgotada (`test_degrada.py`). Toda a
aritmética — o alvo de estoque, o gap, o teto, o gap de FAMA — estava
descoberta: os arquivos que a prendiam foram apagados por `03f4d632`.

O PEDIDO DO FUNDADOR, que este arquivo traduz em asserção
=========================================================
    "Se o banco está vazio, busca tudo da quota do youtube (fica caro, gasta
     varias quotas, e está certo) [...] Se o banco está cheio (mais de 200
     musicas) precisa buscar um pouco do banco pra garantir uma renovacao
     pequena incremental [...] se o banco está mais ou menos precisa saber
     quantas buscas fazer dependendo do estado do banco."

E a correção que mudou a unidade:

    "quando disse 200 musicas, sao 200 musicas relativas a buscas, e nao
     200 musicas quaisquer"

⚠️ É ISSO QUE O `alvos_do_pedido` RESOLVE. `hits` sempre foi relativo ao
pedido (`coverage.measure` recebe os alvos DESTE pedido), mas o alvo de estoque
era absoluto: `20 vagas × OVERSHOOT(10) = 200 FAIXAS`. Medido em samba: um
pedido gera **117 alvos**, então `falta = 200 − 117 = 83` MESMO COM O BANCO
COBRINDO TUDO — e o plano comprava busca para sempre, sem poder dizer
`index_rich`.

⚠️ E A SEGUNDA CORREÇÃO: UMA BUSCA DE ALVO RENDE ~1 ALVO, NÃO 25. O
`radio.py` já registrava o custo por escrito: *"comprar 'Jorge Ben' devolve 25
resultados dos quais ~1 é canônica; comprar 'Jorge Ben Mas, Que Nada!' compra
o alvo. A cota gasta é a MESMA."* Dimensionar o gap de FAMA com
`TRACKS_PER_SEARCH = 25` subdimensionava por 25×: faltando 10 famosas, o plano
comprava **1** busca — o mesmo que faltando 1.

⚠️ E COLHEITA NÃO PAGA GAP DE FAMA. Colher APROFUNDA um canal que o banco já
conhece; não descobre a música famosa de um artista ausente. A versão anterior
deixava a colheita "absorver" 88 das 100 faixas do gap de fama e sobrava 1
busca. São ferramentas para gaps diferentes.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import plan
from hearqa_ai.home.discovery.plan import plan_for


class TestBancoVAZIOGastaOTetoDaRequisicao:
    """*"Se o banco está vazio, busca tudo da quota — e está certo."*"""

    def test_cena_fria_compra_o_teto(self) -> None:
        p = plan_for(limit=20, hits=0, searches_left=100)
        assert p.searches == plan.MAX_SEARCHES, (
            f"cena fria comprou {p.searches} de {plan.MAX_SEARCHES} — o banco "
            "vazio é exatamente quando gastar está certo"
        )
        assert p.reason == "cold"

    def test_o_teto_e_o_orcamento_de_cota_do_produto(self) -> None:
        """⚠️ O TETO É O NÚMERO QUE DECIDE QUANTAS ESTAÇÕES FRIAS CABEM NUM DIA.

        Com 100 chamadas/dia para a base inteira, `MAX_SEARCHES` por requisição
        significa `100 / MAX_SEARCHES` estações frias por dia, para TODOS os
        usuários. Não afirma o valor (ele é calibrado), afirma a ordem de
        grandeza — um teto de 50 esgotaria a cota em dois pedidos.
        """
        assert 1 <= plan.MAX_SEARCHES <= 10, (
            f"MAX_SEARCHES = {plan.MAX_SEARCHES}: com 100 buscas/dia isso dá "
            f"{100 // max(1, plan.MAX_SEARCHES)} estações frias por dia para o "
            "produto INTEIRO"
        )

    def test_a_colheita_tambem_vai_ao_maximo_quando_frio(self) -> None:
        """A colheita é o balde de 10.000 — barata, e deve ir junto."""
        p = plan_for(limit=20, hits=0, searches_left=100)
        assert p.harvests == plan.HARVEST_MAX


class TestBancoCHEIORenovaSemGastarBusca:
    """*"Se o banco está cheio, precisa buscar um pouco pra renovação."*

    ⚠️ E A RENOVAÇÃO É POR COLHEITA, NÃO POR BUSCA. É a diferença entre gastar
    o balde que acaba (100/dia) e o que sobra (10.000/dia): uma colheita rende
    ~22 faixas novas por 2 unidades. Gastar busca para redescobrir o que já se
    tem é o único jeito de transformar "renovação" em "cota esgotada".
    """

    def test_banco_que_cobre_o_pedido_nao_compra_busca(self) -> None:
        """⚠️ O DEFEITO QUE A CORREÇÃO DO FUNDADOR EXPÔS.

        Antes: `hits=117` (o pedido inteiro coberto) ainda comprava busca,
        porque o alvo era 200 FAIXAS absolutas e `falta = 200−117 = 83` nunca
        zerava. `index_rich` era inalcançável para uma cena real.
        """
        p = plan_for(limit=20, hits=117, searches_left=100, alvos_do_pedido=117)
        assert p.searches == 0, (
            f"o banco cobre os 117 alvos do pedido e ainda comprou "
            f"{p.searches} busca(s) — isto gasta cota para redescobrir o que "
            "já está no banco"
        )
        assert p.reason == "index_rich"

    def test_mas_a_renovacao_incremental_acontece(self) -> None:
        """Nunca ZERO descoberta: `MIN_DISCOVERY` é a regra do fundador
        ("o banco nunca é suficiente") tornada literal."""
        p = plan_for(limit=20, hits=117, searches_left=100, alvos_do_pedido=117)
        assert p.harvests >= plan.MIN_DISCOVERY, (
            "o banco cheio parou de colher — o catálogo congela, e congelar é "
            "o que a regra do fundador proíbe"
        )

    def test_um_banco_maior_que_o_pedido_tambem_descansa(self) -> None:
        p = plan_for(limit=20, hits=400, searches_left=100, alvos_do_pedido=117)
        assert p.searches == 0 and p.reason == "index_rich"


class TestBancoMAIS_OU_MENOSEscalaComOEstado:
    """*"se o banco está mais ou menos precisa saber quantas buscas fazer."*"""

    @pytest.mark.parametrize("hits", [0, 20, 40, 60, 80, 100])
    def test_quanto_mais_o_banco_cobre_menos_busca(self, hits: int) -> None:
        """MONOTÔNICO: cobrir mais nunca compra MAIS busca.

        ⚠️ A MONOTONICIDADE É A PROPRIEDADE, não a tabela. Fixar "hits=50 → 3
        buscas" quebraria em qualquer recalibração legítima; exigir que a curva
        não suba pega o defeito real — um banco melhor custando mais cota.
        """
        p_menos = plan_for(limit=20, hits=hits, searches_left=100,
                           alvos_do_pedido=117)
        p_mais = plan_for(limit=20, hits=hits + 20, searches_left=100,
                          alvos_do_pedido=117)
        assert p_mais.searches <= p_menos.searches, (
            f"cobrir {hits + 20} comprou MAIS busca que cobrir {hits} "
            f"({p_mais.searches} vs {p_menos.searches}) — a curva inverteu"
        )

    def test_o_meio_do_caminho_gasta_menos_que_o_frio(self) -> None:
        frio = plan_for(limit=20, hits=0, searches_left=100, alvos_do_pedido=117)
        meio = plan_for(limit=20, hits=60, searches_left=100, alvos_do_pedido=117)
        assert meio.searches < frio.searches, (
            "um banco pela metade gasta a mesma cota que um banco vazio"
        )
        assert meio.reason == "topping_up"


class TestOGapDeFAMAEPagoComBUSCA:
    """⚠️ A MÉTRICA QUE QUASE SEMPRE FALHA É O CÂNONE, e o plano tem de
    persegui-la. *"só música famosa"* é objetivo do produto, não enfeite."""

    def test_faltar_famosa_compra_busca_mesmo_com_banco_cheio(self) -> None:
        """Um banco grande de faixas FUNDAS não é um banco bom."""
        p = plan_for(limit=20, hits=117, searches_left=100,
                     alvos_do_pedido=117, faltam_famosos=10)
        assert p.searches > 0, (
            "o banco cobre a quantidade e faltam 10 FAMOSAS, e o plano não "
            "comprou busca nenhuma — é o estado normal de uma estação ruim"
        )

    def test_faltar_MAIS_famosas_compra_MAIS_busca(self) -> None:
        """⚠️ O DEFEITO MEDIDO: faltando 10 famosas o plano comprava **1**
        busca, o mesmo que faltando 1 — porque a colheita "absorvia" 88 das 100
        faixas do gap e `TRACKS_PER_SEARCH=25` dimensionava o resto.

        Mas uma busca de ALVO rende ~1 alvo, não 25 (o `radio.py` registra:
        "comprar 'Jorge Ben' devolve 25 resultados dos quais ~1 é canônica").
        """
        p1 = plan_for(limit=20, hits=117, searches_left=100,
                      alvos_do_pedido=117, faltam_famosos=1)
        p10 = plan_for(limit=20, hits=117, searches_left=100,
                       alvos_do_pedido=117, faltam_famosos=10)
        assert p10.searches > p1.searches, (
            f"faltando 10 famosas comprou {p10.searches} e faltando 1 comprou "
            f"{p1.searches} — o gap de fama não está dimensionando a busca"
        )

    def test_a_colheita_nao_absorve_o_gap_de_fama(self) -> None:
        """⚠️ FERRAMENTAS PARA GAPS DIFERENTES.

        Colher APROFUNDA um canal que o banco já conhece. Não descobre a música
        famosa de um artista AUSENTE. Deixar a colheita cobrir o gap de fama
        fazia o plano concluir que a busca não era necessária — com o cânone
        faltando.
        """
        p = plan_for(limit=20, hits=117, searches_left=100,
                     alvos_do_pedido=117, faltam_famosos=4)
        assert p.searches >= min(4, plan.MAX_SEARCHES), (
            f"faltam 4 famosas e o plano comprou {p.searches} busca(s) — a "
            "colheita absorveu um gap que ela não sabe pagar"
        )

    def test_abster_de_medir_fama_nao_inventa_gasto(self) -> None:
        """⚠️ ABSTENÇÃO NÃO É REPROVAÇÃO (invariante 3). `None` significa "não
        sei medir fama", e um chamador que não sabe não deve ser forçado a
        chutar — nem a comprar cota por um gap que ninguém mediu."""
        p = plan_for(limit=20, hits=117, searches_left=100,
                     alvos_do_pedido=117, faltam_famosos=None)
        assert p.searches == 0 and p.reason == "index_rich"


class TestACotaESempreRespeitada:
    """O teto é do produto inteiro, e nenhum ramo pode furá-lo."""

    @pytest.mark.parametrize("resta", [0, 1, 2, 3, 5, 100])
    def test_nunca_compra_mais_do_que_resta(self, resta: int) -> None:
        p = plan_for(limit=20, hits=0, searches_left=resta,
                     alvos_do_pedido=117, faltam_famosos=50)
        assert p.searches <= resta, (
            f"planejou {p.searches} buscas com {resta} de cota restante"
        )

    def test_sem_cota_colhe_mesmo_assim(self) -> None:
        """Dois baldes independentes: a busca acabar não desliga a colheita.
        E o dia da cota esgotada é o MELHOR para colher — sem competição."""
        p = plan_for(limit=20, hits=5, searches_left=0)
        assert p.searches == 0
        assert p.harvests > 0 and p.reason == "quota_exhausted"

    def test_o_trabalho_de_fundo_respeita_a_reserva_de_quem_espera(self) -> None:
        """⚠️ "Em produção os últimos 20% são de quem está esperando."
        `interactive=False` é o refill de fundo; ele não pode comer a reserva.
        """
        p = plan_for(limit=20, hits=0, searches_left=plan.INTERACTIVE_RESERVE,
                     interactive=False, alvos_do_pedido=117)
        assert p.searches == 0, (
            f"o trabalho de fundo comeu {p.searches} busca(s) da reserva de "
            f"{plan.INTERACTIVE_RESERVE} que é de quem está esperando"
        )


class TestTODASAsSaidasDevolvemOMesmoTamanho:
    """⚠️ A FAMÍLIA DE DEFEITO MAIS REINCIDENTE DESTE REPOSITÓRIO:
    "consertei uma saída e esqueci a irmã" — `test_as_duas_saidas.py` prende
    quatro ocorrências, e esta foi a quinta.

    `_seeds_do_gap` tem **quatro** `return`. Ao acrescentar `cov.asked` eu
    atualizei três e deixei uma com três valores; dois testes de
    `test_a_fila_chega_a_20.py` ficaram vermelhos com
    `ValueError: not enough values to unpack`.

    Por AST: um `return` novo com aridade diferente fica vermelho AQUI, antes
    de virar um desempacotamento que explode só no caminho quente.
    """

    def test_as_quatro_saidas_tem_a_mesma_aridade(self) -> None:
        import ast
        import inspect

        from hearqa_ai.home import radio

        arv = ast.parse(inspect.getsource(radio._seeds_do_gap))
        aridades = {
            len(n.value.elts)
            for n in ast.walk(arv)
            if isinstance(n, ast.Return) and isinstance(n.value, ast.Tuple)
        }
        assert len(aridades) == 1, (
            f"as saídas de `_seeds_do_gap` devolvem tamanhos diferentes "
            f"({sorted(aridades)}) — quem desempacota vai explodir em UM dos "
            "caminhos, provavelmente o quente"
        )


class TestOsNumerosSaoDERIVADOSNaoChutados:
    """⚠️ Cada constante aqui tem de estar FAZENDO trabalho.

    O próprio `plan.py` escreve o critério: *"se trocar por 5 OU por 20 não
    quebrar nenhum teste, esta constante não está fazendo trabalho e deve ser
    DELETADA, não ajustada"*.
    """

    def test_o_overshoot_dimensiona_o_estoque(self) -> None:
        """20 vagas pedem ~200 faixas de estoque: pool≥lote (3×), exclusão por
        histórico (2×), juiz (1,3×), dedup (1,2×) ≈ 9,4."""
        assert plan.OVERSHOOT > 1, (
            "OVERSHOOT = 1 significa estoque igual ao lote — a fila congela na "
            "segunda escuta, quando o histórico exclui o que já tocou"
        )

    def test_a_promessa_da_colheita_e_menor_que_a_da_busca(self) -> None:
        """Uma colheita rende menos faixas que uma busca, e é ~100x mais
        barata. Se a promessa inverter, o plano passa a preferir o balde errado.
        """
        assert plan.TRACKS_PER_HARVEST <= plan.TRACKS_PER_SEARCH

    def test_a_reserva_e_um_numero_so(self) -> None:
        """⚠️ `plan.INTERACTIVE_RESERVE` é CÓPIA de
        `youtube_budget.INTERACTIVE_RESERVE` (para `plan` ficar puro), e duas
        cópias escritas à mão divergem em silêncio. A divergência não quebra
        nada — só deixa o trabalho de fundo comer a reserva."""
        from hearqa_ai.home.providers import youtube_budget

        assert plan.INTERACTIVE_RESERVE == youtube_budget.INTERACTIVE_RESERVE


class TestAColheitaDescontaOQueENTREGA:
    """⚠️ O PLANO NÃO PODE ACREDITAR NUMA COBERTURA IMPOSSÍVEL.

    `plan.HARVEST_MAX` (4) é o PEDIDO da requisição; `radio._HARVEST_PER_BATCH`
    (2) é o teto DURO da rodada, e `_schedule_harvest` toma o menor dos dois.
    Os dois números estão certos — o teto do executor tem medição de latência
    (4 canais = ~18s contra os 15s do cliente, e a rodada seria descartada).

    O DEFEITO era a subtração do gap crer em `4 × 22 = 88` faixas quando o
    máximo entregável é `2 × 22 = 44`, e então comprar MENOS busca do que o
    gap precisava. MEDIDO com `limit=20`:

        hits=50  falta=67   descontava 88 -> apos=0  -> searches=1 (só o piso)
                            real:      44 -> apos=23 -> searches=2

    Vinte e três faixas sem fonte, e o plano satisfeito.

    ⚠️ É A MESMA FAMÍLIA QUE `TRACKS_PER_HARVEST` REGISTRA ter custado meses:
    a constante prometia 40, o executor dava 5, e o pool de `sertanejo` ficou
    em 64 de 200 faixas. Lá o fator era 32x; aqui 2x, e por isso passou.
    """

    def test_o_teto_da_rodada_e_um_numero_so(self) -> None:
        """⚠️ `plan.HARVEST_POR_RODADA` é CÓPIA de `radio._HARVEST_PER_BATCH`
        (para `plan` ficar puro, como `INTERACTIVE_RESERVE`). Duas cópias
        escritas à mão divergem em silêncio — e a divergência aqui volta a
        subdimensionar a busca."""
        from hearqa_ai.home import radio

        assert plan.HARVEST_POR_RODADA == radio._HARVEST_PER_BATCH, (
            f"plan.HARVEST_POR_RODADA={plan.HARVEST_POR_RODADA} mas o executor "
            f"entrega radio._HARVEST_PER_BATCH={radio._HARVEST_PER_BATCH}. O "
            "plano volta a descontar do gap uma colheita que não acontece."
        )

    def test_o_pedido_pode_passar_do_que_a_rodada_entrega(self) -> None:
        """O descasamento é POR DESENHO, e este teste o declara: sem ele,
        alguém 'consertaria' baixando HARVEST_MAX para 2 e a requisição
        perderia o direito de pedir mais quando o gap é grande."""
        assert plan.HARVEST_MAX >= plan.HARVEST_POR_RODADA

    def test_banco_MEIO_cheio_ainda_compra_busca(self) -> None:
        """⚠️ O CASO QUE DISCRIMINA, e ele foi MEDIDO em vez de estimado.

        Varri `hits` de 0 a 200 com e sem o conserto. A faixa onde o defeito
        aparece é a de banco **quase** cheio:

            hits   110  120  130
            defeito  1    1    1     <- descontava 4 colheitas = 88
            correto  2    2    2     <- desconta as 2 que a rodada entrega = 44

        Com `hits=120` o gap é 80: a colheita entregável cobre 44 e sobram 36,
        que precisam de 2 buscas. Descontando 88, o plano se declarava coberto
        e caía para o piso de 1 — deixando 36 faixas sem fonte nenhuma.

        ⚠️ MEU PRIMEIRO FIXTURE USAVA `hits=50` E NÃO DISCRIMINAVA: ali o
        defeito já comprava 3 buscas, e um `>= 2` passava nos dois casos. A
        mutação sobreviveu e foi isso que mostrou o erro do teste.
        """
        p = plan.plan_for(limit=20, hits=120, searches_left=100)
        assert p.searches >= 2, (
            f"searches={p.searches}: o plano descontou uma colheita de "
            f"{plan.HARVEST_MAX} canais que o executor nunca entrega — ele "
            f"entrega {plan.HARVEST_POR_RODADA}. Com 44 faixas colhidas o gap "
            "de 80 deixa 36 sem fonte, e elas exigem mais de uma busca."
        )

    def test_o_desconto_usa_o_teto_da_rodada(self) -> None:
        """A aritmética, sem depender de um valor específico de constante:
        o gap após a colheita nunca pode supor mais que `HARVEST_POR_RODADA`
        canais."""
        from math import ceil

        limit, hits = 20, 50
        alvo = limit * plan.OVERSHOOT
        falta = max(0, alvo - min(hits, alvo))
        entregavel = min(
            plan.HARVEST_MAX, ceil(falta / plan.TRACKS_PER_HARVEST)
        )
        entregavel = min(entregavel, plan.HARVEST_POR_RODADA)
        esperado_min = ceil(
            max(0, falta - entregavel * plan.TRACKS_PER_HARVEST)
            / plan.TRACKS_PER_SEARCH
        )
        p = plan.plan_for(limit=limit, hits=hits, searches_left=100)
        assert p.searches >= min(esperado_min, plan.MAX_SEARCHES)


class TestAPromessaDoPlanoEVerdadeira:
    """⚠️ O TESTE QUE `plan.py` DIZIA EXISTIR, E NÃO EXISTIA.

    O comentário de `TRACKS_PER_HARVEST` afirmava que
    `test_a_promessa_do_plano_e_verdadeira` prendia esta constante ao executor.
    `grep -rn "promessa_do_plano" tests/` devolvia **zero**. A promessa estava
    solta, e ela já custou meses uma vez.

    O DEFEITO HISTÓRICO, narrado no próprio `plan.py`:

        `TRACKS_PER_HARVEST` valia 40 enquanto
        `radio._HARVEST_TRACKS_PER_CHANNEL` valia 5:

            o plano pedia    4 canais x 40 = 160 faixas
            o código dava    1 canal  x  5 =   5 faixas      <- 32x menos

        Com um gap de 150 o plano pedia UMA busca, e o pool de `sertanejo`
        ficou em 64 faixas contra as 200 do alvo — por meses, com a fórmula
        correta e a cota intacta.

    ⚠️ PROMETER MAIS DO QUE O EXECUTOR ENTREGA faz o plano concluir que a busca
    é desnecessária, e o banco para de crescer sem que nada erre. Nenhum teste
    fica vermelho; o pool simplesmente não enche.
    """

    def test_a_promessa_cabe_no_que_o_canal_rende(self) -> None:
        """⚠️ A GUARDA QUE FALTAVA. `TRACKS_PER_HARVEST` é quanto o plano
        ACREDITA que uma colheita rende; `_HARVEST_TRACKS_PER_CHANNEL` é quanto
        o executor PEDE ao YouTube. Prometer mais que o pedido é impossível por
        construção."""
        from hearqa_ai.home import radio

        assert plan.TRACKS_PER_HARVEST <= radio._HARVEST_TRACKS_PER_CHANNEL, (
            f"o plano promete {plan.TRACKS_PER_HARVEST} faixas por colheita, "
            f"mas o executor só PEDE {radio._HARVEST_TRACKS_PER_CHANNEL} ao "
            "YouTube. A promessa é impossível: o plano vai descontar do gap "
            "faixas que nunca chegam e deixar de comprar busca — o defeito de "
            "`sertanejo` (pool em 64 contra alvo 200, por meses)."
        )

    def test_a_promessa_nao_e_otimista_demais(self) -> None:
        """⚠️ E NÃO PODE SER PERTO DEMAIS DO PEDIDO. Os portões da colheita
        (categoria 10, duração, atribuição por Last.fm) derrubam parte do que
        vem — medido no canal de `Bruno & Marrone`, 30 pedidas rendem 22, ~73%.

        Prometer as 30 inteiras seria supor que nenhum portão corta.
        """
        from hearqa_ai.home import radio

        aproveitamento = plan.TRACKS_PER_HARVEST / radio._HARVEST_TRACKS_PER_CHANNEL
        assert aproveitamento <= 0.9, (
            f"a promessa é {aproveitamento:.0%} do que o canal devolve. Os "
            "portões da colheita (categoria, duração, atribuição) cortam ~27% "
            "medidos — uma promessa acima de 90% supõe que nenhum deles corta."
        )

    def test_o_plano_nunca_zera_a_busca_por_confiar_na_colheita(self) -> None:
        """⚠️ A CONSEQUÊNCIA, afirmada direto: por maior que seja a promessa da
        colheita, um gap real nunca pode resultar em ZERO descoberta.

        É esta a forma do defeito de `sertanejo`: o plano confia na colheita,
        conclui que a busca é desnecessária, e o banco nunca enche.
        """
        for hits in (0, 50, 120, 180):
            p = plan.plan_for(limit=20, hits=hits, searches_left=100)
            assert p.searches + p.harvests > 0, (
                f"hits={hits}: o plano não faz descoberta NENHUMA — nem busca "
                "nem colheita. Com gap real, isso é o banco parando de crescer."
            )
