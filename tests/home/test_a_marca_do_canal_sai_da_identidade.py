"""`strip_channel_branding`: o que é marca do canal sai, o que é NOME fica.

POR QUE ISTO EXISTE
===================
Esta função alimenta IDENTIDADE — `song_key`, `harvest` e `lastfm` a chamam
antes de cunhar chave. E o que ela dobra **não tinha teste nenhum**: três
formas funcionavam por disciplina, e um "simplifica essa regex" as removeria
em silêncio.

O custo de errar está registrado em `docs/decisoes-medidas.md §11`: um reparo de
chave em produção reescreveu 2.360 chaves e **1.956 linhas perderam o nome de
vez**. Chave de identidade é o lugar onde errar não se desfaz.

⚠️ E ERRAR TEM DOIS LADOS OPOSTOS, que é o motivo de o arquivo ter duas metades:

    dobrar de MENOS  o mesmo ato vira dois artistas, cada um com seu orçamento
                     de faixas no pool (medido: teto de 6 deixando passar 13)
    dobrar de MAIS   dois atos viram uma linha que ninguém mais separa

A segunda é irreversível, então a função é CONSERVADORA de propósito — o
docstring dela diz isso, e `KBS WORLD TV` é o exemplo que ela cita.

⚠️ O QUE FOI MEDIDO E RECUSADO: separar camelCase (`TheBeachBoysVEVO` →
`The Beach Boys`). Testado contra 20 nomes reais de artista, **mutilaria 10**:
`KoRn` → "Ko Rn", `OutKast` → "Out Kast", `DaBaby` → "Da Baby", `LiSA` →
"Li SA", `iLe` → "i Le", `MercyMe`, `TobyMac`, `DeadMau5`, `NxWorries`,
`YoungBoy`. Conserta um caso e quebra dez — não fazer é a decisão, e ela está
presa pelo teste `test_camelcase_NUNCA_e_separado` abaixo.

⚠️ E `TV` NUNCA SAI: `MTV` → "M", `Rede TV` → "Rede", `KBS WORLD TV` →
"KBS WORLD". São nomes, não marcas.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import identity

_dobra = identity.strip_channel_branding


class TestAMarcaDoCanalSAI:
    """As formas que a função remove. Cada uma era comportamento sem rede."""

    @pytest.mark.parametrize(
        ("canal", "esperado"),
        [
            ("Nome Do Ato Official", "Nome Do Ato"),
            ("Nome Do Ato Official Channel", "Nome Do Ato"),
            ("Nome Do Ato Official Music", "Nome Do Ato"),
            ("Nome Do Ato Official Video", "Nome Do Ato"),
            ("Nome Do Ato - Topic", "Nome Do Ato"),
            ("Nome Do Ato – Topic", "Nome Do Ato"),  # en dash
            ("NomeDoAtoVEVO", "NomeDoAto"),
            ("Nome Do Ato VEVO", "Nome Do Ato"),
        ],
    )
    def test_dobra_a_marca(self, canal: str, esperado: str) -> None:
        assert _dobra(canal) == esperado

    def test_o_sufixo_so_sai_no_FIM(self) -> None:
        """⚠️ `$` na regex, e isto importa: "Official Monsta X" é o nome de um
        canal cujo artista se chama Monsta X — tirar o prefixo mudaria o ato.
        """
        assert _dobra("Official Monsta X") == "Official Monsta X"

    def test_duas_grafias_do_mesmo_ato_dao_a_MESMA_chave(self) -> None:
        """⚠️ O EFEITO QUE INTERESSA AO PRODUTO, e não a string intermediária.

        É isto que faz o teto por artista do pool contar o ATO: sem a dobra,
        cada grafia ganha seu próprio orçamento de faixas (medido no pool de
        produção `s7|classic rock`: 32 "artistas" por rótulo contra 16 reais,
        com máximo de 13 faixas onde o teto era 6).
        """
        chaves = {
            identity.artist_key(_dobra(n))
            for n in ("Nome Do Ato", "Nome Do Ato Official",
                      "Nome Do Ato - Topic", "Nome Do Ato VEVO")
        }
        assert len(chaves) == 1, f"as grafias deram chaves diferentes: {chaves}"

    @pytest.mark.xfail(
        strict=True,
        reason="A GRAFIA COLADA DIVERGE DA ESPAÇADA, e o conserto óbvio já foi "
        "medido e recusado (ver `test_camelcase_NUNCA_e_separado`). Este "
        "xfail estrito é o marcador da dívida: no dia em que alguém "
        "resolver o fold sem mutilar `KoRn`, ele fica verde e AVISA.",
    )
    def test_a_grafia_COLADA_tambem_deveria_dar_a_mesma_chave(self) -> None:
        """⚠️ A DIVERGÊNCIA, MEDIDA NO BANCO VIVO — não é hipótese.

        `strip_channel_branding` tira o sufixo mas não separa o que ficou
        colado, então o mesmo ato vira DUAS identidades:

            ClaraNunesVEVO    -> 'claranunes'     contra 'clara nunes'
            luizgonzagaVEVO   -> 'luizgonzaga'    contra 'luiz gonzaga'
            BandaFalamansa    -> 'bandafalamansa' contra 'falamansa'

        ⚠️ `FagnerVEVO` NÃO diverge, e é isso que mostra a forma do defeito:
        ele atinge nome MULTI-PALAVRA, porque é só aí que o espaço perdido
        muda a chave. Um nome de uma palavra passa intacto.

        O CUSTO MEDIDO, com nome e número: no banco local `Luiz Gonzaga`
        existe nas duas grafias ao mesmo tempo — 5 faixas em `luiz gonzaga` e
        1 em `luizgonzaga`. O teto `MAX_POR_ARTISTA_GENERO` é 6, então o
        orçamento dele no pool virou **12 em vez de 6**: o cap conta rótulo,
        não ato. É exatamente o defeito que o teste acima prende para as
        grafias espaçadas, escapando pela colada.

        ⚠️ E O CONSERTO NÃO É SEPARAR camelCase. Já foi medido e recusado:
        mutilaria 10 de 20 nomes reais (`KoRn` → "Ko Rn", `DaBaby` → "Da
        Baby", `iLe` → "i Le"). Conserta um caso e quebra dez. Quem atacar
        isto precisa de um mecanismo que use o catálogo, não a grafia — e de
        medir antes quantas faixas do pool vivo caem no ramo `return channel`
        de `artist_of` (medido hoje: 0 de 33 rótulos do pool, 14 de 164 do
        índice, 2 atos de fato divididos).
        """
        chaves = {
            identity.artist_key(_dobra(n))
            for n in ("Nome Do Ato", "Nome Do Ato VEVO", "NomeDoAtoVEVO")
        }
        assert len(chaves) == 1, f"as grafias deram chaves diferentes: {chaves}"


class TestAsDuasFormasQueESCAPAVAM:
    """⚠️ AS DUAS LACUNAS MEDIDAS EM 2026-11-01, e a segunda é a que importa.

    Antes desta mudança:

        'Nome Official'   -> 'Nome'            dobrava
        'Nome Oficial'    -> 'Nome Oficial'    ESCAPAVA  <- pt-BR é locale do produto
        'NomeVEVO'        -> 'Nome'            dobrava
        'NomeOfficial'    -> 'NomeOfficial'    ESCAPAVA  <- sufixo colado

    A de `Oficial` é a séria: o produto serve pt-BR, e o limpador de TÍTULO da
    MESMA classe (`_TITLE_NOISE`) já conhecia `official|oficial` desde sempre —
    só o de CANAL não. Era assimetria entre dois irmãos, não uma decisão.
    """

    @pytest.mark.parametrize(
        ("canal", "esperado"),
        [
            # pt-BR, com espaço — a lacuna que o catálogo brasileiro sofre
            ("Nome Do Ato Oficial", "Nome Do Ato"),
            ("Nome Do Ato Oficial Channel", "Nome Do Ato"),
            # colado, sem espaço — o que `VEVO` já resolvia e `Official` não
            ("NomeDoAtoOfficial", "NomeDoAto"),
            ("NomeDoAtoOficial", "NomeDoAto"),
        ],
    )
    def test_agora_dobra(self, canal: str, esperado: str) -> None:
        assert _dobra(canal) == esperado

    def test_a_grafia_pt_da_a_mesma_chave_que_a_en(self) -> None:
        """O efeito no produto: `Ato Oficial` e `Ato Official` são o mesmo ato,
        e antes eram dois artistas com orçamentos separados no pool."""
        chaves = {
            identity.artist_key(_dobra(n))
            for n in ("Nome Do Ato", "Nome Do Ato Oficial",
                      "Nome Do Ato Official", "NomeDoAtoOficial")
        }
        assert len(chaves) <= 2, (
            f"grafias do mesmo ato ainda se separam: {chaves}"
        )


class TestONomeDoAtoFICA:
    """A metade irreversível: dobrar de mais junta dois atos para sempre."""

    @pytest.mark.parametrize(
        "canal",
        ["MTV", "Rede TV", "KBS WORLD TV", "NHK TV", "Rai TV", "TV Cultura"],
    )
    def test_TV_e_nome_nao_e_marca(self, canal: str) -> None:
        """⚠️ O exemplo que o próprio docstring da função cita. Um stripper
        ganancioso faria `MTV` → "M"."""
        assert _dobra(canal) == canal

    @pytest.mark.parametrize(
        "artista",
        ["KoRn", "OutKast", "DaBaby", "LiSA", "iLe", "MercyMe", "TobyMac",
         "DeadMau5", "NxWorries", "YoungBoy", "AC/DC", "ZZ Top", "SZA"],
    )
    def test_camelcase_NUNCA_e_separado(self, artista: str) -> None:
        """⚠️ A DECISÃO MEDIDA E RECUSADA, presa aqui para não ser retentada.

        Separar maiúscula interna resolveria `TheBeachBoysVEVO` → "The Beach
        Boys" e MUTILARIA estes nomes — 10 de 20 testados. O caso que ela
        resolveria é um canal; os que ela quebra são artistas.
        """
        assert _dobra(artista) == artista

    @pytest.mark.parametrize(
        "artista",
        ["Oficina G3", "Oficina Samba", "Officina Musicale", "Officium",
         "Oficial FC", "Of Monsters and Men", "Official"],
    )
    def test_nome_que_COMECA_com_oficial_nao_e_mutilado(
        self, artista: str
    ) -> None:
        """⚠️ O VIZINHO PERIGOSO da mudança de 2026-11-01.

        Acrescentar `Oficial` à regra criou um risco novo: nomes reais que
        CONTÊM a palavra ou um prefixo dela. `Oficina G3` é uma banda, e um
        padrão sem a âncora de fim (`$`) e sem a fronteira correta a cortaria
        em "Ofic". Testado antes de commitar: nenhum destes muda.

        E "Official" sozinho fica: um canal com esse nome não tem artista, e
        devolver vazio aqui seria perder o único rótulo que existe — diferente
        de "VEVO", onde o vazio é deliberado (ver o teste abaixo).
        """
        assert _dobra(artista) == artista

    def test_nome_sem_marca_passa_intacto(self) -> None:
        assert _dobra("Nome Do Ato") == "Nome Do Ato"

    def test_entrada_vazia_nao_explode(self) -> None:
        assert _dobra("") == ""
        assert _dobra(None) == ""  # type: ignore[arg-type]

    def test_a_marca_SOZINHA_vira_vazio_e_quem_chama_decide(self) -> None:
        """⚠️ COMPORTAMENTO DELIBERADO, documentado na própria função: um canal
        chamado só "VEVO" não tem nome de artista, e devolver vazio deixa o
        chamador escolher o fallback. Quem exibe usa `artist_of`, que tem a
        regra de "nunca mostrar linha em branco".
        """
        assert _dobra("VEVO") == ""
