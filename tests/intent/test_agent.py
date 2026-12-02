

class TestTheHeuristicIsEnglishOnly:
    """MEDIDO, e o docstring do módulo dizia o contrário: a escada de intenção
    prometia que a heurística "cobre o grosso a custo zero".

    Ela resolve 1 de 11 pedidos equivalentes, e o 1 é em inglês. Para todo
    ouvinte não-anglófono — justamente o catálogo que este produto existe para
    alcançar — o modelo não é resíduo, é O caminho.

    Isto não é um pedido de correção: escrever regex para oito idiomas é
    exatamente a lista de palavras que este projeto já removeu duas vezes por
    ser cega em locales que ninguém testou. É um teste de HONESTIDADE — se
    alguém "otimizar" assumindo que a heurística cobre o grosso, ele fica
    vermelho e explica por quê.
    """

    def test_english_resolves_without_the_model(self) -> None:
        from hearqa_ai.intent.agent import extract_intent_heuristic

        assert extract_intent_heuristic("play metallica").homePlay

    def test_the_other_locales_do_NOT(self) -> None:
        from hearqa_ai.intent.agent import extract_intent_heuristic

        # Um pedido equivalente em cada idioma que o produto fala.
        outros = [
            "toca metallica",      # pt
            "pon metallica",       # es
            "spiele metallica",    # de
            "mets metallica",      # fr
            "メタリカをかけて",       # ja
            "메탈리카 틀어줘",        # ko
            "मेटालिका बजाओ",         # hi
        ]
        resolvidos = [
            q for q in outros if extract_intent_heuristic(q).homePlay
        ]
        assert not resolvidos, (
            "a heurística passou a ler outro idioma — ótimo, mas atualize o "
            f"docstring de `extract_intent`, que afirma o contrário: {resolvidos}"
        )

    def test_they_all_reach_the_model_instead(self) -> None:
        """O que salva esses idiomas é o portão do LLM deixar passar. Se ele
        apertar, eles param de ser entendidos e ninguém recebe erro."""
        from hearqa_ai.intent.agent import _maybe_media_ask

        for q in ("toca metallica", "pon metallica", "메탈리카 틀어줘"):
            assert _maybe_media_ask(q), f"{q!r} nem chegaria ao modelo"
