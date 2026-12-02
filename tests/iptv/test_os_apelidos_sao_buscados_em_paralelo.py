"""O trilho de esportes serializava uma chamada de modelo por time.

O DEFEITO, medido contra produção
=================================
O fundador perguntou por que a tela inicial demora ~7 s. `live_now_for_user`
resolvia os apelidos dos times assim::

    alias_sets = [set(await team_aliases(t)) for t in (teams or [])[:24]]

Um `await` DENTRO de uma list comprehension — a ÚNICA ocorrência desse padrão
no serviço inteiro. `team_aliases` custa uma leitura do DynamoDB e, quando o
time ainda não foi visto, UMA CHAMADA DE LLM::

    6 times, sequencial (como estava)   4289 ms
    6 times, em paralelo                 332 ms
    um time NÃO cacheado, sozinho    763-1110 ms

⚠️ O CUSTO CRESCIA COM O ENGAJAMENTO. Serializado, o teto de 24 times permitia
~20 s só neste laço: quanto MAIS times o usuário segue, mais lenta a página
dele — e o pior caso é o primeiro carregamento, quando nenhum apelido está
cacheado.

⚠️ E A LINHA IMEDIATAMENTE ACIMA JÁ FAZIA CERTO
===============================================
`live_now_for_source` roda com `asyncio.gather` uma linha antes, e o
pré-aquecimento em `prefs/router.py` também. A forma paralela era conhecida e
usada nos dois vizinhos; só este laço ficou de fora. Não era uma decisão de
desenho — era um descuido, e nada o cobria.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from hearqa_ai.iptv import live_now


class TestOsApelidosNaoSaoSerializados:
    @pytest.mark.asyncio
    async def test_os_times_sao_resolvidos_ao_MESMO_TEMPO(self, monkeypatch) -> None:
        """⚠️ MEDE A SOBREPOSIÇÃO, não o relógio.

        Um teste de duração ("levou menos de X ms") mede a máquina — este app
        nem está em produção, e cronometrar um laptop já levou a conclusões
        erradas neste repositório. O que é ESTRUTURAL e verdadeiro em qualquer
        máquina: se as chamadas correm juntas, todas começam antes de qualquer
        uma terminar.
        """
        em_voo = 0
        pico = 0

        async def _aliases(team: str) -> list[str]:
            nonlocal em_voo, pico
            em_voo += 1
            pico = max(pico, em_voo)
            await asyncio.sleep(0.01)  # o modelo/DynamoDB suspendem aqui
            em_voo -= 1
            return [live_now._norm(team)]

        monkeypatch.setattr(live_now, "team_aliases", _aliases)
        monkeypatch.setattr(
            live_now, "list_user_sources", _fonte_unica,
        )
        monkeypatch.setattr(
            live_now, "live_now_for_source", _um_evento,
        )

        await live_now.live_now_for_user("u1", ["Flamengo", "Palmeiras", "Santos"])

        assert pico == 3, (
            f"pico de {pico} chamada(s) simultânea(s) para 3 times — os apelidos "
            "estão sendo resolvidos em SÉRIE, e cada time não cacheado custa uma "
            "chamada de modelo (~800-1100 ms medidos)"
        )

    @pytest.mark.asyncio
    async def test_cada_time_continua_casado_com_os_APELIDOS_DELE(
        self, monkeypatch
    ) -> None:
        """⚠️ O QUE O PARALELISMO PODERIA QUEBRAR, e por isso é asserido.

        `is_team_match` compara os lados da partida contra estes conjuntos. Se
        o paralelismo embaralhasse a ordem, o app marcaria o jogo errado como
        "do seu time" — um defeito silencioso, porque a página continua
        carregando e só o destaque fica errado. `gather` preserva a ordem dos
        argumentos; isto prende essa propriedade em vez de confiar nela.
        """
        async def _aliases(team: str) -> list[str]:
            await asyncio.sleep(0)
            return [f"apelido-de-{live_now._norm(team)}"]

        monkeypatch.setattr(live_now, "team_aliases", _aliases)
        monkeypatch.setattr(live_now, "list_user_sources", _fonte_unica)

        async def _jogo(_sid: str, _now: int) -> list[dict]:
            return [{
                "channel_id": "c1", "channel_name": "Canal", "logo": None,
                "title": "jogo", "sport": "futebol",
                "side_a": "apelido-de-palmeiras", "side_b": "outro",
                "competition": "", "start": 0, "stop": 0, "state": "live",
                "stream_id": None, "tv_archive": False,
            }]

        monkeypatch.setattr(live_now, "live_now_for_source", _jogo)

        eventos = await live_now.live_now_for_user(
            "u1", ["Flamengo", "Palmeiras", "Santos"],
        )
        assert eventos and eventos[0]["is_team_match"] is True, (
            "o jogo do Palmeiras não foi reconhecido como time do usuário — os "
            "conjuntos de apelidos saíram fora de ordem"
        )


class TestOQueNAOPodeVOLTAR:
    def test_nenhum_await_dentro_de_list_comprehension(self) -> None:
        """⚠️ A FORMA, não só o resultado.

        O teste de sobreposição acima morre se alguém reintroduzir a serialização
        — mas esta asserção diz POR QUÊ em uma linha, no arquivo certo, para
        quem estiver lendo o código e não a suíte. O padrão é o defeito.
        """
        fonte = inspect.getsource(live_now.live_now_for_user)
        # ⚠️ SEM COMENTÁRIOS: o comentário que EXPLICA a correção cita a forma
        # antiga, e procurá-la no texto inteiro daria um falso positivo com a
        # correção já aplicada. Armadilha que este repositório já registrou em
        # vários arquivos.
        codigo = "\n".join(
            l for l in fonte.split("\n") if not l.strip().startswith("#")
        )
        assert "await team_aliases(" not in codigo, (
            "`team_aliases` voltou a ser aguardado dentro de uma comprehension "
            "— cada time não cacheado custa uma chamada de modelo, e 24 delas "
            "em série são ~20 s no caminho da tela inicial"
        )
        assert "asyncio.gather" in codigo


async def _fonte_unica(_user_sub: str) -> list[dict]:
    return [{"sourceId": "s1"}]


async def _um_evento(_sid: str, _now: int) -> list[dict]:
    return [{
        "channel_id": "c1", "channel_name": "Canal", "logo": None,
        "title": "jogo", "sport": "futebol", "side_a": "a", "side_b": "b",
        "competition": "", "start": 0, "stop": 0, "state": "live",
        "stream_id": None, "tv_archive": False,
    }]
