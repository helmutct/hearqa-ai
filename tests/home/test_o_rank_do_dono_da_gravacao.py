"""O `rank` é procurado na tabela de quem GRAVOU, não de quem o upload credita.

O DEFEITO: uma faixa pode ter veredito `famosa` e `rank = -1` ao mesmo tempo.
`-1` significa "o artista tem tabela e esta gravação não está nela", e o
relatório lê isso como contradição — a faixa não conta como famosa. Medido nos
pools vivos, é a razão de **6 de 6** das que faltam no classic rock:

    Dire Straits - Sultans Of Swing (1978) TopPop   creditado a `TopPop`
    Sultans Of Swing (A Night In London 1996)       creditado a `Mark Knopfler`
    Canoas do Tejo                                  creditado a `treboratk`

A música É famosa; o rank estava sendo procurado na tabela errada.

⚠️ PROPOR E VERIFICAR — e os DOIS passos foram medidos necessários:

    propor      o modelo escolhe de uma LISTA FECHADA (os artistas do pool).
                `attribute.guess_artist`, que INVENTA o nome, errou 1 de 7 —
                "Canoas do Tejo" → `Carlos Paredes`, quando é Carlos do Carmo.
                E `track.search` do catálogo erra em canção homônima:
                "La Vie en Rose" → IZ*ONE, que `performs_track` APROVA porque
                a canção do IZ*ONE existe mesmo.
    verificar   o rank sai da tabela do artista PROPOSTO. Um palpite errado não
                tem a música na tabela dele, então não há rank e nada é gravado.

Medido ponta a ponta: 19 contradições, **5 recuperadas**, 14 abstenções, **zero
escritas erradas** — os dois erros do modelo (`Amália Rodrigues` para "O
pastor" e para "Fado Hilário") foram pegos pela verificação.

⚠️ NÃO É RÉGUA: nenhum piso de ouvintes, nenhum número-alvo, nenhuma lista de
artistas no prompt. `rank` continua sendo a posição dentro do catálogo do
PRÓPRIO artista; só a tabela consultada mudou.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import fame
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.shared import track_quality


def _env(vid: str, titulo: str, canal: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo, subtitle=canal,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: A faixa real que o fundador recebeu: a música é do Dire Straits, o upload
#: credita o canal `TopPop`.
_CREDITADA_AO_CANAL = _env(
    "a", "Dire Straits - Sultans Of Swing (1978) • TopPop", "TopPop"
)


@pytest.fixture
def _sem_rede(monkeypatch: pytest.MonkeyPatch):
    """Monta o cenário: o modelo propõe X, o catálogo tem a tabela de X."""
    def _com(proposto: str | None, tabela: dict[str, int]):
        async def _donos(titulos, artistas):
            return {0: proposto} if proposto else {}

        async def _tabela(nome: str, **_kw):
            return (
                [t for t, _i in sorted(tabela.items(), key=lambda p: p[1])]
                if nome == proposto else []
            )

        import hearqa_ai.shared.dono_da_gravacao as dono

        monkeypatch.setattr(dono, "donos_de", _donos)
        monkeypatch.setattr(fame, "artist_top_tracks", _tabela)
    return _com


class TestARecuperacao:
    @pytest.mark.asyncio
    async def test_o_rank_vem_da_tabela_de_quem_gravou(self, _sem_rede):
        _sem_rede("Dire Straits", {"Sultans of Swing": 0, "Money for Nothing": 1})
        chave = fame.chave_de(_CREDITADA_AO_CANAL)

        fora = await fame._rank_pelo_dono(
            [(chave, "famosa", _CREDITADA_AO_CANAL)],
            {chave.sk: {"verdict": "famosa", "nomeArtista": "TopPop"}},
        )

        assert fora, (
            "a música está na tabela do Dire Straits e nada foi recuperado — "
            "o rank continua procurado na tabela do canal"
        )
        _k, _v, rank = fora[0]
        assert rank == 0, f"o rank devia ser a posição real, e veio {rank}"


class TestAVerificacaoPegaOPalpiteErrado:
    """⚠️ A metade que impede uma escrita errada num índice sem TTL."""

    @pytest.mark.asyncio
    async def test_proposto_sem_a_musica_na_tabela_nao_grava(self, _sem_rede):
        """O erro real: `Amália Rodrigues` proposta para "O pastor"."""
        _sem_rede("Amalia Rodrigues", {"Uma Casa Portuguesa": 0, "Lisboa Antiga": 1})
        env = _env("b", "O pastor", "Madredeus & A Banda")
        chave = fame.chave_de(env)

        fora = await fame._rank_pelo_dono(
            [(chave, "famosa", env)], {chave.sk: {"verdict": "famosa"}}
        )

        assert fora == [], (
            "o proposto não tem esta música na tabela dele, e um rank foi "
            "gravado — é exatamente a escrita errada que a verificação impede"
        )

    @pytest.mark.asyncio
    async def test_o_modelo_que_abstem_nao_grava(self, _sem_rede):
        _sem_rede(None, {})
        chave = fame.chave_de(_CREDITADA_AO_CANAL)

        fora = await fame._rank_pelo_dono(
            [(chave, "famosa", _CREDITADA_AO_CANAL)],
            {chave.sk: {"verdict": "famosa"}},
        )

        assert fora == []

    @pytest.mark.asyncio
    async def test_o_proposto_sem_tabela_nao_grava(self, _sem_rede):
        """Sem tabela não há posição — e inventar uma seria régua."""
        _sem_rede("Artista Sem Tabela", {})
        chave = fame.chave_de(_CREDITADA_AO_CANAL)

        fora = await fame._rank_pelo_dono(
            [(chave, "famosa", _CREDITADA_AO_CANAL)],
            {chave.sk: {"verdict": "famosa"}},
        )

        assert fora == []

    @pytest.mark.asyncio
    async def test_o_modelo_fora_do_ar_nao_derruba_a_fila(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        async def _explode(titulos, artistas):
            raise RuntimeError("provedor fora do ar")

        import hearqa_ai.shared.dono_da_gravacao as dono

        monkeypatch.setattr(dono, "donos_de", _explode)
        chave = fame.chave_de(_CREDITADA_AO_CANAL)

        fora = await fame._rank_pelo_dono(
            [(chave, "famosa", _CREDITADA_AO_CANAL)],
            {chave.sk: {"verdict": "famosa"}},
        )

        assert fora == [], "falha de modelo deixa o rank como está"


class TestSoOMenosUmPedeAPergunta:
    """⚠️ CUSTO: a pergunta é só para a contradição, não para toda faixa."""

    @pytest.mark.asyncio
    async def test_quem_ja_tem_rank_bom_nao_e_perguntado(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        perguntou = []

        async def _donos(titulos, artistas):
            perguntou.append(titulos)
            return {}

        import hearqa_ai.shared.dono_da_gravacao as dono

        monkeypatch.setattr(dono, "donos_de", _donos)
        env = _env("c", "Queen - Bohemian Rhapsody", "Queen")
        chave = fame.chave_de(env)

        await fame.grava_o_rank_que_falta(
            [env], {id(env): chave},
            {chave.sk: {"verdict": "famosa", "rankNoArtista": 3}},
            {},
        )

        assert not perguntou, (
            "uma faixa com rank bom foi ao modelo — a pergunta é só para o -1"
        )

    @pytest.mark.asyncio
    async def test_o_menos_um_e_o_sinal(self):
        """O valor que marca 'não achei na tabela dele' tem de ser o mesmo que
        `_rank_na_tabela` grava, senão a condição nunca casa."""
        assert track_quality.MISSING_FROM_TABLE == -1


class TestACatraca:
    def test_a_lista_do_modelo_e_fechada(self):
        """⚠️ O que impede o overfit E a invenção: o prompt manda ESCOLHER da
        lista e responder -1, nunca inventar um nome."""
        from hearqa_ai.shared import dono_da_gravacao as mod

        assert "-1" in mod._PROMPT, (
            "o prompt não oferece a saída '-1', então o modelo é empurrado a "
            "escolher algum artista mesmo sem saber"
        )
        assert "NUMERADA" in mod._PROMPT

    def test_o_prompt_nao_nomeia_artista_nem_cena(self):
        from hearqa_ai.shared import dono_da_gravacao as mod

        proibidos = (
            "dire straits", "mark knopfler", "toppop", "madredeus",
            "carlos do carmo", "amália", "amalia", "classic rock",
            "fado", "forró", "forro", "sultans",
        )
        achados = [p for p in proibidos if p in mod._PROMPT.casefold()]
        assert not achados, f"o prompt nomeia {achados} — vira régua"

    def test_o_backfill_chama_a_recuperacao(self):
        import sys

        sys.path.insert(0, "tests")
        from ast_helpers import chama

        assert chama(fame.grava_o_rank_que_falta, "_rank_pelo_dono"), (
            "o backfill de rank não repara mais o -1: as faixas de música "
            "famosa creditadas ao canal voltam a não contar"
        )
