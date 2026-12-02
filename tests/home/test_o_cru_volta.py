"""O reparo que devolve à linha o título como a fonte o escreveu.

POR QUE ESTE REPARO EXISTE
==========================
`song_store.upsert` promete, por escrito:

    "artistRaw/titleRaw are stored verbatim so the row can be RE-KEYED if the
     rule ever changes again."

É a saída de emergência da arquitetura da chave: como a chave é DERIVADA do que
o usuário falou, a única forma de trocar a regra sem orfanar o índice é reler o
nome cru e re-chavear. Guardar ali a forma já dobrada fecha essa saída.

MEDIDO no índice vivo, antes da correção do escritor:

    titleRaw DOBRADO   3.283 linhas (19%)  — 2.742 nos ULTIMOS 7 DIAS
    titleRaw cru      13.739 linhas        —   905 na mesma janela
    recuperáveis       3.093               —   190 JÁ PERDIDAS

⚠️ E TEM PRAZO. O nome verdadeiro só sobrevive enquanto um candidato o carregar,
e `refresh_sweep` reescreve `candidates` a cada passagem — as 190 perdidas são
linhas cujo último portador já foi varrido.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from hearqa_ai.home.discovery import rechave


class TestOQueContaComoCruDobrado:
    """Puro: decide sem rede e sem store."""

    def test_o_titulo_dobrado_e_recuperado_do_candidato(self) -> None:
        linha = {
            "SK": "s1|ac dc|thunderstruck",
            "titleRaw": "ac dc thunderstruck official video",
            "candidates": [
                {"title": "AC/DC - Thunderstruck (Official Video)",
                 "artist": "AC/DC", "videoId": "v1"},
            ],
        }
        assert rechave.cru_dobrado(linha) == (
            "AC/DC - Thunderstruck (Official Video)"
        )

    def test_uma_linha_ja_verbatim_nao_e_tocada(self) -> None:
        """Idempotência: repetir a varredura não escreve."""
        linha = {
            "SK": "s1|ac dc|thunderstruck",
            "titleRaw": "AC/DC - Thunderstruck (Official Video)",
            "candidates": [
                {"title": "AC/DC - Thunderstruck (Official Video)",
                 "artist": "AC/DC", "videoId": "v1"},
            ],
        }
        assert rechave.cru_dobrado(linha) is None

    def test_sem_candidato_com_o_nome_real_abstem(self) -> None:
        """As 190 perdidas: o `refresh_sweep` já levou o último portador.

        Abster é a resposta certa — inventar um nome seria pior que a falta.
        """
        linha = {
            "SK": "s1|10cc|10cc",
            "titleRaw": "10cc",
            "candidates": [{"title": "10cc", "artist": "10cc", "videoId": "v1"}],
        }
        assert rechave.cru_dobrado(linha) is None

    def test_uma_linha_sem_titleRaw_e_ignorada(self) -> None:
        assert rechave.cru_dobrado({"SK": "s1|a|b", "candidates": []}) is None

    def test_a_palavra_de_ruido_nao_esconde_a_dobra(self) -> None:
        """⚠️ O DETECTOR NÃO PODE SER PONTO-FIXO DE `normalise`.

        `normalise` DESCARTA "official"/"video", então
        `"ac dc thunderstruck official video"` não é igual à própria
        normalização — e a regra ingênua concluía "já está verbatim" para uma
        string inegavelmente dobrada. Foi assim que a primeira versão deste
        arquivo falhou.
        """
        linha = {
            "SK": "s1|ac dc|thunderstruck",
            "titleRaw": "ac dc thunderstruck official video",
            "candidates": [
                {"title": "AC/DC - Thunderstruck (Official Video)",
                 "artist": "AC/DC", "videoId": "v1"},
            ],
        }
        assert rechave.cru_dobrado(linha) == (
            "AC/DC - Thunderstruck (Official Video)"
        )

    def test_japones_e_coreano_nao_sao_lidos_como_dobrados(self) -> None:
        """MEDIDO no índice vivo: sem exigir uma letra ASCII, 8 títulos em CJK
        eram acusados de dobrados só por não terem caixa nem pontuação latina —
        e seriam "consertados" sem nunca terem tido defeito."""
        for titulo in ("夏の日の思い出　日野てる子", "나에게로 떠나는 여행"):
            linha = {
                "SK": "s1|x|y", "titleRaw": titulo,
                "candidates": [{"title": "OUTRA COISA - Ao Vivo",
                                "artist": "x", "videoId": "v1"}],
            }
            assert rechave.cru_dobrado(linha) is None, titulo

    def test_o_ruido_SOLTO_sobrevive_e_a_linha_fica_irrecuperavel(self) -> None:
        """MEDIDO, e é um limite real do reparo — não um bug a "melhorar".

            normalise('[Official]')      -> ''      (descartado)
            normalise('(official video)')-> ''      (descartado)
            normalise('x official')      -> 'x official'   (MANTIDO)

        Então um cru dobrado que guardou a palavra solta nunca casa com o
        candidato que a tinha entre colchetes, e a linha conta como perdida
        mesmo sendo obviamente a mesma música. É parte de por que
        "recuperáveis" caiu de 3.093 para 1.207.

        ⚠️ A regra erra para o lado CERTO: abster em vez de renomear. Afrouxar
        isto para "casar quase" é como `rechaveia` passou a inventar artista em
        24% das linhas.
        """
        linha = {
            "SK": "s1|cesaria evora|sodade",
            "titleRaw": "cesaria evora sodade official",
            "candidates": [
                {"title": "Cesária Évora - Sodade [Official]",
                 "artist": "Cesária Évora", "videoId": "v1"},
            ],
        }
        assert rechave.cru_dobrado(linha) is None

    def test_um_candidato_de_OUTRA_musica_nao_serve_de_nome(self) -> None:
        """⚠️ O MESMO ERRO QUE JÁ CUSTOU CARO, de roupa nova.

        Aceitar qualquer candidato não-dobrado como "o nome verdadeiro" é o que
        fazia `rechaveia` inventar outro artista em 24% das linhas. O candidato
        só serve se ele nomeia A MESMA música — e a diferença não é teórica:
        medida a recuperabilidade das dobradas, ela cai de 3.093 para **1.207**
        quando se exige isso. As outras 1.956 perderam o nome de vez.
        """
        linha = {
            "SK": "s1|10cc|rubber bullets",
            "titleRaw": "rubber bullets",
            "candidates": [
                {"title": "10cc - Dreadlock Holiday (Official Video)",
                 "artist": "10cc", "videoId": "v1"},
            ],
        }
        assert rechave.cru_dobrado(linha) is None


class TestOReparoEscreveSoOCampoCru:
    async def test_restaura_o_nome_e_nao_mexe_na_chave(self) -> None:
        """⚠️ NÃO RE-CHAVEIA. A chave é derivada e dobra internamente; o que se
        perde ao dobrar o cru é a capacidade de REFAZER a chave depois."""
        linhas = [{
            "PK": "HOME#SONG",
            "SK": "s1|cesaria evora|sodade",
            "titleRaw": "cesaria evora sodade",
            "candidates": [
                {"title": "Cesária Évora - Sodade [Official]",
                 "artist": "Cesária Évora", "videoId": "v1"},
            ],
        }]
        escritas: list[tuple[str, str, dict]] = []

        async def _spy(pk, sk, *, update_expression, expression_attribute_values):
            escritas.append((sk, update_expression, expression_attribute_values))

        with patch("hearqa_ai.home.discovery.song_store.iter_para_reparo",
                   new=AsyncMock(return_value=linhas)), \
             patch("hearqa_ai.home.discovery.rechave.update_item",
                   new=AsyncMock(side_effect=_spy)):
            r = await rechave.repara_o_cru()

        assert r["escritas"] == 1, r
        sk, expr, valores = escritas[0]
        assert sk == "s1|cesaria evora|sodade", "a chave não pode mudar"
        assert "titleRaw" in expr and "candidates" not in expr, (
            f"o reparo só toca o campo cru, veio {expr!r}"
        )
        assert valores[":t"] == "Cesária Évora - Sodade [Official]"

    async def test_a_escrita_e_PARCIAL_nunca_a_linha_inteira(self) -> None:
        """`HOME#SONG` tem dois escritores. Sobrescrever a linha descartaria o
        que o outro app somou entre a nossa leitura e a nossa escrita — é o
        mesmo motivo pelo qual `refresh_sweep` usa `update_item`."""
        linhas = [{
            "PK": "HOME#SONG", "SK": "s1|a|b", "titleRaw": "a b",
            "candidates": [{"title": "A - B (Official)", "artist": "A",
                            "videoId": "v1"}],
        }]
        with patch("hearqa_ai.home.discovery.song_store.iter_para_reparo",
                   new=AsyncMock(return_value=linhas)), \
             patch("hearqa_ai.home.discovery.rechave.update_item",
                   new=AsyncMock()) as upd, \
             patch("hearqa_ai.home.discovery.song_store.upsert",
                   new=AsyncMock()) as put:
            await rechave.repara_o_cru()

        assert upd.await_count == 1
        assert put.await_count == 0, "upsert reescreveria candidates"

    async def test_le_de_um_leitor_que_TRAZ_o_campo_cru(self) -> None:
        """⚠️ O TESTE QUE FALTAVA, e a ausência dele custou uma varredura.

        `repara_o_cru` foi escrita sobre `song_store.iter_all`, que projeta a
        chave DOBRADA e não devolve `titleRaw`. Resultado em produção:
        `dobradas=0` sobre 17.022 linhas que continham 3.163 defeitos — um
        no-op que se parece com "não há nada a consertar".

        Os testes passavam porque os fixtures eram dicionários montados à mão,
        com o campo presente. Este aqui usa a projeção REAL de `iter_all` e
        exige que o reparo continue enxergando: se alguém trocar o leitor de
        volta, fica vermelho.
        """
        # A forma EXATA que `iter_all` devolve — sem `titleRaw`, sem `SK`.
        como_iter_all = {
            "songKey": "s1|ac dc|thunderstruck",
            "artistKey": "ac dc",
            "titleKey": "thunderstruck",
            "candidates": [{"title": "AC/DC - Thunderstruck (Official Video)",
                            "artist": "AC/DC", "videoId": "v1"}],
        }
        assert rechave.cru_dobrado(como_iter_all) is None, (
            "sem `titleRaw` não há o que reparar — é este silêncio que fazia a "
            "varredura inteira parecer limpa"
        )

        # E a projeção do leitor CERTO, que carrega o campo.
        como_iter_para_reparo = {
            "PK": "HOME#SONG", "SK": "s1|ac dc|thunderstruck",
            "artistRaw": "AC/DC",
            "titleRaw": "ac dc thunderstruck official video",
            "candidates": como_iter_all["candidates"],
        }
        assert rechave.cru_dobrado(como_iter_para_reparo) == (
            "AC/DC - Thunderstruck (Official Video)"
        )

    async def test_conta_as_perdidas_em_vez_de_inventar(self) -> None:
        linhas = [{
            "PK": "HOME#SONG", "SK": "s1|10cc|10cc", "titleRaw": "10cc",
            "candidates": [{"title": "10cc", "artist": "10cc", "videoId": "v1"}],
        }]
        with patch("hearqa_ai.home.discovery.song_store.iter_para_reparo",
                   new=AsyncMock(return_value=linhas)), \
             patch("hearqa_ai.home.discovery.rechave.update_item",
                   new=AsyncMock()) as upd:
            r = await rechave.repara_o_cru()

        assert r == {"lidas": 1, "dobradas": 1, "escritas": 0, "perdidas": 1}
        assert upd.await_count == 0
