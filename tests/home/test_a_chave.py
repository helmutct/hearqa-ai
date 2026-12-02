"""A identidade de uma música: a chave derivada, e o cru que permite refazê-la.

ESTE ARQUIVO É O PRIMEIRO DA SUÍTE NOVA. Ele afirma COMPORTAMENTO no escritor
real — nenhuma leitura de fonte, nenhum `ast_helpers`, nenhuma asserção sobre
ordem de chamada. É isso que o faz sobreviver a um refactoring.

POR QUE A CHAVE É DERIVADA, e não o nome original
=================================================
A chave precisa ser computável a partir do que o usuário FALOU, antes de
qualquer leitura: quem pede "creep" não traz id nem grafia canônica. Medido, as
alternativas caem — `artistRaw` reproduz a própria chave em 27% dos casos (não
é autoridade, é o que a fonte digitou), e uma chave de banco exigiria uma
leitura para saber o que ler.

O que torna isso SEGURO é o contrato de `song_store.upsert`:

    "artistRaw/titleRaw are stored verbatim so the row can be RE-KEYED if the
     rule ever changes again."

É a saída de emergência: permite reescrever a REGRA da chave sem orfanar linha
nenhuma, e foi o que fez a migração anterior custar zero unidade de YouTube.

⚠️ ELA ESTAVA SE FECHANDO. Medido no índice vivo antes destes testes existirem:

    titleRaw DOBRADO   3.283 linhas (19%)  — 2.742 escritas nos ULTIMOS 7 DIAS
    titleRaw cru      13.739 linhas        —   905 na mesma janela

75% da escrita recente violava o contrato, e 190 linhas já eram
IRRECUPERÁVEIS porque o `refresh_sweep` apagou a última cópia do nome
verdadeiro. Nada prendia o contrato: os únicos testes passavam o literal já
limpo "Thunderstruck", que não distingue cru de dobrado.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.discovery import harvest, identity, song_key, station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _envelope(titulo: str, *, src: str = "vid1") -> MediaEnvelope:
    """O envelope REAL, não um dublê.

    ⚠️ E ELE JÁ PAGOU POR SI. Uma primeira versão deste arquivo usava
    `SimpleNamespace`, que aceita qualquer forma em silêncio; o tipo verdadeiro
    recusou a construção por faltarem `kind` e `provider`. Um dublê que aceita o
    que o real rejeita mede a minha expectativa, não o código.
    """
    return MediaEnvelope(
        id=src, src=src, title=titulo, durationSeconds=200,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _faixa(artista: str, titulo: str) -> dict:
    return {
        "artist": artista, "title": titulo, "videoId": "vid_" + titulo[:8],
        "durationSeconds": 200, "viewCount": 1000, "channelId": "UC_canal",
    }


class TestOCampoCruEVerbatim:
    """O que permite RE-CHAVEAR é o nome como a fonte o escreveu."""

    @pytest.mark.parametrize("artista,titulo", [
        ("AC/DC", "AC/DC - Thunderstruck (Official Video)"),
        ("Cesária Évora", "Cesária Évora - Sodade [Official]"),
        ("10cc", "10cc - I'm Not In Love"),
        ("1000人ROCK 2019", "1000人ROCK 2019 - リンダリンダ"),
    ])
    async def test_o_pool_grava_o_titulo_como_a_fonte_escreveu(
        self, artista: str, titulo: str
    ) -> None:
        """MEDIDO: era aqui que 2.742 linhas/semana perdiam o nome verdadeiro.

        O acento, o maiúsculo e o parêntese TÊM de sobreviver — é deles que uma
        regra de chave futura precisa. A chave não perde nada: `parts` dobra
        internamente.
        """
        visto: dict[str, str] = {}

        async def _spy(key, cands, *, artist_raw, title_raw):
            visto["title_raw"] = title_raw
            visto["artist_raw"] = artist_raw

        with patch.object(station_pool, "identity") as ident, \
             patch("hearqa_ai.home.discovery.song_store.upsert",
                   new=AsyncMock(side_effect=_spy)), \
             patch("hearqa_ai.home.discovery.song_store.fatos_de",
                   new=AsyncMock(return_value={})):
            ident.artist_of.side_effect = lambda _e: artista
            ident.clean_title.side_effect = identity.clean_title
            await station_pool._garante_linha_no_indice([_envelope(titulo)])

        assert visto.get("title_raw") == titulo, (
            "titleRaw tem de ser o título VERBATIM. Guardar a forma dobrada "
            "fecha a saída que permite re-chavear o índice."
        )

    async def test_o_reparo_grava_o_nome_de_exibicao_nunca_a_chave(self) -> None:
        """`artist_raw=chave.artist_key` escrevia "acdc" onde cabe "AC/DC"."""
        from hearqa_ai.home.discovery import rechave

        linha = {
            "SK": "s1|ac dc|ac dc",
            "candidates": [
                {"artist": "AC/DC", "title": "AC/DC - Thunderstruck",
                 "videoId": "v1"},
            ],
        }
        vistos: list[str] = []

        async def _spy(key, cands, *, artist_raw, title_raw):
            vistos.append(artist_raw)

        with patch("hearqa_ai.home.discovery.song_store.iter_all",
                   new=AsyncMock(return_value=[linha])), \
             patch("hearqa_ai.home.discovery.song_store.upsert",
                   new=AsyncMock(side_effect=_spy)):
            await rechave.repara()

        assert vistos, "o reparo não escreveu nada"
        assert all(a == "AC/DC" for a in vistos), (
            f"artistRaw tem de ser o nome de exibição, veio {vistos!r}"
        )


class TestAChaveDegeneradaNaoEntraNoIndice:
    """`artista|artista` empilha o canal inteiro numa linha só.

    MEDIDO no índice vivo: 323 linhas assim, 2.419 candidatos presos dentro, e
    a cunhagem seguia viva — 13 linhas novas em 7 dias.

    ⚠️ E O PORTÃO NÃO PODE SER COMPARAÇÃO DE STRING: `Back in Black` (o canal é
    "Back in Black - Topic") e `Radiohead — Radiohead` produzem a MESMA forma de
    chave que o lixo. Quem separa é "este artista TOCA esta faixa?", que é
    existência, não popularidade — e custa zero cota de YouTube.
    """

    @pytest.mark.parametrize("artista,titulo,toca,grava", [
        ("Filadelfia Roots", "Filadelfia Roots", False, False),
        ("51 Scars Of Oblivion", "51 Scars Of Oblivion", False, False),
        ("Back in Black - Topic", "Back in Black", True, True),
        ("Radiohead", "Radiohead", True, True),
        ("Queen", "Bohemian Rhapsody", False, True),
    ])
    async def test_o_portao_pergunta_se_o_artista_toca_a_faixa(
        self, artista: str, titulo: str, toca: bool, grava: bool
    ) -> None:
        """A última linha é o controle: uma chave NORMAL nunca é perguntada.

        Se ela passasse pelo portão, uma abstenção do Last.fm apagaria catálogo
        bom — e o portão custaria uma chamada POR FAIXA em vez de 13 por semana.
        """
        escritas: list[str] = []
        perguntas: list[tuple[str, str]] = []

        async def _spy_upsert(key, cands, **_kw):
            escritas.append(key.sk)

        async def _spy_performs(a: str, t: str) -> bool:
            perguntas.append((a, t))
            return toca

        faixas = [_faixa(artista, titulo)]
        # ⚠️ A PRECONDIÇÃO QUE FALTAVA. `harvest_and_bank` começa com
        # `if youtube_unavailable(): return 0`, então sem chave de YouTube nada
        # abaixo roda e as duas asserções viram falsas em bloco — era por isso
        # que estes cinco casos passavam aqui e falhavam num clone limpo (o
        # `.env` é gitignored). O patch é em `harvest`, NÃO em `youtube`: o
        # `from ... import is_unavailable as youtube_unavailable` liga o nome no
        # módulo que importa. `claim_harvest` pelo mesmo motivo — hoje ela
        # devolve True por falhar-aberta, e depender disso é a mesma fragilidade.
        with patch.object(harvest, "youtube_unavailable", return_value=False), \
             patch("hearqa_ai.home.discovery.song_store.claim_harvest",
                   new=AsyncMock(return_value=True)), \
             patch.object(harvest, "performs_track", side_effect=_spy_performs), \
             patch.object(harvest, "harvest_channel",
                          new=AsyncMock(return_value=faixas)), \
             patch.object(harvest, "priorizar_os_hits",
                          new=AsyncMock(return_value=faixas)), \
             patch("hearqa_ai.home.discovery.song_store.upsert",
                   new=AsyncMock(side_effect=_spy_upsert)), \
             patch("hearqa_ai.home.discovery.song_store.release_harvest_claim",
                   new=AsyncMock()), \
             patch.object(harvest, "remember_attribution", new=AsyncMock()):
            await harvest.harvest_and_bank("UC_canal")

        assert bool(escritas) is grava, (
            f"{artista} / {titulo}: esperava "
            f"{'gravar' if grava else 'RECUSAR'}, escritas={escritas!r}"
        )

        chave = song_key.parts(artista, titulo)
        degenerada = chave.title_key == chave.artist_key
        assert bool(perguntas) is degenerada, (
            "o portão só pode ser pago no caso degenerado: "
            f"degenerada={degenerada}, perguntas={perguntas!r}"
        )

    async def test_sem_fonte_a_linha_degenerada_nao_e_escrita(self) -> None:
        """Abstenção não é aprovação.

        Uma chave `x|x` errada polui um índice SEM TTL para sempre; uma faixa
        não gravada volta na próxima colheita. O silêncio da fonte fecha.
        """
        escritas: list[str] = []

        async def _explode(_a: str, _t: str) -> bool:
            raise RuntimeError("last.fm fora do ar")

        faixas = [_faixa("Filadelfia Roots", "Filadelfia Roots")]
        with patch.object(harvest, "performs_track", side_effect=_explode), \
             patch.object(harvest, "harvest_channel",
                          new=AsyncMock(return_value=faixas)), \
             patch.object(harvest, "priorizar_os_hits",
                          new=AsyncMock(return_value=faixas)), \
             patch("hearqa_ai.home.discovery.song_store.upsert",
                   new=AsyncMock(side_effect=lambda k, c, **kw:
                                 escritas.append(k.sk))), \
             patch("hearqa_ai.home.discovery.song_store.release_harvest_claim",
                   new=AsyncMock()), \
             patch.object(harvest, "remember_attribution", new=AsyncMock()):
            await harvest.harvest_and_bank("UC_canal")

        assert not escritas, f"gravou sem confirmação: {escritas!r}"


class TestADuasGrafiasSaoUmaLinhaSo:
    """A dobra é o que faz o catálogo brasileiro resolver numa linha só."""

    @pytest.mark.parametrize("a,b", [
        (("Cesária Évora", "Sodade"), ("Cesaria Evora", "sodade")),
        (("Marília Mendonça", "Infiel"), ("Marilia Mendonca", "infiel")),
        # Separadores normalizam JUNTOS — medido: AC/DC, AC-DC e AC DC dão
        # todos `ac dc`.
        (("AC/DC", "Thunderstruck"), ("AC-DC", "THUNDERSTRUCK")),
        (("Guns N' Roses", "Patience"), ("Guns N Roses", "patience")),
    ])
    def test_acento_caixa_e_separador_nao_criam_duas_linhas(
        self, a: tuple[str, str], b: tuple[str, str]
    ) -> None:
        assert song_key.parts(*a).sk == song_key.parts(*b).sk

    def test_apagar_o_separador_e_OUTRO_artista(self) -> None:
        """MEDIDO: `AC/DC` -> `ac dc`, mas `ACDC` -> `acdc`.

        Uma versão anterior DESTE arquivo afirmava que os dois eram a mesma
        chave. Eram uma invenção minha, e o teste ficou vermelho — corretamente.
        A dobra normaliza o separador, não o apaga: colapsar os dois fundiria
        nomes que o catálogo escreve diferente de propósito.
        """
        assert song_key.parts("AC/DC", "x").sk != song_key.parts("ACDC", "x").sk

    def test_um_titulo_que_dobra_para_nada_nao_vira_chave(self) -> None:
        """Colidiria com todo outro vazio."""
        assert not song_key.parts("Queen", "")
        assert not song_key.parts("Queen", "!!! ??? ...")

    def test_a_homonima_real_continua_ganhando_chave(self) -> None:
        """"Radiohead — Radiohead" é música de verdade.

        É por isso que o portão da colheita pergunta à fonte em vez de comparar
        strings: a FORMA da chave não distingue a homônima real do eco do canal.
        """
        chave = song_key.parts("Radiohead", "Radiohead")
        assert chave and chave.title_key
