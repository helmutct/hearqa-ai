"""Não existe tag de GÊNERO por faixa — e por isso `genre_share` julga o artista.

O PROBLEMA ABERTO QUE ISTE ARQUIVO FECHA (como RECUSA medida)
=============================================================
A skill `station-quality-gate` registra a lacuna:

    ⚠️ `genre_share` julga o **artista**, não a faixa: Pabllo Vittar está na
    tag `forro` e "K.O." é hit dela, então uma música pop passa em todos os
    degraus. `track.gettoptags` não resolve — cobre 1 de 6 casos medidos, só
    rock anglófono.

MEDIDO DE NOVO EM 2026-11-01, contra a API real — e é PIOR que o registro:
**0 de 6**, não 1 de 6.

    Pabllo Vittar - K.O.                  VAZIO
    Ivete Sangalo - Festa                 VAZIO
    Luiz Gonzaga - Asa Branca             VAZIO
    Falamansa - Xote dos Milagres         VAZIO
    石川さゆり - 津軽海峡冬景色            VAZIO
    Nusrat Fateh Ali Khan - Allah Hoo     VAZIO

⚠️ E A CHAMADA FUNCIONA — conferido no mesmo minuto:

    Radiohead - Creep -> alternative, alternative rock, rock, indie, radiohead

Então não é a API estar fora, nem a chave: `track.getTopTags` simplesmente não
tem dado para catálogo não anglófono.

POR QUE ISTO ENCERRA A QUESTÃO, em vez de deixá-la "a fazer"
============================================================
Um portão de gênero POR FAIXA alimentado por `track.getTopTags` recusaria
Luiz Gonzaga, Falamansa, 石川さゆり e Nusrat — e aprovaria Radiohead. Isso é um
FILTRO DE IDIOMA, que é exatamente o que a invariante 2 proíbe e que este
projeto já rejeitou quatro vezes:

    "Qualquer piso vira filtro de idioma: Amália Rodrigues tem 30.239
     ouvintes; Nusrat, 29.620."

A alternativa honesta já está no produto e não é uma métrica: **ler os
títulos**. O relatório do `/hea-faixas` manda fazer isso por escrito, e a
razão está aqui.

⚠️ ESTE ARQUIVO NÃO CHAMA A REDE. A medição acima está registrada no
docstring como PROVENIÊNCIA; os testes abaixo prendem a CONSEQUÊNCIA no código,
a custo zero e sem depender de um provedor para passar.
"""

from __future__ import annotations

import inspect

import pytest

from hearqa_ai.home.discovery import scorecard as sc
from hearqa_ai.home.providers import lastfm
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

#: ⚠️ OS LIMIARES REAIS DA MÉTRICA, lidos do módulo e nunca copiados.
#:
#: Minha primeira versão usava 1-2 faixas e 1 artista na tag, e cinco testes
#: falharam — a métrica ABSTINHA, corretamente. `_MIN_FAIXAS` (8) e
#: `_TAG_MIN_LISTED` (20) são guardas de autoridade: uma amostra pequena não
#: autoriza conclusão, e uma tag com poucos artistas não é autoridade sobre o
#: que pertence a ela. Um fixture que os ignora mede a abstenção, não a regra.
_MIN_FAIXAS = sc._MIN_FAIXAS
_TAG_MIN_LISTED = sc._TAG_MIN_LISTED


def _tag_com_autoridade(principal: str) -> list[str]:
    """Uma lista de tag grande o suficiente para a métrica não se calar."""
    return [principal] + [f"Ato Da Tag {i}" for i in range(_TAG_MIN_LISTED)]


def _env(vid: str, artista: str, titulo: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo, subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestNaoHaPortaoDeGeneroPorFaixa:
    """A ausência é DELIBERADA, e este teste existe para que ela seja lida
    como decisão e não como esquecimento."""

    def test_o_provedor_NAO_expoe_tag_por_faixa(self) -> None:
        """⚠️ Se alguém acrescentar `track_top_tags`, este teste fica vermelho
        — e aí a medição do docstring tem de ser REFEITA antes de usá-la.

        Não é "nunca acrescente": é "não acrescente sem medir de novo". Em
        2026-11-01 o dado não existia para 6 de 6 casos não anglófonos.
        """
        assert not hasattr(lastfm, "track_top_tags"), (
            "`lastfm.track_top_tags` apareceu. Antes de alimentar um portão de "
            "gênero com ela, REFAÇA a medição: em 2026-11-01 ela devolvia "
            "VAZIO para Luiz Gonzaga, Falamansa, 石川さゆり e Nusrat, e tags "
            "para Radiohead — um filtro de idioma, que a invariante 2 proíbe."
        )

    def test_genre_share_julga_o_ARTISTA_e_declara_isso(self) -> None:
        """A assinatura diz a verdade: ela recebe `artistas_da_tag`, nunca
        faixas. Um leitor que espere gênero por faixa está lendo errado — e o
        nome do parâmetro é o que o avisa."""
        sig = inspect.signature(sc.genre_share)
        assert "artistas_da_tag" in sig.parameters, (
            f"`genre_share{sig}` deixou de declarar que julga o ARTISTA — o "
            "parâmetro é o único lugar onde essa limitação fica visível"
        )


class TestAConsequenciaNaFila:
    """O que a limitação CUSTA, afirmado para ninguém se surpreender."""

    def test_faixa_POP_de_artista_da_tag_passa(self) -> None:
        """⚠️ O CASO QUE NENHUMA MÉTRICA PEGA, e é por isso que o relatório
        manda ler os títulos.

        Um artista que o Last.fm associa à tag tem TODAS as faixas aprovadas,
        inclusive as de outro gênero. Este teste afirma o comportamento REAL —
        se um dia ele ficar vermelho, alguém resolveu o problema e o
        `/hea-faixas` pode parar de pedir leitura manual.
        """
        da_tag = _tag_com_autoridade("Ato Da Cena")
        fila = [
            _env(f"v{i}", "Ato Da Cena", f"Musica {i}")
            for i in range(_MIN_FAIXAS)
        ]
        m = sc.genre_share(fila, da_tag)
        assert m.valor == 1.0, (
            f"`genre_share` devolveu {m.valor} — se ela passou a distinguir "
            "FAIXA de ARTISTA, o problema aberto foi resolvido: refaça a "
            "medição do docstring e atualize a skill station-quality-gate"
        )

    def test_artista_FORA_da_tag_e_reprovado(self) -> None:
        """A metade que funciona: quem não está na tag não passa."""
        fila = [
            _env(f"v{i}", "Ato De Fora", f"Musica {i}")
            for i in range(_MIN_FAIXAS)
        ]
        m = sc.genre_share(fila, _tag_com_autoridade("Ato Da Cena"))
        assert m.valor == 0.0


class TestAAbstencaoProtegeACenaMagra:
    """⚠️ A GUARDA QUE TORNA A LIMITAÇÃO ACEITÁVEL.

    Sem tag com autoridade a métrica ABSTÉM, nunca reprova — *"`genero ——`
    significa que a tag não tem autoridade, não que a estação está ruim"*, e
    `qawwali` marca 5% estando correto. É isso que impede a limitação de virar
    o filtro de idioma que um portão por faixa seria.
    """

    def test_sem_lista_de_tag_a_resposta_e_NAO_SEI(self) -> None:
        fila = [_env(f"v{i}", "Ato A", f"M{i}") for i in range(_MIN_FAIXAS)]
        m = sc.genre_share(fila, [])
        assert m.valor is None, (
            f"sem autoridade da tag a métrica devolveu {m.valor} em vez de "
            "abstenção — zero leria como 'a estação não é do gênero', e "
            "apagaria toda cena que o Last.fm mal cataloga"
        )

    def test_fila_vazia_tambem_abstem(self) -> None:
        assert sc.genre_share([], ["Ato A"]).valor is None

    @pytest.mark.parametrize(
        "artista", ["石川さゆり", "Nusrat Fateh Ali Khan", "Mari Boine"]
    )
    def test_nome_nao_latino_nao_quebra_a_metrica(self, artista: str) -> None:
        """⚠️ A medição de 2026-11-01 usou estes três porque são o catálogo que
        o provedor mal cataloga — o mesmo que qualquer portão por faixa
        apagaria. A métrica tem de pelo menos NÃO EXPLODIR com eles."""
        fila = [_env(f"v{i}", artista, f"Musica {i}") for i in range(_MIN_FAIXAS)]
        m = sc.genre_share(fila, _tag_com_autoridade(artista))
        assert m.valor == 1.0, (
            f"a métrica falhou com {artista!r} — um nome não latino não pode "
            "ser pior tratado que um anglófono"
        )
