"""Quem e o artista desta gravacao — a pergunta que destrava tres assercoes.

O QUE DEPENDE DELA
==================
O `subtitle` de uma faixa do YouTube e o nome do CANAL. Tres coisas o leem como
se fosse o artista: a ordenacao por fama (`_fame_score_of` procura a tabela do
artista), a rotacao entre artistas (`_spaced`), e o teto por artista do pool.

MEDIDO no pool de samba gravado em producao, o canal falha de dois jeitos:

    ClaraNunes / BezerraDaSilva / johnlennon    o nome existe, colado
    Indie Records / Cleo Costa / Laura Manuel   o canal NAO e o artista

Nos dois casos `performs_track` nao confirma e `artist_top_tracks` nao acha a
tabela. Com o nome resolvido, 5 de 5 casos testados passam nos dois.
"""

from __future__ import annotations

import pytest

from hearqa_ai.shared import artist_of_upload


class _Saida:
    def __init__(self, artist: str) -> None:
        self.artist = artist


class _Resultado:
    def __init__(self, artist: str) -> None:
        self.output = _Saida(artist)


class _AgenteFalso:
    def __init__(self, resposta: str | Exception) -> None:
        self.resposta = resposta
        self.perguntas: list[str] = []

    async def run(self, pergunta: str):
        self.perguntas.append(pergunta)
        if isinstance(self.resposta, Exception):
            raise self.resposta
        return _Resultado(self.resposta)


class TestONomeVoltaEscritoComoGenteEscreve:
    async def test_um_handle_colado_vira_o_nome_normal(self, monkeypatch) -> None:
        """O caso que trava tudo: `performs_track('ClaraNunes', ...)` BARRA e
        `performs_track('Clara Nunes', ...)` PASSA — medido, 4 de 4 handles."""
        agente = _AgenteFalso("Clara Nunes")
        monkeypatch.setattr(artist_of_upload, "_agent", lambda: agente)

        assert await artist_of_upload.artist_of(
            "Clara Nunes - Feira De Mangaio", "ClaraNunes"
        ) == "Clara Nunes"

    async def test_o_canal_e_o_titulo_vao_SEPARADOS(self, monkeypatch) -> None:
        """Dobrou a captura de lixo no juiz vizinho (40% -> 75%) pelo mesmo
        custo em falsos positivos, porque QUEM PUBLICOU decide a maioria dos
        casos dificeis. Reusa `recording_judge.label` em vez de montar um
        segundo formato que possa divergir dele."""
        agente = _AgenteFalso("Jorge Aragão")
        monkeypatch.setattr(artist_of_upload, "_agent", lambda: agente)

        await artist_of_upload.artist_of("Eu e você sempre", "Indie Records")

        pergunta = agente.perguntas[0]
        assert "Indie Records" in pergunta, "o canal nao foi mostrado"
        assert "Eu e você sempre" in pergunta, "o titulo nao foi mostrado"


class TestUmNomeErradoEPiorQueNenhum:
    async def test_a_abstencao_devolve_None(self, monkeypatch) -> None:
        """O prompt manda deixar vazio quando o titulo nao permite dizer. Um
        palpite entra num indice COMPARTILHADO que outros ouvintes leem."""
        monkeypatch.setattr(
            artist_of_upload, "_agent", lambda: _AgenteFalso("")
        )
        assert await artist_of_upload.artist_of("Falador passa mal", "Cleo Costa") is None

    async def test_uma_falha_do_modelo_tambem_devolve_None(
        self, monkeypatch
    ) -> None:
        """`None` cobre DOIS casos de proposito — "nao sei" e "cai" — porque o
        chamador deve tratar os dois igual: nao gravar nada. Um Groq 429 ja leu
        como "pool limpo" por uma hora inteira neste projeto."""
        monkeypatch.setattr(
            artist_of_upload, "_agent", lambda: _AgenteFalso(RuntimeError("429"))
        )
        assert await artist_of_upload.artist_of("Qualquer", "Canal") is None

    async def test_espacos_em_branco_nao_viram_nome(self, monkeypatch) -> None:
        monkeypatch.setattr(
            artist_of_upload, "_agent", lambda: _AgenteFalso("   ")
        )
        assert await artist_of_upload.artist_of("t", "c") is None


class TestUmaFaixaPorChamada:
    async def test_o_lote_pergunta_uma_de_cada_vez(self, monkeypatch) -> None:
        """Perguntar sobre uma LISTA custou 23 musicas reais de 152 contra 1 no
        juiz vizinho: um lote com um artista dominante rejeita o minoritario.

        Aqui o espelho seria pior — um lote de uma banda faria o modelo atribuir
        A ELA a faixa de outra, que e exatamente o bug que este modulo existe
        para consertar.
        """
        agente = _AgenteFalso("X")
        monkeypatch.setattr(artist_of_upload, "_agent", lambda: agente)

        await artist_of_upload.artists_of(
            [("t1", "c1"), ("t2", "c2"), ("t3", "c3")]
        )
        assert len(agente.perguntas) == 3, (
            "as faixas foram dobradas numa pergunta so"
        )

    async def test_a_ordem_e_preservada(self, monkeypatch) -> None:
        """O chamador casa nome com faixa por POSICAO — trocar a ordem
        atribuiria a musica de um artista a outro."""
        class _PorTitulo:
            async def run(self, pergunta: str):
                # `label` monta "CHANNEL: x\nTITLE: y" — devolve o titulo, para
                # que a asserção de ORDEM meça a ordem e nada mais.
                return _Resultado(pergunta.rsplit("TITLE:", 1)[-1].strip())

        monkeypatch.setattr(artist_of_upload, "_agent", lambda: _PorTitulo())
        got = await artist_of_upload.artists_of([("A", "c"), ("B", "c"), ("C", "c")])
        assert got == ["A", "B", "C"]

    @pytest.mark.parametrize("vazio", [[], None])
    async def test_lote_vazio_nao_chama_o_modelo(self, monkeypatch, vazio) -> None:
        def _proibido():
            raise AssertionError("chamou o modelo sem ter o que perguntar")

        monkeypatch.setattr(artist_of_upload, "_agent", _proibido)
        assert await artist_of_upload.artists_of(vazio or []) == []
