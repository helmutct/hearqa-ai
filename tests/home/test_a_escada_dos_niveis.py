"""Os níveis de banco × cota: cada um testado sozinho, na ordem que importa.

POR QUE ISTE ARQUIVO EXISTE
===========================
    "a gente nunca pode ter falhas, entenda todos os níveis de banco e como
     corretamente testar um por 1 e por onde começar, se um nível de estado de
     banco e quota não funcionar o outro não vai"

A observação do fundador é a chave: **os níveis são ENCADEADOS**, não uma
matriz de casos independentes. `station_pool.load` só acha linha se uma visita
anterior chamou `save` — então o nível 2 (pool quente) não existe sem o nível 1
ter escrito.

⚠️ E É POR ISSO QUE TESTAR FORA DE ORDEM GASTA COTA PROVANDO NADA. Medir o
nível 2 num banco vazio mede o nível 0. Foi o erro que custou um diagnóstico
errado nesta sessão: acusei `named_seeds._vale_comprar` de podar sementes, e a
medição refutou — a causa era o prazo de 2,5s contra 4,97s de planejamento.

AS TRÊS DIMENSÕES, lidas do código e não imaginadas
===================================================
    caminho   `/play` (`no_spend=True`)  ·  refil (pode gastar)
    banco     `cold`  ·  `topping_up`  ·  `index_rich`   (plan.reason)
    cota      livre  ·  abaixo da reserva (20)  ·  esgotada

⚠️ ESTE ARQUIVO CUSTA ZERO COTA. Ele testa a DECISÃO em cada nível — a função
pura `plan_for` mais as guardas que a cercam. O que exige provedor de verdade
está em `docs/os-niveis-do-banco.md` como escada manual, com o custo de cada
degrau declarado.

A ESCADA COMPLETA está nesse doc. Aqui ficam os degraus que uma suíte pode
rodar mil vezes por dia.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import plan
from hearqa_ai.home.discovery.plan import plan_for

#: Um pedido real de `samba`, medido: 4 artistas nomeiam 117 alvos.
#: ⚠️ O NÚMERO VEM DE MEDIÇÃO, e é o denominador que a correção do fundador
#: tornou necessário ("200 músicas RELATIVAS A BUSCAS").
_ALVOS = 117


class TestNivel0BancoVAZIO:
    """Nada no banco. *"busca tudo da quota — e está certo."*"""

    def test_gasta_o_teto(self) -> None:
        p = plan_for(limit=20, hits=0, searches_left=100, alvos_do_pedido=_ALVOS)
        assert p.searches == plan.MAX_SEARCHES
        assert p.reason == "cold"

    def test_colhe_o_maximo_tambem(self) -> None:
        """A colheita é o balde de 10.000 — no vazio, vai junto e ao máximo."""
        p = plan_for(limit=20, hits=0, searches_left=100, alvos_do_pedido=_ALVOS)
        assert p.harvests == plan.HARVEST_MAX

    def test_o_nivel_0_e_o_UNICO_que_gasta_o_teto_sem_gap_de_fama(self) -> None:
        """⚠️ A FRONTEIRA DO NÍVEL. Se `topping_up` também gastasse o teto, a
        cota acabaria em 25 pedidos e o nível 1 nunca seria alcançado — é a
        dependência que o fundador descreveu."""
        nivel1 = plan_for(limit=20, hits=60, searches_left=100,
                          alvos_do_pedido=_ALVOS)
        assert nivel1.searches < plan.MAX_SEARCHES


class TestNivel1BancoRASO:
    """O índice tem algo, o pedido ainda não está coberto: `topping_up`."""

    @pytest.mark.parametrize("hits", [1, 20, 60, 100, 116])
    def test_sempre_ha_descoberta(self, hits: int) -> None:
        """*"o banco NUNCA é suficiente, sempre queremos processar mais"* —
        exceto com a cota esgotada. Nenhum nível intermediário pode ficar
        inerte, senão o banco congela e o nível 2 nunca chega."""
        p = plan_for(limit=20, hits=hits, searches_left=100,
                     alvos_do_pedido=_ALVOS)
        assert p.searches + p.harvests > 0, (
            f"com {hits} alvos cobertos o plano não faz descoberta NENHUMA — "
            "o banco congela aqui e o nível 2 nunca é alcançado"
        )
        assert p.reason == "topping_up"

    def test_a_curva_nao_sobe(self) -> None:
        """MONOTÔNICO: cobrir mais nunca compra mais busca.

        ⚠️ A PROPRIEDADE, NÃO A TABELA. Fixar "hits=60 → 1 busca" quebraria em
        qualquer recalibração legítima; a curva subir é o defeito real.
        """
        anterior = plan.MAX_SEARCHES + 1
        for hits in (0, 20, 40, 60, 80, 100, 117):
            p = plan_for(limit=20, hits=hits, searches_left=100,
                         alvos_do_pedido=_ALVOS)
            assert p.searches <= anterior, (
                f"em hits={hits} a curva subiu ({p.searches} > {anterior})"
            )
            anterior = p.searches


class TestNivel2BancoCOBREOPedido:
    """`index_rich` — e a renovação é pelo balde barato."""

    def test_nao_compra_busca(self) -> None:
        p = plan_for(limit=20, hits=_ALVOS, searches_left=100,
                     alvos_do_pedido=_ALVOS)
        assert p.searches == 0 and p.reason == "index_rich"

    def test_mas_renova_por_colheita(self) -> None:
        """⚠️ A RENOVAÇÃO INCREMENTAL que o fundador pediu, e ela é por
        COLHEITA: 22 faixas novas por 2 unidades de 10.000. Gastar busca para
        redescobrir o que já se tem é como "renovação" vira "cota esgotada".
        """
        p = plan_for(limit=20, hits=_ALVOS, searches_left=100,
                     alvos_do_pedido=_ALVOS)
        assert p.harvests >= plan.MIN_DISCOVERY

    def test_o_nivel_2_so_e_ALCANCAVEL_porque_o_alvo_e_relativo(self) -> None:
        """⚠️ O DEFEITO QUE A CORREÇÃO DO FUNDADOR EXPÔS, preso aqui.

        Com o alvo em 200 FAIXAS absolutas e um pedido de 117 alvos,
        `falta = 83` nunca zerava: `index_rich` era inalcançável e o plano
        comprava cota para sempre. Sem `alvos_do_pedido` o nível 2 não existe.
        """
        sem_denominador = plan_for(limit=20, hits=_ALVOS, searches_left=100)
        com_denominador = plan_for(limit=20, hits=_ALVOS, searches_left=100,
                                   alvos_do_pedido=_ALVOS)
        assert com_denominador.reason == "index_rich"
        assert sem_denominador.reason != "index_rich", (
            "sem o denominador o plano JÁ dizia index_rich — então a correção "
            "da unidade não está fazendo trabalho e este teste não mede nada"
        )


class TestNivelDeCOTAAtravessaTodosOsNiveisDeBanco:
    """⚠️ A COTA É ORTOGONAL AO BANCO, e é isso que o fundador quis dizer com
    "um nível de estado de banco E quota". Cada faixa de banco tem de se
    comportar nas três faixas de cota."""

    @pytest.mark.parametrize("hits", [0, 60, 117])
    def test_cota_esgotada_nunca_gasta_e_sempre_colhe(self, hits: int) -> None:
        """Dois baldes independentes: a busca acabar não desliga a colheita.
        E o dia da cota esgotada é o MELHOR para colher — sem competição."""
        p = plan_for(limit=20, hits=hits, searches_left=0,
                     alvos_do_pedido=_ALVOS)
        assert p.searches == 0
        assert p.harvests > 0
        assert p.reason == "quota_exhausted"

    @pytest.mark.parametrize("hits", [0, 60, 117])
    def test_o_fundo_respeita_a_reserva_em_todo_nivel(self, hits: int) -> None:
        """*"Em produção os últimos 20% são de quem está esperando."*"""
        p = plan_for(limit=20, hits=hits,
                     searches_left=plan.INTERACTIVE_RESERVE,
                     interactive=False, alvos_do_pedido=_ALVOS)
        assert p.searches == 0, (
            f"o refil de fundo comeu {p.searches} busca(s) da reserva com "
            f"hits={hits} — a reserva é de quem está esperando resposta"
        )

    @pytest.mark.parametrize("resta", [1, 2, 3, 4, 5])
    def test_cota_quase_no_fim_nunca_estoura(self, resta: int) -> None:
        """O nível 0 quer o teto; a cota manda mais que o nível."""
        p = plan_for(limit=20, hits=0, searches_left=resta,
                     alvos_do_pedido=_ALVOS, faltam_famosos=50)
        assert p.searches <= resta


class TestAEscadaEMONOTONICANaCota:
    """Mais cota nunca pode produzir MENOS trabalho — e menos cota nunca mais."""

    def test_mais_cota_nunca_compra_menos(self) -> None:
        anterior = -1
        for resta in (0, 1, 2, 3, 4, 10, 50, 100):
            p = plan_for(limit=20, hits=0, searches_left=resta,
                         alvos_do_pedido=_ALVOS)
            assert p.searches >= anterior or resta <= plan.MIN_DISCOVERY, (
                f"com {resta} de cota comprou {p.searches}, menos que com a "
                f"cota anterior ({anterior}) — a curva da cota inverteu"
            )
            anterior = min(p.searches, plan.MAX_SEARCHES)
