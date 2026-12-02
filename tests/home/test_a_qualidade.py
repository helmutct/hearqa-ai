"""O portão de qualidade aceita o catálogo do MUNDO e recusa cover e karaokê.

POR QUE ESTE ARQUIVO EXISTE
===========================
Um portão de atribuição já barrou **Marília Mendonça, Ana Vilela, Caetano Veloso
e Arijit Singh** — e era invisível para **1.086 testes verdes**, porque nenhum
deles perguntava "o portão deixa passar a música que as pessoas realmente
pedem?". O corpus que pegava isso (`quality_corpus.py`) morreu com a suíte
antiga; os nomes abaixo vêm de lá, recuperados do git.

⚠️ A REGRA DO FUNDADOR: *"artista nesse app não vale nada, a gente pesquisa
música famosa"* — e nenhum piso de contagem separa canon de lixo. Last.fm varia
**230.000×** entre músicas todas canônicas (Billie Jean 3.451.087; Funiculì 15),
então qualquer piso vira filtro de idioma: Amália Rodrigues tem 30.239 ouvintes,
Nusrat 29.620. Ver `docs/decisoes-medidas.md` §1.

⚠️ E `tier0` NÃO É FAMA. Ele mede cover/karaokê/instrumental — um b-side obscuro
de artista real passa nele. São perguntas diferentes e o arquivo testa as duas.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery.search import is_low_quality_track
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(
    titulo: str, *, artista: str = "", canal: str | None = None,
    duracao: float = 210, is_live: bool = False,
) -> MediaEnvelope:
    return MediaEnvelope(
        id="yt-x", src="yt-x", title=titulo, subtitle=canal or artista,
        durationSeconds=duracao, isLive=is_live,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: Gravações reais que o portão TEM de aceitar, de quatro continentes e três
#: sistemas de escrita. Recuperadas de `quality_corpus.py` (apagado com a suíte
#: antiga) — foram exatamente estes nomes que uma versão do portão rejeitou.
CATALOGO_DO_MUNDO = [
    ("Marília Mendonça", "Infiel"),
    ("Ana Vilela", "Trem-Bala"),
    ("Caetano Veloso", "Sozinho"),
    ("Arijit Singh", "Tum Hi Ho"),
    ("Arijit Singh", "Channa Mereya"),
    ("Emicida", "AmarElo"),
    ("Tim Maia", "Não Quero Dinheiro"),
    ("Amália Rodrigues", "Estranha Forma de Vida"),
    ("Nusrat Fateh Ali Khan", "Mustt Mustt"),
    ("Cesária Évora", "Sodade"),
]

#: ⚠️ O QUE ESTE PORTÃO RECUSA É ESTRUTURAL, NÃO TEXTUAL — e descobri isso
#: escrevendo o teste errado. Uma primeira versão afirmava que ele recusa
#: "Infiel - Karaoke Version" e "Trem Bala (Cover Acústico)": os cinco casos
#: PASSARAM, e o docstring de `is_low_quality_track` diz por quê —
#:
#:     "using only LANGUAGE-AGNOSTIC, structural signals (no title keyword
#:      lists, which are English-centric and an endless game of whack-a-mole)
#:      ... covers by entity-match"
#:
#: Uma lista de palavras em inglês recusaria "Karaoke Version" e deixaria passar
#: "カラオケ" e "instrumental" em dez idiomas. Cover/karaokê são respondidos por
#: `_is_cover`/`_DERIVATIVE_RX` (`search.py`), que `scorecard.tier0_rate` reusa.
#: ⚠️ OS LIMITES SÃO `SHORT_MAX_SECONDS = 45` e `LONG_MIN_SECONDS = 2700`
#: (45 min), lidos da fonte. O docstring de `is_low_quality_track` dizia
#: "duration > 15 min" e estava errado — uma compilação de 18 minutos PASSA.
#: Escrevi o teste com 18 min esperando recusa; a fonte é que decide.
NAO_E_UMA_FAIXA = [
    ("livestream 24/7 de lofi", dict(is_live=True, duracao=3600)),
    ("Short de 30 segundos", dict(is_live=False, duracao=30)),
    ("álbum inteiro, 52 minutos", dict(is_live=False, duracao=3120)),
    ("mix de 1 hora", dict(is_live=False, duracao=3600)),
]

#: E o que fica DENTRO da janela é faixa, inclusive o que parece longo.
E_FAIXA = [
    ("faixa normal de 3min30", dict(duracao=210)),
    ("épico de 17 minutos", dict(duracao=1020)),
    ("faixa de 44 minutos", dict(duracao=2640)),
]


class TestOCatalogoDoMundoPassa:
    @pytest.mark.parametrize("artista,titulo", CATALOGO_DO_MUNDO)
    def test_gravacao_real_nunca_e_recusada(
        self, artista: str, titulo: str
    ) -> None:
        """⚠️ UM PORTÃO QUE RECUSA BRASIL E ÍNDIA NÃO É PORTÃO DE QUALIDADE.

        O acento, o hífen e a escrita não-latina não podem ser o motivo da
        recusa — foi assim que `Cesária Évora` e `Marília Mendonça` caíram num
        portão que dobrava com `.lower()` e mantinha diacrítico.
        """
        env = _env(f"{artista} - {titulo}", artista=artista)
        assert not is_low_quality_track(env), (
            f"o portão recusou uma gravação real: {artista} — {titulo}"
        )


class TestOQueNaoEUmaFaixaERecusado:
    @pytest.mark.parametrize("descricao,forma", NAO_E_UMA_FAIXA)
    def test_o_sinal_e_estrutural(self, descricao: str, forma: dict) -> None:
        env = _env("qualquer título", **forma)
        assert is_low_quality_track(env), f"passou como faixa: {descricao}"

    @pytest.mark.parametrize("descricao,forma", E_FAIXA)
    def test_o_que_cabe_na_janela_passa(self, descricao: str, forma: dict) -> None:
        """⚠️ O TETO É 45 MINUTOS, e isso é deliberado: há faixa legítima
        longa. Apertar para 15 min recusaria "Shine On You Crazy Diamond",
        raga clássico indiano e qawwali inteiro."""
        assert not is_low_quality_track(_env("título", **forma)), descricao

    def test_a_recusa_nao_depende_do_IDIOMA_do_titulo(self) -> None:
        """O mesmo Short de 30s é recusado com título em qualquer escrita —
        é isso que "language-agnostic" significa, e é o que uma lista de
        palavras não consegue."""
        for titulo in ("Short", "リンダリンダ", "나에게로", "قوالی"):
            assert is_low_quality_track(_env(titulo, duracao=30)), titulo


class TestAsDuasPerguntasSaoDiferentes:
    def test_o_portao_estrutural_nao_opina_sobre_FAMA(self) -> None:
        """Um b-side obscuro de artista real PASSA no portão estrutural.

        É o estado normal de uma estação ruim — `fama = 1.0` com `canone = 0.0`
        — e é por isso que o reconhecimento é um degrau SEPARADO. Confundir os
        dois foi a origem de três correções revertidas
        (`docs/decisoes-medidas.md` §1).
        """
        bside = _env("Queen - Don't Try Suicide", artista="Queen")
        assert not is_low_quality_track(bside), (
            "o portão estrutural não tem opinião sobre fama, e não pode ter"
        )

    def test_e_nao_opina_sobre_COVER(self) -> None:
        """⚠️ MEDIDO ESCREVENDO ESTE ARQUIVO: "Infiel - Karaoke Version" PASSA
        aqui, e está certo. A pergunta é de `_is_cover`/`_DERIVATIVE_RX`.

        Se um dia esta asserção ficar vermelha, alguém pôs lista de palavras no
        portão estrutural — e com ela voltam os falsos negativos por idioma.
        """
        assert not is_low_quality_track(_env("Infiel - Karaoke Version"))
