"""O teto por artista e o piso de 8 convivem — em QUALQUER forma de cena.

⚠️ POR QUE ESTE ARQUIVO EXISTE. Eu reportei ao fundador um "conflito entre duas
regras dele" e ia pedir que ele escolhesse:

    "não deixe um artista dominar"  pedia 7 faixas
    "piso de 8"                     pedia encher até 20

**Medido, o conflito é artefato de POOL FRIO e não existe acima de ~16
faixas.** Varrido em 18 cenas sorteadas do Last.fm (seed fixa, nenhuma das 5 do
banco local):

    pool de  6   3 de 18 cenas caem abaixo do piso
    pool de 10   3 de 18
    pool de 16   1 de 18
    pool de 20   ZERO
    pool de 30   ZERO

E o teto custa pouco: numa varredura das mesmas 18 cenas com pool de 10, o teto
de 4 entrega **9,0 faixas de 10 em média**, e só morde onde a cena é
genuinamente de um artista.

⚠️ E A ALTERNATIVA QUE EU IA PROPOR ERA PIOR, além de ser régua. Um "teto
relativo" (`ceil(pool/artistas)`) entrega **8,3 de 10** — menos que o teto
fixo — e introduz um número derivado do estado, que é a régua que esta base
recusou quatro vezes.

⚠️ A FORMA É COMUM, e era o risco de "prejudicar outros" que o fundador
apontou: em 22 cenas sorteadas, **11 são concentradas** (um artista com ≥25%
das 50 primeiras faixas) — Progressive rock 46%, death metal 42%, indie rock
42%. A decisão nunca foi sobre reggae.

⚠️ CUSTO ZERO DE COTA e sem rede: as formas abaixo são construídas em memória,
com nomes genéricos. A medição em cenas reais está em `decisoes-medidas §4.40`
e usa Last.fm (cacheado), nunca busca do YouTube.
"""

from __future__ import annotations

from collections import Counter

import pytest

from hearqa_ai.home.discovery import identity, policy, station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

#: O teto que `build_radio_batch` calcula para 20 vagas: `limit // 6`.
_TETO = 4
_VAGAS = 20


def _env(vid: str, artista: str, titulo: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=f"{artista} - {titulo}", subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _concentrada(total: int, fracao: float) -> list[MediaEnvelope]:
    """Um artista com `fracao` do pool, o resto espalhado.

    ⚠️ NOMES GENÉRICOS de propósito — `Ato Fundo` e não `Sublime`. Um nome real
    aqui convidaria a leitura "este teste é sobre reggae", que é o erro que
    `test_as_formas_de_cena` já documenta.
    """
    dominante = max(1, int(total * fracao))
    pool = [_env(f"d{i}", "Ato Fundo", f"Cancao D{i}") for i in range(dominante)]
    pool += [
        _env(f"o{i}", f"Ato {i}", f"Cancao {i}")
        for i in range(total - dominante)
    ]
    return pool


def _maior_artista(envs: list[MediaEnvelope]) -> int:
    c = Counter(identity.artist_key(e.subtitle or "") for e in envs)
    return c.most_common(1)[0][1] if c else 0


#: As concentrações medidas no mundo real — ver o cabeçalho. 46% é o pior caso
#: encontrado em 22 cenas sorteadas (Progressive rock).
_CONCENTRACOES = (0.25, 0.32, 0.42, 0.46)


class TestOTetoNuncaQuebraOPisoComPoolServivel:
    """⚠️ A propriedade que desfaz o "conflito": com pool de `_VAGAS`, o teto
    e o piso convivem em toda concentração medida no mundo real."""

    @pytest.mark.parametrize("fracao", _CONCENTRACOES)
    def test_pool_cheio_sobrevive_ao_teto(self, fracao: float):
        pool = _concentrada(_VAGAS, fracao)

        apos = station_pool._cap_por_artista(pool, _TETO)

        assert len(apos) >= policy.PISO_SERVIVEL, (
            f"com {fracao:.0%} de concentração e pool de {_VAGAS}, o teto "
            f"deixou {len(apos)} faixas — abaixo do piso de "
            f"{policy.PISO_SERVIVEL}. O conflito que eu reportei ao fundador "
            "voltaria a existir"
        )

    @pytest.mark.parametrize("fracao", _CONCENTRACOES)
    def test_e_nenhum_artista_domina(self, fracao: float):
        pool = _concentrada(_VAGAS, fracao)

        apos = station_pool._cap_por_artista(pool, _TETO)

        assert _maior_artista(apos) <= _TETO, (
            "um artista passou do teto — a regra 'uma playlist de uma banda "
            "só é ruim' deixou de valer"
        )


class TestOPoolFRIOEOUnicoCasoApertado:
    """Onde o conflito aparece — e por que não se conserta na seleção."""

    def test_pool_menor_que_o_piso_nao_tem_fila_de_vinte(self):
        """⚠️ Nenhuma regra de SELEÇÃO produz 8 faixas de um pool de 6. O
        conserto é BUSCA, e o gap já sabe o que comprar."""
        pool = _concentrada(6, 0.5)

        apos = station_pool._cap_por_artista(pool, _TETO)

        assert len(apos) <= 6, (
            "a seleção não pode inventar faixa que o pool não tem"
        )

    def test_o_teto_nao_zera_nem_o_pool_mais_concentrado(self):
        """A propriedade mais barata e mais valiosa: nunca devolver vazio."""
        for total in (1, 2, 5, 6, 10, 16, 20, 40):
            for fracao in (*_CONCENTRACOES, 1.0):
                pool = _concentrada(total, fracao)
                apos = station_pool._cap_por_artista(pool, _TETO)
                assert apos, (
                    f"pool de {total} com {fracao:.0%} de concentração virou "
                    "fila VAZIA"
                )

    def test_uma_cena_de_um_artista_so_nao_e_apagada(self):
        """⚠️ O caso extremo: 100% de um artista. O teto corta para o teto, e
        isso é o certo — mas não pode apagar a cena."""
        pool = _concentrada(20, 1.0)

        apos = station_pool._cap_por_artista(pool, _TETO)

        assert len(apos) == _TETO, (
            f"uma cena de um artista só devolveu {len(apos)} — o teto é "
            f"{_TETO}, e a resposta curta é honesta"
        )


class TestOTetoCustaPoucoOndeACenaEVariada:
    """O preço do teto, para que ele não seja aceito sem conta."""

    def test_cena_plana_nao_perde_nada(self):
        """Muitos artistas, uma faixa cada — um índice recém-colhido."""
        pool = [_env(f"p{i}", f"Ato {i}", f"Cancao {i}") for i in range(20)]

        apos = station_pool._cap_por_artista(pool, _TETO)

        assert len(apos) == 20, "o teto cortou uma cena que não repete artista"

    @pytest.mark.parametrize("fracao", (0.25, 0.32))
    def test_concentracao_moderada_perde_pouco(self, fracao: float):
        """As concentrações mais comuns do mundo real (25-32%)."""
        pool = _concentrada(_VAGAS, fracao)

        apos = station_pool._cap_por_artista(pool, _TETO)

        perdeu = _VAGAS - len(apos)
        assert perdeu <= 3, (
            f"o teto custou {perdeu} vagas numa concentração de {fracao:.0%}, "
            "que é o caso comum — custo alto no caso comum é troca ruim"
        )


class TestNadaDeNumeroNovo:
    """⚠️ A catraca: a alternativa que eu ia propor era régua, e pior."""

    def test_o_teto_nao_depende_do_TAMANHO_do_pool(self):
        """Um "teto relativo" (`ceil(pool/artistas)`) é um número derivado do
        estado — a régua que esta base recusou 4 vezes — e MEDIDO entrega 8,3
        de 10 contra 9,0 do teto fixo."""
        import ast
        import inspect
        import textwrap

        fonte = textwrap.dedent(
            inspect.getsource(station_pool._cap_por_artista)
        )
        arv = ast.parse(fonte)
        chamadas = {
            getattr(n.func, "id", None) or getattr(n.func, "attr", None)
            for n in ast.walk(arv)
            if isinstance(n, ast.Call)
        }
        assert "ceil" not in chamadas, (
            "o teto passou a ser derivado do tamanho do pool — é régua, e "
            "medido entrega MENOS que o teto fixo"
        )

    def test_o_piso_continua_sendo_o_do_policy(self):
        assert policy.PISO_SERVIVEL == 8
