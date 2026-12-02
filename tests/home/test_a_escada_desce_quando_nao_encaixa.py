"""A escada para de procurar quando ACHA, não quando ENCAIXA.

⚠️ ESTE TESTE NASCE DE UMA AFIRMAÇÃO MINHA QUE ESTAVA ERRADA. Eu disse ao
fundador, duas vezes, que "There Must Be an Angel" não tinha conserto — que o
LRCLIB não tinha folha para aquela gravação, e que o degrau de esconder era a
única saída. Ele insistiu (*"nao tem como detectar pra nao mostrar?"*), medi
outra vez, e tinha:

    servida      cues acabam aos 240,8s   vídeo 287s   erro 46,2s
    disponível   cues acabam aos 291,0s   vídeo 287s   erro  4,0s

A folha certa estava a um degrau de distância. Nunca foi pedida porque
`_wants_better` só perguntava *"tem timing?"* — o degrau 3 achava uma folha
sincronizada e a escada parava, mesmo encaixando mal.

A pergunta certa é **"o timing SERVE?"**.

⚠️ E NADA DISTO ESCONDE COISA NENHUMA: continua a servir-se a melhor folha que
existe. O que mudou é quantos degraus se desce antes de desistir.
"""

from __future__ import annotations

from pathlib import Path

from hearqa_ai.home.providers.lrclib import (
    _ENCAIXE_TOLERAVEL_SEGUNDOS,
    LyricsResult,
    _encaixe_ruim,
    _prefer,
)

FONTE = (
    Path(__file__).resolve().parents[2]
    / "src/hearqa_ai/home/providers/lrclib.py"
).read_text()


def _folha(primeiro: float, ultimo: float) -> LyricsResult:
    return LyricsResult(
        [{"time": primeiro, "text": "a"}, {"time": ultimo, "text": "b"}], "a\nb"
    )


class TestOEncaixeDecideSeAEscadaDesce:
    def test_uma_folha_que_acaba_muito_antes_do_video_nao_satisfaz(self) -> None:
        # O caso medido: 240,8s de cues num vídeo de 287s.
        assert _encaixe_ruim(_folha(17.3, 240.8), 287.0) is True

    def test_uma_folha_que_encaixa_satisfaz(self) -> None:
        assert _encaixe_ruim(_folha(17.4, 289.9), 287.0) is False

    def test_sem_duracao_a_escada_comporta_se_como_antes(self) -> None:
        # ⚠️ O caminho do karaokê não conhece a duração, e não pode passar a
        # descer a escada inteira por causa disso — são chamadas ao LRCLIB,
        # cuja limitação de ritmo é real.
        assert _encaixe_ruim(_folha(17.3, 240.8), 0.0) is False

    def test_uma_folha_sem_timing_nao_e_julgada_por_encaixe(self) -> None:
        # Quem trata disso é `_wants_better`; esta função só olha cues.
        assert _encaixe_ruim(LyricsResult([], "texto"), 287.0) is False


class TestPreferSoTrocaPorAlgoClaramenteMelhor:
    def test_troca_quando_o_degrau_de_baixo_encaixa_muito_melhor(self) -> None:
        atual = _folha(17.3, 240.8)   # erro 46,2s
        melhor = _folha(17.4, 289.9)  # erro  2,9s
        assert _prefer(atual, melhor, 287.0) is melhor

    def test_NAO_troca_por_um_punhado_de_segundos(self) -> None:
        """A REGRESSÃO QUE A PRIMEIRA VERSÃO CAUSOU, presa aqui.

        "Silent Morning", vídeo de 331s. A primeira versão desta regra trocava
        sempre que o erro final fosse menor, e trocou uma folha que começa aos
        **42,7s** — onde começam as DUAS linhas que declaram 331s — por outra
        que acaba mais perto do fim mas começa aos **67,3s**. 25 segundos
        atrasada no primeiro verso, que é onde alguém repara.

        O último cue não identifica a gravação sozinho.
        """
        atual = _folha(42.7, 271.9)   # erro 59,1s — a CERTA
        outra = _folha(67.3, 298.9)   # erro 32,1s — acaba melhor, começa pior
        assert _prefer(atual, outra, 331.0) is atual, (
            "trocou por uma folha que acaba mais perto mas começa 25s depois — "
            "o último cue não identifica a gravação sozinho"
        )

    def test_sem_duracao_a_primeira_fica(self) -> None:
        atual = _folha(17.3, 240.8)
        outra = _folha(17.4, 289.9)
        assert _prefer(atual, outra, 0.0) is atual

    def test_timing_continua_a_vencer_texto_puro(self) -> None:
        # A regra mais antiga de todas não pode ter-se perdido.
        texto = LyricsResult([], "só texto")
        cues = _folha(17.4, 289.9)
        assert _prefer(texto, cues, 287.0) is cues


def test_a_escada_consulta_o_encaixe_em_cada_degrau() -> None:
    """⚠️ CALCULAR NÃO É USAR: a condição tem de chamar a função."""
    assert FONTE.count("_encaixe_ruim(found, duration)") >= 4, (
        "algum degrau da escada deixou de perguntar se o que já se tem encaixa "
        "— esse degrau volta a parar numa folha sincronizada que erra por muito"
    )


def test_o_limiar_e_o_mesmo_do_cliente() -> None:
    """A escada e o jogador têm de concordar sobre o que é um desencaixe."""
    assert _ENCAIXE_TOLERAVEL_SEGUNDOS == 30.0, (
        "o limiar saiu dos 30s que `autoAlign.WRONG_SHEET_SECONDS` usa no "
        "cliente — os dois lados passam a ter opiniões diferentes sobre a "
        "mesma folha"
    )
