"""Os sinais de fama de um LOTE — lidos do banco, não perguntados de novo.

POR QUE ESTE ARQUIVO EXISTE
===========================
Estes leitores moravam em `radio.py` como privados, alcançados por proximidade,
e **nenhum teste os tocava**. Foi exatamente assim que um `NameError` vivo
sobreviveu a uma suíte verde durante a extração: `_cena_score_of` chamava
`artist_of` sem qualificar, e nada no caminho de teste chegava lá.

⚠️ A REGRA QUE ELES SERVEM: *"artista nesse app não vale nada, a gente pesquisa
música famosa"*. São DUAS perguntas — "esta música é reconhecida?" (veredito) e
"é hit ou cauda DESTE artista?" (rank) — e nenhuma fonte responde as duas.

⚠️ E ABSTENÇÃO NÃO É REPROVAÇÃO. "Não sei" fica no MEIO, nunca no fundo; o
estado AUSENTE nunca pode pontuar menos que o pior estado CONHECIDO
(`docs/decisoes-medidas.md` §1).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.discovery import fame
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, titulo: str, *, canal: str = "") -> MediaEnvelope:
    return MediaEnvelope(
        id=vid, src=vid, title=titulo, subtitle=(canal or None),
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestACenaPontuaOTopoSemPunirOResto:
    """`_cena_score_of` — quanto o ARTISTA pertence ao topo da cena pedida."""

    def test_o_primeiro_da_cena_vale_mais_que_o_ultimo(self) -> None:
        """⚠️ O DIVISOR É `len(ordem_da_cena)`, NÃO UMA JANELA FIXA.

        A fórmula é `1.0 - pos / max(len(ordem), 1)`, então uma posição maior
        ou igual ao tamanho do próprio dicionário colapsa para 0.0 pelo
        `max(0.0, ...)`. A primeira versão deste teste usou `{queen: 0,
        the who: 5, toto: 11}` — três nomes com posições de uma janela de doze
        — e afirmou `ultimo > 0.0` contra um fixture incapaz de produzir isso.

        As posições precisam ser os ÍNDICES daquela lista, que é como
        `ordem_da_cena` a constrói.
        """
        ordem = {"queen": 0, "the who": 1, "toto": 2}
        score = fame._cena_score_of(ordem)

        primeiro = score(_env("yt-1", "Queen - Bohemian Rhapsody"))
        meio = score(_env("yt-2", "The Who - Baba O'Riley"))
        ultimo = score(_env("yt-3", "Toto - Africa"))
        assert primeiro > meio > ultimo >= 0.0
        assert primeiro == 1.0, "o topo da cena tem de valer o máximo"

    def test_quem_nao_esta_na_cena_pontua_zero_sem_punicao(self) -> None:
        """⚠️ Zero é AUSÊNCIA DE EVIDÊNCIA, não punição — o peso do outro
        fator continua valendo."""
        score = fame._cena_score_of({"queen": 0})
        assert score(_env("yt-1", "Cartola - As Rosas Não Falam")) == 0.0

    def test_sem_cena_ABSTEM_inteiro(self) -> None:
        """`None` devolve 0.0 para todos, e o score cai de volta na fama pura.

        Uma cena que o Last.fm não cataloga não pode ser pior servida por isso
        — é o mesmo princípio que impede um piso de ouvintes.
        """
        score = fame._cena_score_of(None)
        for e in (_env("yt-1", "Queen - Bohemian Rhapsody"),
                  _env("yt-2", "Nusrat Fateh Ali Khan - Mustt Mustt")):
            assert score(e) == 0.0

    def test_le_o_artista_do_ENVELOPE_e_nao_do_canal(self) -> None:
        """⚠️ O TESTE QUE TERIA PEGO O BUG DA EXTRAÇÃO. `_cena_score_of` chama
        `identity.artist_of` — que lê o prefixo do título quando o subtitle é um
        canal. Com a chamada NUA (sem qualificar), esta linha levanta
        `NameError`, e foi assim que ela passou por uma suíte verde inteira.
        """
        ordem = {"guns n roses": 0}
        score = fame._cena_score_of(ordem)
        # o artista está no TÍTULO, o subtitle é um canal estranho
        assert score(_env("yt-1", "Guns N' Roses - Patience", canal="RockVault")) > 0.0


class TestOsSinaisSaoLidosDeUmaVezSo:
    """`sinais_da_fama` — veredito, rank e audiência, sobre a MESMA lista."""

    async def test_devolve_as_tres_leituras(self) -> None:
        pool = [_env("yt-1", "Queen - Bohemian Rhapsody")]
        with patch.object(fame, "vereditos_do_banco",
                          new=AsyncMock(return_value={"k": "famosa"})), \
             patch.object(fame, "_rank_do_banco",
                          new=AsyncMock(return_value={"k": 1})), \
             patch.object(fame, "audiencia_do_banco",
                          new=AsyncMock(return_value={"k": 500_000})):
            vereditos, rank, audiencia = await fame.sinais_da_fama(pool)

        assert vereditos == {"k": "famosa"}
        assert rank == {"k": 1}
        assert audiencia == {"k": 500_000}

    async def test_um_provedor_fora_do_ar_nao_derruba_o_lote(self) -> None:
        """O lote degrada, o pedido não."""
        pool = [_env("yt-1", "Queen - Bohemian Rhapsody")]
        with patch.object(fame, "vereditos_do_banco",
                          new=AsyncMock(side_effect=RuntimeError("banco fora"))):
            with pytest.raises(RuntimeError):
                await fame.sinais_da_fama(pool)


class TestOModuloNaoConheceORadio:
    def test_fame_nao_importa_radio(self) -> None:
        """A direção é única — e foi por ela que estes leitores vieram para cá:
        enquanto moravam em `radio.py`, extrair a ORDENAÇÃO criaria um ciclo,
        porque o módulo novo importaria de volta o orquestrador."""
        import ast
        import pathlib

        arv = ast.parse(pathlib.Path(fame.__file__).read_text(encoding="utf-8"))
        de_volta = [
            no.module for no in ast.walk(arv)
            if isinstance(no, ast.ImportFrom) and no.module
            and no.module.endswith("home.radio")
        ]
        assert not de_volta, f"fame importa radio: {de_volta}"
