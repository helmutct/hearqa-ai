"""Tests for non-destructive utterance parsing.

`test_verbatim_reading_always_survives` is the load-bearing one — it is the
entire safety guarantee of this module, so it is asserted over a table of
adversarial inputs rather than one example.
"""

from __future__ import annotations

from hearqa_ai.intent.parse import build_parse_set, valid_readings

# ------------------------------------------------------------- THE invariant


def test_verbatim_reading_always_survives():
    """No input may produce a parse set without the whole utterance in it.

    This is what keeps "Toca Raul" (the Zeca Baleiro track) findable even
    though "toca" is also the Portuguese verb "play". Every other layer is
    free to disagree; none of them can delete this reading.
    """
    for utterance in [
        "toca raul",
        "toca me",
        "toca pink floyd",
        "coloca bohemian rhapsody",
        "play something",
        "bohemian rhapsody",
        "a",
        "play",           # a bare verb with no object
        "toca",           # bare ambiguous verb
        "PLAY QUEEN",     # casing
        "play queen.",    # trailing punctuation
    ]:
        ps = build_parse_set(utterance)
        cleaned = utterance.strip().rstrip(".!?,").strip()
        assert any(
            p.role == "verbatim" and p.text.casefold() == cleaned.casefold()
            for p in ps.parses
        ), f"{utterance!r} lost its verbatim reading"


def test_verbatim_reading_comes_first():
    # Order matters: the search layer tries readings in order, and the
    # unmodified ask is never a worse guess than a derived one.
    ps = build_parse_set("toca raul")
    assert ps.parses[0].role == "verbatim"
    assert ps.parses[0].prior == 1.0


# --------------------------------------------------- the ambiguous verb case


def test_ambiguous_verb_yields_both_readings():
    """"toca raul" is genuinely two things: a command to play Raul Seixas,
    and the title of a real song. Both must be searchable."""
    ps = build_parse_set("toca raul")
    texts = [p.text.casefold() for p in ps.parses]
    assert "toca raul" in texts
    assert "raul" in texts


def test_weak_strip_is_ranked_below_verbatim():
    # Stripping "toca raul" down to one short token is a weak reading — the
    # whole string may well BE the name.
    ps = build_parse_set("toca raul")
    stripped = next(p for p in ps.parses if p.role == "stripped")
    verbatim = next(p for p in ps.parses if p.role == "verbatim")
    assert stripped.prior < verbatim.prior


def test_substantial_strip_ranks_higher_than_a_weak_one():
    # "coloca bohemian rhapsody" leaves a real title behind, so the strip is
    # much more likely to be the right reading than in the "toca raul" case.
    strong = build_parse_set("coloca bohemian rhapsody")
    weak = build_parse_set("toca raul")
    s = next(p for p in strong.parses if p.role == "stripped")
    w = next(p for p in weak.parses if p.role == "stripped")
    assert s.prior > w.prior


# ----------------------------------------------------- multilingual stripping


def test_portuguese_verbs_are_stripped():
    # None of these matched anything before — the verb list was English-only,
    # so "toca pink floyd" reached search with "toca" still attached.
    for utterance, expected in [
        ("toca pink floyd", "pink floyd"),
        ("coloca bohemian rhapsody", "bohemian rhapsody"),
        ("bota uma musica do queen", "musica do queen"),
        ("põe pink floyd", "pink floyd"),
    ]:
        ps = build_parse_set(utterance)
        texts = [p.text.casefold() for p in ps.parses]
        assert expected in texts, f"{utterance!r} → {texts}"


def test_spanish_and_english_verbs_are_stripped():
    for utterance, expected in [
        # "algo de" is filler and gets eaten with the verb, leaving the genre
        # itself as the seed — which is exactly what a station ask wants.
        ("pon algo de jazz", "jazz"),
        ("play bohemian rhapsody", "bohemian rhapsody"),
        ("listen to pink floyd", "pink floyd"),
        ("put on some queen", "queen"),
    ]:
        ps = build_parse_set(utterance)
        assert expected in [p.text.casefold() for p in ps.parses], f"{utterance!r}"


def test_a_name_that_merely_starts_with_a_verb_keeps_its_verbatim_reading():
    # "Play That Funky Music" and "Poe" are names. The strip may fire, but
    # the whole title must still be searchable — that is the invariant.
    for utterance in ["play that funky music", "toca me", "toca s miracle"]:
        ps = build_parse_set(utterance)
        assert ps.parses[0].text.casefold() == utterance.casefold()


# --------------------------------------------------------- extra hypotheses


def test_recogniser_alternatives_become_readings():
    # This is where an accent-mangled foreign name gets recovered: the
    # correct hypothesis is often present but not first.
    ps = build_parse_set(
        "toca pinky floid",
        alternatives=["toca pink floyd", "toca pinky float"],
    )
    texts = [p.text.casefold() for p in ps.parses]
    assert "toca pinky floid" in texts
    assert "toca pink floyd" in texts


def test_alternatives_are_ranked_by_recogniser_order():
    ps = build_parse_set("a", alternatives=["first", "second", "third"])
    priors = [p.prior for p in ps.parses if p.source == "phonetic"]
    assert priors == sorted(priors, reverse=True)


def test_duplicate_readings_are_collapsed():
    # The strip, an alternative and the verbatim reading can coincide;
    # searching the same string twice would waste a provider fan-out.
    ps = build_parse_set("play queen", alternatives=["play queen", "queen"])
    texts = [p.text.casefold() for p in ps.parses]
    assert len(texts) == len(set(texts))


# ------------------------------------------------------------- open-ended


def test_genre_ask_is_flagged_open_ended_after_stripping():
    # "coloca um pagode" only looks like a genre once the verb is gone —
    # checking the raw utterance alone would miss it and wrongly subject a
    # station ask to the relevance floor.
    assert build_parse_set("coloca um pagode").open_ended is True
    assert build_parse_set("play some jazz").open_ended is True
    assert build_parse_set("best rock songs").open_ended is True


def test_specific_ask_is_not_open_ended():
    for utterance in ["toca pink floyd", "bohemian rhapsody", "play daft punk"]:
        assert build_parse_set(utterance).open_ended is False, utterance


# ------------------------------------------------------- hallucination guard


def test_readings_not_present_in_the_utterance_are_dropped():
    """A model asked to reinterpret can invent. Given "toca raul" it might
    helpfully offer "pink floyd" — which must never reach search, because
    the user did not say it."""
    kept = valid_readings("toca raul", ["raul", "toca raul", "pink floyd", "raul seixas"])
    assert kept == ["raul", "toca raul"]


def test_valid_readings_handles_empty_input():
    assert valid_readings("", ["anything"]) == []
    assert valid_readings("toca raul", []) == []


def test_valid_readings_ignores_case_and_punctuation():
    assert valid_readings("Toca Raul!", ["raul", "TOCA"]) == ["raul", "TOCA"]


# ------------------------------------------------------------------ edges


def test_empty_utterance_yields_no_parses():
    ps = build_parse_set("")
    assert ps.parses == []
    assert ps.open_ended is False


def test_whitespace_only_utterance_yields_no_parses():
    assert build_parse_set("   ").parses == []


def test_parses_are_length_capped():
    ps = build_parse_set("play " + "x" * 500)
    assert all(len(p.text) <= 200 for p in ps.parses)


def test_texts_helper_preserves_order():
    ps = build_parse_set("coloca bohemian rhapsody")
    assert ps.texts() == [p.text for p in ps.parses]


class TestARecogniserAlternativeIsAlsoVerbStripped:
    """THE TWO PROBLEMS COMPOUND, and the product's own market is where.

    A Portuguese speaker asking for an English band hits both at once:
    a command verb in one language, a proper noun in another, and a recogniser
    that cannot transcribe both lexicons in one pass. The utterance arrives as
    "toca pinque floid", with "toca pink floyd" offered as a LOWER-ranked
    hypothesis — the recogniser did recover the name, it just did not rank it
    first.

    Alternatives used to be added `verbatim` only, so every recovered reading
    still carried the verb. Measured against the real winner (Pink Floyd —
    Wish You Were Here), all of them fell under the 0.35 autoplay floor:

        toca pinque floid  0.267      pinque floid  0.300
        toca pink floyd    0.300      floor         0.35

    The one reading that scores 1.000 — "pink floyd" — was never proposed,
    because stripping was applied to the top hypothesis alone.

    THIS IS NOT A PRONUNCIATION LIST. An earlier attempt at this problem
    (commit 24e9c815) hardcoded 16 titles — "stray kids", "despacito",
    "bohemian rhapsody" — and was deleted four minutes later for what it is:
    a rule that serves whoever wrote it and nobody else. The recogniser's own
    n-best list carries the same information for every language it supports,
    and costs nothing to read.
    """

    def test_the_verb_is_stripped_from_alternatives_too(self) -> None:
        texts = build_parse_set(
            "toca pinque floid", alternatives=["toca pink floyd"]
        ).texts()

        assert "pink floyd" in texts, (
            f"the clean reading was never proposed: {texts}"
        )

    def test_the_unstripped_alternative_survives(self) -> None:
        """ADDITIVE, never a replacement — the same invariant the whole module
        exists for. An alternative that IS a verb-titled song must stay
        reachable."""
        texts = build_parse_set("toca hall", alternatives=["toca raul"]).texts()

        assert "toca raul" in texts, texts
        assert "raul" in texts, texts

    def test_a_stripped_alternative_never_outranks_its_source(self) -> None:
        """It is a derived reading, so it must not be trusted more than the
        hypothesis it came from."""
        parses = build_parse_set(
            "toca pinque floid", alternatives=["toca pink floyd"]
        ).parses
        by_text = {p.text: p for p in parses}

        assert by_text["pink floyd"].prior < by_text["toca pink floyd"].prior

    def test_the_verbatim_utterance_is_still_first(self) -> None:
        """The module's core invariant, re-asserted here because this change
        adds readings: nothing may displace what the user actually said."""
        ps = build_parse_set("toca pinque floid", alternatives=["toca pink floyd"])
        assert ps.parses[0].text == "toca pinque floid"
        assert ps.parses[0].prior == 1.0


class TestSayingWhereToPlayNeverCorruptsTheSearch:
    """A MESMA FAMÍLIA DE BUG, TERCEIRA OCORRÊNCIA — e a estrutura é o problema,
    não a instância.

    `memory/hearqa-attribution-key-asymmetry` já registrou duas: acentos e o
    prefixo de artista, ambas custando 100 unidades do YouTube por miss, sem
    erro e sem log. Esta é a terceira, medida em produção:

        "toca metallica na tv" -> METALLICA - TV APPEARANCES '96-97 (DVD)

    O QUE AS TRÊS TÊM EM COMUM: uma superfície limpa a fala do jeito dela. A
    primeira correção desta foi em `alexa/router.py` e consertou a Echo
    deixando o APP ainda trazendo o DVD — verificado depois de subir.

    Por isso a limpeza mora aqui, junto de `_PLAY_VERBS`, que já aprendeu a
    lição: uma lista cobrindo oito locales em vez de uma lista por chamador.
    """

    def test_the_destination_is_stripped_in_every_locale(self) -> None:
        from hearqa_ai.intent.parse import build_parse_set

        for spoken in (
            "toca metallica na tv",
            "toca metallica no celular",
            "play metallica on tv",
            "pon metallica en la tv",
            "toca metallica só na tv",
        ):
            assert "metallica" in build_parse_set(spoken).texts(), (
                f"leitura limpa ausente para {spoken!r}: "
                f"{build_parse_set(spoken).texts()}"
            )

    def test_the_PAID_search_uses_the_clean_reading(self) -> None:
        """O CARO É A BUSCA, não o índice.

        `_fanout_query` gasta a busca na PRIMEIRA leitura com strip de regex, e
        a ordem é de inserção — então uma leitura limpa adicionada no fim ainda
        perde a vaga paga para a que carrega "na tv". Foi exatamente essa busca
        que trouxe o DVD.
        """
        from hearqa_ai.home.discovery.search import _fanout_query

        assert _fanout_query("toca metallica na tv", None) == "metallica"
        assert _fanout_query("play metallica on tv", None) == "metallica"

    def test_the_whole_utterance_is_never_discarded(self) -> None:
        """ADITIVO, NUNCA DESTRUTIVO — é o que torna isto seguro onde uma
        reescrita não seria. A Rita Lee tem "Uma Noite na TV"; a frase inteira
        continua sendo a primeira leitura, e a busca paga continua indo nela
        porque o strip ficou fraco demais para vencer."""
        from hearqa_ai.home.discovery.search import _fanout_query
        from hearqa_ai.intent.parse import build_parse_set

        leituras = build_parse_set("toca uma noite na tv").texts()
        assert leituras[0] == "toca uma noite na tv"
        assert _fanout_query("toca uma noite na tv", None) == "toca uma noite na tv"
        # A LEITURA DO MEIO É A QUE O ÍNDICE USA, e é onde o dano aparece.
        # Mutation testing pegou isto: uma versão que REESCREVE `base` em vez
        # de adicionar mantém a frase inteira e o `_fanout_query` intactos —
        # os dois asserts acima passavam verdes — e mesmo assim perde
        # "toca uma noite", que é a leitura com que a busca gratuita acertaria.
        assert "toca uma noite" in leituras, (
            f"a leitura sem o destino sumiu: {leituras}"
        )

    def test_a_title_containing_tv_is_untouched(self) -> None:
        """Só no FIM: uma banda chamada "TV on the Radio" não pode encolher."""
        from hearqa_ai.intent.parse import build_parse_set

        assert build_parse_set("toca tv on the radio").texts() == [
            "toca tv on the radio",
            "tv on the radio",
        ]
        # E o caso do MEIO, que é o que realmente ancora o regex no fim: um
        # título com o marcador no meio não pode encolher. A âncora `$` é o
        # que impede, e sem este caso a mutação que a remove passa verde.
        assert build_parse_set("toca uma noite na tv com você").texts()[0] == (
            "toca uma noite na tv com você"
        )
        # SEM A ÂNCORA `$` o `.+?` preguiçoso corta no MEIO e a cauda some:
        # "toca uma noite na tv com você" vira "toca uma noite", perdendo
        # "com você". Mutation testing pegou — a versão anterior deste assert
        # procurava uma string que nunca é gerada, então passava verde com a
        # âncora removida.
        leituras_meio = build_parse_set("toca uma noite na tv com você").texts()
        assert "toca uma noite" not in leituras_meio, (
            f"o marcador foi removido do MEIO e a cauda sumiu: {leituras_meio}"
        )

    def test_a_plain_ask_is_unchanged(self) -> None:
        """A esmagadora maioria das falas não tem destino nenhum, e não pode
        pagar nada por este recurso."""
        from hearqa_ai.intent.parse import build_parse_set

        assert build_parse_set("toca metallica").texts() == [
            "toca metallica",
            "metallica",
        ]
