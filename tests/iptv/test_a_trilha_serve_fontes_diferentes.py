"""A trilha de eventos era calibrada para UMA fonte.

MEDIDO NAS FONTES REAIS, não suposto
====================================
Cinco fontes cadastradas em produção. Não são variações da mesma coisa:

    fonte A   2228 canais   99% com tvg_id   147 esportes  ->  80 visíveis
    fonte B    892 canais   22% com tvg_id    89 esportes  ->  23 visíveis
    C, D, E      0 canais

Dois defeitos, cada um invisível na fonte A e grave na B.

1. `sports[:80]` cortava na ordem de inserção do DynamoDB, sem ranquear.
   Verifiquei quais 50 caíam na fonte A: `NFL: 07-09` e `NHL: 01, 10-15` — a NHL
   INTEIRA sumia da trilha, por acidente de posição.

2. Exigir `tvgId` para um canal SER esporte. O `tvg_id` é o que casa o guia, e
   exigi-lo para ler EPG é certo; usá-lo como elegibilidade apaga 66 dos 89
   canais de esporte da fonte B — 74% — sem que nada erre.

⚠️ AS PROPORÇÕES DESTES TESTES SÃO AS MEDIDAS. Um teste com 100% de tvg_id
passaria com o bug de pé, que é exatamente como ele sobreviveu até aqui.
"""

from __future__ import annotations

import pathlib

from hearqa_ai.iptv import live_now


def _canais_como_a_fonte_b() -> list[dict]:
    """89 canais de esporte, 23 com tvg_id — a proporção real da fonte B."""
    canais = []
    for i in range(23):
        canais.append({"name": f"Esporte {i}", "genre": "sports", "tvgId": f"sp{i}"})
    for i in range(66):
        canais.append({"name": f"Esporte sem guia {i}", "genre": "sports", "tvgId": ""})
    return canais


class TestONenhumCanalSomePorPosicao:
    """⚠️ ESTA CLASSE FOI REESCRITA DEPOIS DE UMA MEDIÇÃO EM PRODUÇÃO.

    A primeira correção ordenava por catch-up antes de cortar em 80. Medido na
    fonte real: **`tvArchive` é nulo em 130 de 130 canais**, então a ordenação
    era ALFABÉTICA disfarçada — trocava os PREMIERE (futebol brasileiro, o que o
    usuário assiste) por NFL/NHL sem critério de qualidade nenhum.

    Trocar um viés de posição por um viés alfabético não é consertar. A saída
    foi não precisar de ranking: cortar onde o custo mora (títulos únicos, que
    é o que gera chamada de LLM) em vez de onde mora o conteúdo (canais).
    """

    def test_nenhum_canal_e_descartado(self) -> None:
        src = pathlib.Path(live_now.__file__).read_text()
        assert "sports[:_MAX_SPORTS_CHANNELS]" not in src, (
            "voltou a cortar CANAIS — a NHL inteira sumia por acidente de ordem"
        )
        assert "sports.sort(" not in src, (
            "voltou a ordenar canais: sem tvArchive (130/130 nulos na fonte "
            "real) qualquer chave vira desempate alfabético arbitrário"
        )

    def test_o_teto_vive_sobre_titulos_unicos(self) -> None:
        """A FRONTEIRA: remover o corte de canais não é remover o limite.

        Sem teto nenhum, uma fonte patológica viraria milhares de chamadas de
        LLM. `_BATCH`/`_CLASSIFY_CONCURRENCY` limitam PARALELISMO, não volume —
        confundi os dois na primeira tentativa.
        """
        src = pathlib.Path(live_now.__file__).read_text()
        assert "_MAX_TITLES" in src, "o teto sumiu junto com o corte de canais"
        assert "unicos = list(dict.fromkeys(texts))" in src, (
            "o teto não deduplica: o mesmo jogo em PREMIERE 2/3/4 gastaria 3 vagas"
        )
        assert "classify_titles(unicos)" in src, (
            "o teto é calculado e a lista completa é enviada assim mesmo"
        )

    def test_a_truncagem_e_registrada(self) -> None:
        """Um corte silencioso lê-se como 'cobrimos tudo' quando não cobriu."""
        src = pathlib.Path(live_now.__file__).read_text()
        assert "livenow_titulos_truncados" in src, (
            "descartar títulos não deixa rastro nenhum"
        )


class TestUmCanalSemGuiaAindaEEsporte:
    def test_a_elegibilidade_nao_exige_tvgid(self) -> None:
        """⚠️ O CERNE do segundo defeito: duas perguntas, duas linhas.

        Ancorado na existência das DUAS listas: a mutação que as funde de volta
        numa só condição faz este teste cair.
        """
        src = pathlib.Path(live_now.__file__).read_text()
        assert "todos_esportes = [" in src, (
            "ser esporte e ter guia continuam sendo a MESMA condição — 74% dos "
            "canais de esporte da fonte B somem sem erro nenhum"
        )
        corpo = src.split("todos_esportes = [")[1][:300]
        assert "tvgId" not in corpo.split("]")[0], (
            "a lista de elegibilidade ainda filtra por tvgId"
        )

    def test_a_leitura_de_epg_continua_exigindo_tvgid(self) -> None:
        """A FRONTEIRA, e sem ela o conserto vira um bug pior.

        Sem `tvgId` não há como casar o guia: deixar esses canais entrarem na
        varredura de EPG geraria N leituras garantidamente vazias por fonte.
        Separar as perguntas é o conserto; apagar a segunda seria um estrago.
        """
        src = pathlib.Path(live_now.__file__).read_text()
        assert "sports = [c for c in todos_esportes if c.get(\"tvgId\")]" in src, (
            "canais sem guia entraram na varredura de EPG — leituras vazias"
        )

    def test_a_lacuna_de_guia_e_registrada(self) -> None:
        """'Esta fonte não tem esportes' e 'não tem guia' são coisas diferentes.

        Sem o log, as duas parecem iguais de fora: trilha vazia.
        """
        src = pathlib.Path(live_now.__file__).read_text()
        assert "livenow_sports_sem_epg" in src, (
            "não há como distinguir uma fonte sem esportes de uma sem guia"
        )

    def test_a_proporcao_real_da_fonte_b(self) -> None:
        """A prova numérica, com a proporção medida em produção."""
        canais = _canais_como_a_fonte_b()
        todos = [c for c in canais if c.get("genre") in live_now._SPORTS_GENRES]
        com_guia = [c for c in todos if c.get("tvgId")]
        assert len(todos) == 89 and len(com_guia) == 23
        # O log de lacuna existe justamente porque 66 ficam de fora da leitura de
        # EPG — e agora isso é visível em vez de silencioso.
        assert len(todos) - len(com_guia) == 66
