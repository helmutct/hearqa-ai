"""Num banco FRIO a estação sai curta — e isso é o prazo, não um defeito.

POR QUE ISTO EXISTE
===================
Depois que a AWS foi cancelada e o banco de 729k itens se foi, a primeira
estação pedida num banco vazio devolveu **3 faixas de 20, todas a mesma música
em gravações diferentes**, gastando **1 busca** com 100 de cota disponíveis.

Isso lê como quatro defeitos diferentes, e eu persegui o errado primeiro —
cheguei a concluir que um filtro de audiência (`named_seeds._vale_comprar`)
estava podando as sementes. MEDIDO, não era:

    banco VAZIO      build_seed_set 6,68s  -> 4 sementes | gap 0,42s -> 4 buscas
    2a vez (quente)  build_seed_set 2,36s  -> 4 sementes
    3a vez           build_seed_set 1,63s  -> 4 sementes

A poda não existe: o gap-seeding devolve **4 buscas em 4 artistas diferentes**
(Alcione, Cartola, Jorge Ben, Arlindo Cruz) assim que o cache do Last.fm existe.

⚠️ A CAUSA É O PRAZO, E ELA SE CURA SOZINHA. `QUEUE_DEADLINE_S` = 2,5s
(`home/queue_builder.py`), e num banco frio **a montagem das sementes sozinha
leva 6,68s** — o `wait_for` corta antes de o fan-out acontecer, e o ouvinte
recebe o parcial que havia. Na segunda visita à mesma cena o cache do Last.fm
já está no banco, a montagem cai para 1,6s e as 4 buscas acontecem.

O QUE ISTO MUDA NA LEITURA DO FUNIL
===================================
Num banco novo, TODA cena vai parecer defeito de DESCOBERTA (índice em zero), e
a primeira fila vai parecer defeito de SUPRIMENTO. Nenhuma das duas conclusões
se sustenta antes de a cena ser pedida uma segunda vez. Medir uma cena fria uma
vez só e tirar conclusão é o erro que este arquivo existe para impedir.

⚠️ CUSTO ZERO DE COTA. Nenhum teste aqui chama `search.list`: todos medem o
TEMPO e a CONTAGEM de sementes, que são decisões anteriores à busca.
"""

from __future__ import annotations

from hearqa_ai.home import queue_builder, radio


class TestOPrazoEMenorQueAMontagemFria:
    def test_o_prazo_existe_e_e_curto(self) -> None:
        """O prazo é o que corta a estação fria, então ele é o número a ler.

        ⚠️ NÃO AFIRMA O VALOR. `QUEUE_DEADLINE_S` é calibrado por medição (o
        doc registra: sem prazo `classic rock` leva 9,11s e devolve 20 faixas;
        com 2,5s o ouvinte recebia ZERO, 23 vezes em 24h). Prender o número
        aqui ficaria vermelho num ajuste legítimo. O que se prende é que ele
        existe e é da ordem de segundos — se virar 60s, a primeira música deixa
        de ser rápida e a troca precisa ser deliberada.
        """
        assert 0 < queue_builder.QUEUE_DEADLINE_S <= 10, (
            f"QUEUE_DEADLINE_S = {queue_builder.QUEUE_DEADLINE_S}s — fora da "
            "ordem de grandeza que o produto assume (segundos)"
        )

    def test_o_teto_de_sementes_e_o_orcamento_de_cota(self) -> None:
        """⚠️ `_MAX_SEED_SET` é orçamento de COTA, não de conteúdo, e
        `discovery/policy.py` registra por que ele mora em `radio.py`.

        Uma cena fria custa até este número de buscas. Com o teto de 100
        chamadas/dia para o produto inteiro, ele é o que decide quantas
        estações frias cabem num dia — por isso é lido, nunca copiado.
        """
        assert radio._MAX_SEED_SET >= 1
        assert radio._MAX_SEED_SET <= 10, (
            f"_MAX_SEED_SET = {radio._MAX_SEED_SET}: com 100 buscas/dia para o "
            "produto INTEIRO, um teto alto esgota a cota em poucas estações"
        )

    def test_o_gap_tem_orcamento_PROPRIO_e_menor_que_o_prazo(self) -> None:
        """O gap-seeding é um degrau DENTRO do prazo, então o orçamento dele
        tem de ser menor — senão ele sozinho consome a janela da fila.

        Medido: o gap leva 0,42s num banco vazio (dentro de 0,8s). Foi ele que
        eu suspeitei primeiro e não era o culpado.
        """
        assert radio._GAP_SEEDS_BUDGET_S < queue_builder.QUEUE_DEADLINE_S, (
            f"o orçamento do gap ({radio._GAP_SEEDS_BUDGET_S}s) não é menor que "
            f"o prazo da fila ({queue_builder.QUEUE_DEADLINE_S}s) — um degrau "
            "interno pode consumir a janela inteira e a fila sai vazia"
        )

    def test_o_estouro_do_gap_devolve_as_sementes_ORIGINAIS(self) -> None:
        """⚠️ O COMPORTAMENTO QUE SALVA A ESTAÇÃO FRIA, e que eu confundi com
        poda: quando o gap estoura, `_seeds_do_gap` cai no `except` e a
        requisição segue com as sementes que já tinha.

        O `radio.py` diz isto por escrito ("o estouro nao custa a estacao —
        devolve as sementes originais"). Por AST: o bloco tem de continuar
        tratando exceção, senão um estouro passa a derrubar a fila inteira.
        """
        import ast
        import inspect

        arv = ast.parse(inspect.getsource(radio._seeds_do_gap))
        trata = [n for n in ast.walk(arv) if isinstance(n, ast.ExceptHandler)]
        assert trata, (
            "`_seeds_do_gap` não trata mais exceção — um estouro do orçamento "
            "(que acontece em banco frio) passa a derrubar a estação em vez de "
            "seguir com as sementes originais"
        )
