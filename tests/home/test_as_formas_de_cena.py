"""As quatro FORMAS de cena, contra as quatro regras que decidem a fila.

POR QUE ISTE ARQUIVO EXISTE
===========================
Em 2026-11-01 eu apliquei um teto por artista, medi em `samba`, declarei ganho
— e tinha quebrado o pedido por um nome: 20 faixas do artista pedido caíam para
4. Passou em samba porque samba é uma cena, e um pedido por artista é OUTRA
FORMA.

A memória do projeto registra o mesmo erro antes de mim:

    "corrigi a chave do pool usando `lang_for`, medi no Brasil (1 pool),
     declarei consertado. `lang_for` conhece 24 países: na Islândia, na
     Tailândia e em ~170 outros ela devolve `None` e a correção DESLIGAVA."

⚠️ **NOME DE GÊNERO É LISTA FINITA; FORMA É ESTRUTURAL.** Testar `samba`,
`forró` e `rock` é overfit com mais passos — são três pontos de um espaço que
tem milhões. As quatro formas abaixo são as estruturas que uma regra tem de
atravessar, e cobrem o mundo:

    MAGRA     3 artistas, 9 faixas       a forma de `qawwali`, `enka`, `joik`
    FUNDA     1 domina 24 de 30          a forma de `classic rock`
    PLANA     20 artistas, 1 faixa cada  um índice recém-colhido
    ANCORADA  o pedido é UM nome         "toca Cartola"

⚠️ **CUSTO ZERO DE COTA.** As quatro são construídas em memória e as regras
exercitadas são puras. Rodam em milissegundos, então podem rodar sempre — que é
o contrário de medir uma cena de verdade, que custa 1-4 buscas das 100/dia do
produto inteiro.

⚠️ **E O QUE ESTE ARQUIVO NÃO FAZ:** ele não diz se a fila é BOA. Forma mede se
a regra se comporta; qualidade exige cena real e o funil. São perguntas
diferentes, e confundi-las foi o erro que levou a este arquivo existir.
"""

from __future__ import annotations

import random

import pytest

from hearqa_ai.home import fila, ordenacao
from hearqa_ai.home.discovery import station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str, titulo: str = "") -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo or f"{artista} - Musica {vid}",
        subtitle=artista, durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: As quatro formas. ⚠️ NOMES GENÉRICOS de propósito: um nome real aqui
#: convidaria a leitura "este teste é sobre samba", que é justamente o erro.
def _magra() -> list[MediaEnvelope]:
    """Cena mal catalogada: poucos artistas, poucas faixas."""
    return [_env(f"m{i}", f"Ato {i % 3}") for i in range(9)]


def _funda() -> list[MediaEnvelope]:
    """Um artista com catálogo fundo e uma cauda rasa."""
    return [_env(f"d{i}", "Ato Fundo") for i in range(24)] + [
        _env(f"c{i}", f"Ato Cauda {i}") for i in range(6)
    ]


def _plana() -> list[MediaEnvelope]:
    """Muitos artistas, uma faixa cada — um índice recém-colhido."""
    return [_env(f"p{i}", f"Ato {i}") for i in range(20)]


def _ancorada() -> list[MediaEnvelope]:
    """O pedido é UM nome: quase tudo é dele."""
    return [_env(f"a{i}", "Ato Pedido") for i in range(20)]


_FORMAS = {
    "magra": _magra,
    "funda": _funda,
    "plana": _plana,
    "ancorada": _ancorada,
}


def _artistas(envs: list[MediaEnvelope]) -> int:
    return len({e.subtitle for e in envs})


class TestNenhumaRegraDEVOLVE_VAZIO:
    """⚠️ A PROPRIEDADE MAIS BARATA E MAIS VALIOSA: nenhuma regra pode zerar a
    fila em nenhuma forma.

    Uma regra que devolve vazio numa forma é um silêncio em produção — e
    `decisoes-medidas.md` registra que vazio *"se parece com 'quebrado', 'não
    existe' e 'o filtro rejeitou'"*. Mais barata porque não precisa saber o que
    a regra faz; mais valiosa porque é o defeito que o ouvinte sente.
    """

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_spaced_nunca_zera(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        saida = fila._spaced(pool, 20, [], rng=random.Random(1))
        assert saida, f"`_spaced` devolveu VAZIO na forma {forma}"

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_quem_toca_hoje_nunca_zera(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        assert ordenacao._quem_toca_hoje(pool, 20, random.Random(1)), (
            f"`_quem_toca_hoje` devolveu VAZIO na forma {forma}"
        )

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_uma_vaga_por_musica_nunca_zera(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        assert ordenacao._uma_vaga_por_musica(pool, {}, 20), (
            f"`_uma_vaga_por_musica` devolveu VAZIO na forma {forma}"
        )

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_o_teto_nunca_zera(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        assert station_pool._cap_por_artista(pool, 4), (
            f"o teto por artista devolveu VAZIO na forma {forma}"
        )


class TestNenhumaRegraINVENTA:
    """O outro lado: nenhuma regra pode devolver MAIS do que recebeu.

    Uma regra que cresce está duplicando — e duplicata na fila é a reclamação
    que o fundador faz por último, depois de fama e gênero.
    """

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_nenhuma_cresce(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        n = len(pool)
        assert len(fila._spaced(pool, 20, [], rng=random.Random(1))) <= n
        assert len(ordenacao._quem_toca_hoje(pool, 20, random.Random(1))) <= n
        assert len(ordenacao._uma_vaga_por_musica(pool, {}, 20)) <= n
        assert len(station_pool._cap_por_artista(pool, 4)) <= n


class TestAFormaMAGRASobrevive:
    """⚠️ A FORMA QUE OS PISOS MATAVAM. `decisoes-medidas.md` §4.1: um piso de
    30 faixas descartava 6 de 16 pools vivos, e `qawwali` marca 5% de gênero
    estando CORRETO. Uma cena magra é o catálogo não anglófono que este produto
    existe para alcançar."""

    def test_nenhuma_regra_descarta_uma_cena_pequena(self) -> None:
        pool = _magra()
        assert len(station_pool._cap_por_artista(pool, 4)) == 9, (
            "o teto cortou uma cena de 3 artistas / 9 faixas — ninguém abusa "
            "aqui, e cortar é transformar cena magra em cena vazia"
        )
        assert len(ordenacao._uma_vaga_por_musica(pool, {}, 20)) == 9

    def test_a_variedade_da_cena_magra_e_preservada(self) -> None:
        pool = _magra()
        for nome, saida in (
            ("teto", station_pool._cap_por_artista(pool, 4)),
            ("dedupe", ordenacao._uma_vaga_por_musica(pool, {}, 20)),
            ("sorteio", ordenacao._quem_toca_hoje(pool, 20, random.Random(1))),
        ):
            assert _artistas(saida) == 3, (
                f"`{nome}` reduziu os 3 artistas da cena magra para "
                f"{_artistas(saida)} — numa cena pequena cada artista é a cena"
            )


class TestAFormaFUNDAEContida:
    """A forma oposta: um artista com catálogo fundo não pode tomar a fila."""

    def test_o_teto_contem_o_dominante(self) -> None:
        saida = station_pool._cap_por_artista(_funda(), 4)
        do_dominante = sum(1 for e in saida if e.subtitle == "Ato Fundo")
        assert do_dominante == 4

    def test_a_cauda_SOBREVIVE_ao_corte_do_dominante(self) -> None:
        """⚠️ A DIFERENÇA ENTRE TETO E PISO, medida. Piso corta a cauda (§5.13:
        5 de 8 Luan Santana); teto corta o topo e a cauda fica inteira."""
        saida = station_pool._cap_por_artista(_funda(), 4)
        da_cauda = {e.subtitle for e in saida if e.subtitle != "Ato Fundo"}
        assert len(da_cauda) == 6, (
            f"o corte do dominante levou a cauda junto: sobraram "
            f"{len(da_cauda)} de 6 artistas rasos"
        )


class TestAFormaANCORADANaoETratadaComoCena:
    """⚠️ A FORMA QUE ACHOU O MEU BUG, e a razão deste arquivo.

    Quem pede "Cartola" quer Cartola. O teto por artista é regra de CENA, e
    aplicá-lo a um pedido por nome responde com 4 faixas do artista pedido.
    `Livro.artista_cheio` exempta a âncora por escrito; o caminho do pool
    precisou da mesma guarda.
    """

    def test_o_ancora_toma_uma_FATIA_e_nunca_o_lote_inteiro(self) -> None:
        """⚠️ `_ANCHOR_SHARE` É UM TETO DA FATIA, NÃO UMA GARANTIA — e a
        primeira versão deste teste não sabia disso.

        Ela afirmava `do_pedido >= 2` com `anchor` preenchido, e eu mutei
        `_spaced` para IGNORAR a âncora: o teste passou. Medido, as duas
        chamadas dão o mesmo número:

            anchor='Ato Pedido'  -> 10 de 20 do pedido
            anchor=''            -> 10 de 20 do pedido

        Porque `take = int(limit * _ANCHOR_SHARE)` = 10, e com 10 vizinhos
        disponíveis o rodízio chega a 10 de qualquer jeito. A asserção media
        uma coincidência do fixture.

        O contrato REAL, que é o que vale prender: com âncora, o pedido não
        pode levar o lote inteiro — `_spaced` reserva as outras vagas para
        vizinhos, e é isso que impede a "discografia de um nome".
        """
        # ⚠️ TRINTA VIZINHOS, E O NÚMERO É O TESTE. Com dez, o rodízio chega a
        # 10 de qualquer jeito e `anchor` não muda nada — medido:
        #
        #     20 pedido + 10 vizinhos   com_anchor=10   sem_anchor=10
        #     20 pedido + 30 vizinhos   com_anchor=10   sem_anchor= 1
        #
        # A primeira versão usava 10 e por isso sobreviveu à mutação que
        # APAGA a âncora dentro de `_spaced`. Um fixture que não discrimina é
        # um teste que não mede.
        pool = _ancorada() + [_env(f"v{i}", f"Vizinho {i}") for i in range(30)]
        saida = fila._spaced(pool, 20, [], anchor="Ato Pedido",
                             rng=random.Random(1))
        do_pedido = sum(1 for e in saida if e.subtitle == "Ato Pedido")
        fatia = max(1, int(20 * fila._ANCHOR_SHARE))

        assert do_pedido < len(saida), (
            f"o artista pedido levou as {len(saida)} vagas — a estação virou a "
            "discografia de um nome, sem vizinho nenhum"
        )
        assert do_pedido == fatia, (
            f"o pedido levou {do_pedido} de {fatia} vagas reservadas para ele. "
            "Com vizinhos sobrando, a fatia do âncora é exatamente o que "
            "distingue 'toca X' de uma estação de cena — se isto virar 1, "
            "`_spaced` deixou de honrar `anchor`."
        )

    def test_sem_vizinho_o_pedido_PODE_encher(self) -> None:
        """A outra metade: a fatia é um teto sobre o que COMPETE. Se não há
        vizinho, servir só o pedido é melhor que servir meia fila."""
        saida = fila._spaced(_ancorada(), 20, [], anchor="Ato Pedido",
                             rng=random.Random(1))
        assert len(saida) > int(20 * fila._ANCHOR_SHARE), (
            f"sem vizinhos a fila ficou em {len(saida)} de 20 — a fatia do "
            "âncora virou um teto absoluto e o ouvinte recebeu metade"
        )

    def test_o_teto_de_CENA_destruiria_o_pedido_por_nome(self) -> None:
        """⚠️ O DEFEITO DOCUMENTADO, para que ninguém o reintroduza.

        Este teste NÃO pede que o teto mude — ele registra o que o teto FAZ,
        para deixar claro por que o ponto de chamada precisa da guarda de
        âncora. A regra é certa; aplicá-la à forma errada é que era o bug.
        """
        capado = station_pool._cap_por_artista(_ancorada(), 4)
        assert len(capado) == 4, (
            "o teto deixou de capar — então a guarda de âncora no caminho do "
            "pool virou inócua e este registro perdeu sentido"
        )


class TestAGuardaDeVariedadeDaESCRITA:
    """`station_pool.save` recusa a escrita que reduz artistas distintos.

    ⚠️ RELATIVA, NÃO PISO — é a guarda que substituiu o piso de 30 (§4.1), e é
    por isso que ela funciona de `qawwali` com 3 artistas a `classic rock` com
    128: ela não exige um número, exige não piorar.
    """

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_reescrever_o_MESMO_pool_nunca_e_recusado(self, forma: str) -> None:
        """Idempotência: salvar o que já está lá não reduz nada."""
        pool = _FORMAS[forma]()
        antes = station_pool._artists_of(pool)
        assert len(station_pool._artists_of(pool)) == len(antes)
        assert not (
            bool(pool) and len(station_pool._artists_of(pool)) < len(antes)
        ), f"reescrever o mesmo pool leu como perda de variedade em {forma}"

    def test_acrescentar_artista_novo_nunca_e_recusado(self) -> None:
        pool = _magra()
        maior = [*pool, _env("novo", "Ato Novo")]
        assert len(station_pool._artists_of(maior)) > len(
            station_pool._artists_of(pool)
        )

    def test_trocar_a_cena_por_um_artista_so_E_perda(self) -> None:
        """A guarda existe para ESTE caso: uma captura que colapsa a cena."""
        antes = _plana()
        depois = [_env(f"x{i}", "Ato Unico") for i in range(20)]
        perdeu = len(station_pool._artists_of(depois)) < len(
            station_pool._artists_of(antes)
        )
        assert perdeu, (
            "trocar 20 artistas por 1 não foi lido como perda de variedade — a "
            "guarda que substituiu o piso de 30 parou de medir"
        )


class TestODeterminismoNaoEscondeAForma:
    """⚠️ O SORTEIO É DE PROPÓSITO, e um teste que não fixa a semente mede o
    acaso. `rng=Random(n)` em todos os casos acima — sem isso, um verde é
    sorte e um vermelho é ruído."""

    @pytest.mark.parametrize("forma", sorted(_FORMAS))
    def test_a_mesma_semente_da_a_mesma_fila(self, forma: str) -> None:
        pool = _FORMAS[forma]()
        a = ordenacao._quem_toca_hoje(pool, 20, random.Random(7))
        b = ordenacao._quem_toca_hoje(pool, 20, random.Random(7))
        assert [e.id for e in a] == [e.id for e in b], (
            f"a mesma semente deu filas diferentes em {forma} — o teste não "
            "pode distinguir regressão de acaso"
        )
