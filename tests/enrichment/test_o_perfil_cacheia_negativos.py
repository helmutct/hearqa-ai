"""Um título que falhasse uma vez re-chamava o LLM para sempre.

O DEFEITO
=========
`cinematic_profile.get_or_make` devolvia `_EMPTY` numa falha **sem gravar
nada**. Como a linha `CINE` é o único guarda contra a chamada de modelo, todo
título que falhasse uma vez re-disparava o LLM em TODA abertura seguinte — o
oposto de um cache. Todos os módulos irmãos (`chan_desc`, `genre`, `live_now`,
`service.cache_negative`) já gravavam o negativo; este era o único que não.

⚠️ E A CORREÇÃO ÓBVIA — "grave o negativo" — ESTÁ ERRADA SOZINHA.
Este repositório já pagou por confundir duas coisas diferentes: um 429 foi
depositado como "esta música não tem letra", e a resposta errada ficou gravada
permanentemente. Um provedor fora do ar não é um fato sobre o filme.

As duas metades, com respostas opostas:

    o modelo RESPONDEU e não achou movimento  -> VEREDICTO. permanente.
    entrada vazia (nada a perguntar)          -> VEREDICTO. permanente.
    o modelo FALHOU (429, timeout, fora)      -> ESTADO DO PROVEDOR. TTL curto.

A linha de erro carrega `err` e `ttl`: para o re-disparo por algumas horas,
depois some sozinha e o título volta a ser perguntado.
"""

from __future__ import annotations

import pytest

from hearqa_ai.enrichment import cinematic_profile as CP
from hearqa_ai.enrichment.schemas import TitleEnrichment


def _Enr(**over) -> TitleEnrichment:
    """⚠️ O MODELO REAL, não um dublê à mão.

    A primeira versão deste arquivo usava uma classe própria com os campos que
    EU achava que `_input_block` lia — e faltavam dois. Um dublê que aceita o
    que o código real rejeita é uma armadilha que este repositório já
    registrou: os testes ficam verdes sobre uma entrada que produção nunca
    veria.
    """
    base = dict(
        tmdb_id=42, media_type="movie", title="Um Filme",
        overview="Uma sinopse suficientemente longa para virar bloco de entrada.",
        genres=["Drama"], year="2001", runtime=100, rating=7.0,
    )
    return TitleEnrichment(**{**base, **over})


class TestOErroNaoViraVeredicto:
    @pytest.mark.asyncio
    async def test_uma_falha_do_modelo_E_gravada(self, monkeypatch) -> None:
        """⚠️ O DEFEITO: sem gravar, o LLM re-dispara em toda abertura."""
        gravadas = _instrumenta(monkeypatch, falha=True)

        await CP.get_or_make(_Enr())

        assert gravadas, (
            "uma falha do modelo não gravou linha nenhuma — o próximo acesso "
            "re-chama o LLM, e assim para sempre"
        )

    @pytest.mark.asyncio
    async def test_a_linha_de_erro_EXPIRA(self, monkeypatch) -> None:
        """⚠️ O 429 DEPOSITADO COMO VERDADE, que este repositório já viveu.

        Sem TTL, um throttle de dez segundos condenaria o título a nunca mais
        ter perfil — e nada indicaria a diferença.
        """
        gravadas = _instrumenta(monkeypatch, falha=True)

        await CP.get_or_make(_Enr())

        attrs = gravadas[-1]
        assert attrs.get("ttl"), (
            "a linha de erro é permanente — um provedor fora do ar virou um "
            "fato sobre o filme"
        )
        assert attrs.get("err") == 1, (
            "a linha de erro é indistinguível de uma abstenção genuína; sem a "
            "marca, ninguém consegue separar 'o modelo falhou' de 'o modelo "
            "respondeu que não há movimento'"
        )

    @pytest.mark.asyncio
    async def test_uma_RESPOSTA_do_modelo_e_permanente(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA. Marcar tudo com TTL faria o cache expirar respostas
        boas e re-pagar o LLM por um fato que não muda."""
        gravadas = _instrumenta(monkeypatch, falha=False)

        await CP.get_or_make(_Enr())

        attrs = gravadas[-1]
        assert not attrs.get("ttl"), (
            "uma resposta legítima do modelo ganhou TTL — o perfil de um filme "
            "não muda, e re-perguntar é gastar por nada"
        )
        assert "err" not in attrs

    @pytest.mark.asyncio
    async def test_um_titulo_em_branco_NAO_cai_no_ramo_de_entrada_vazia(
        self, monkeypatch
    ) -> None:
        """⚠️ ESTE TESTE SUBSTITUI UM QUE NÃO TESTAVA NADA, e a mutação achou.

        Eu havia escrito "entrada vazia grava permanente" e afirmado isso com
        um `TitleEnrichment` de título vazio. A mutação apagando aquela
        gravação SOBREVIVEU — porque o ramo é inalcançável: `_input_block`
        sempre começa com `f"Title: {enr.title}"` e devolve no mínimo
        `"Title: "`, que não é vazio.

        Então o que se prende aqui é o fato REAL: um título em branco segue o
        caminho normal (pergunta o modelo, grava permanente), e o ramo de
        guarda continua sendo só uma rede de segurança para um
        `_input_block` futuro.
        """
        gravadas = _instrumenta(monkeypatch, falha=False)

        await CP.get_or_make(_Enr(title="", overview=None, genres=[],
                                  year=None, runtime=None, rating=None))

        assert gravadas, "nem o caminho normal gravou"
        assert not gravadas[-1].get("ttl"), (
            "uma resposta do modelo ganhou TTL"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_uma_falha_de_ESCRITA_nao_derruba_a_resposta(
        self, monkeypatch
    ) -> None:
        """O perfil já está em mãos. Não gravá-lo custa uma re-chamada depois;
        levantar custaria a requisição inteira."""
        async def _row(*_a, **_k):
            return None

        async def _explode(*_a, **_k):
            raise RuntimeError("DynamoDB fora")

        monkeypatch.setattr(CP.store, "get_cine_row", _row)
        monkeypatch.setattr(CP.store, "put_cine_row", _explode)
        monkeypatch.setattr(CP, "_agent", lambda: _AgenteFalso(falha=False))

        perfil = await CP.get_or_make(_Enr())   # não pode levantar
        assert perfil is not None

    @pytest.mark.asyncio
    async def test_uma_linha_de_erro_VENCIDA_e_ignorada(self, monkeypatch) -> None:
        """⚠️ O `ttl` DO DYNAMODB NÃO BASTA, e por isso há uma checagem explícita.

        A evição nativa é best-effort — a AWS documenta atraso de até 48 h. Uma
        linha de erro de 6 h seria servida por dois dias, e como ela carrega
        `ver == CINE_VERSION` o leitor a aceitaria como perfil legítimo. Era o
        429-vira-veredicto de volta, só que com prazo.
        """
        chamou_modelo = {"v": False}

        async def _row(*_a, **_k):
            return {
                "ver": CP.CINE_VERSION,
                "data": CP._EMPTY.model_dump_json(),
                "err": 1,
                "expiresAt": 1,          # venceu em 1970
            }

        async def _put(*_a, **_k):
            return None

        def _agente():
            chamou_modelo["v"] = True
            return _AgenteFalso(falha=False)

        monkeypatch.setattr(CP.store, "get_cine_row", _row)
        monkeypatch.setattr(CP.store, "put_cine_row", _put)
        monkeypatch.setattr(CP, "_agent", _agente)

        await CP.get_or_make(_Enr())

        assert chamou_modelo["v"] is True, (
            "uma linha de ERRO vencida foi servida como perfil — o título fica "
            "sem estilo até o DynamoDB varrer, o que pode levar 48 h"
        )

    @pytest.mark.asyncio
    async def test_uma_linha_PERMANENTE_nunca_expira(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA: uma resposta real não tem `expiresAt`, e a checagem
        não pode inventar validade para ela — seria re-pagar o LLM por um fato
        que não muda."""
        chamou_modelo = {"v": False}

        async def _row(*_a, **_k):
            return {"ver": CP.CINE_VERSION, "data": CP._EMPTY.model_dump_json()}

        def _agente():
            chamou_modelo["v"] = True
            return _AgenteFalso(falha=False)

        monkeypatch.setattr(CP.store, "get_cine_row", _row)
        monkeypatch.setattr(CP, "_agent", _agente)

        await CP.get_or_make(_Enr())
        assert chamou_modelo["v"] is False

    @pytest.mark.asyncio
    async def test_o_cache_ainda_e_lido_primeiro(self, monkeypatch) -> None:
        """⚠️ O que uma correção desatenta quebraria: se a leitura parasse de
        curto-circuitar, TODA abertura pagaria o LLM — muito pior que o bug
        original."""
        chamou_modelo = {"v": False}

        async def _row(*_a, **_k):
            return {"ver": CP.CINE_VERSION, "data": CP._EMPTY.model_dump_json()}

        def _agente():
            chamou_modelo["v"] = True
            return _AgenteFalso(falha=False)

        monkeypatch.setattr(CP.store, "get_cine_row", _row)
        monkeypatch.setattr(CP, "_agent", _agente)

        await CP.get_or_make(_Enr())
        assert chamou_modelo["v"] is False


class _Resultado:
    """⚠️ A SAÍDA REAL do agente é um `CineProfile` — é o `output_type` dele.

    Segunda vez neste arquivo que um dublê à mão faltou campos que o código
    real lê (`_clean` acessa `moods`, `themes`, `styles`). Usar o modelo de
    verdade torna essa classe de erro impossível.
    """

    output = CP.CineProfile(
        movement="lento", moods=["contemplativo"], themes=["memória"],
        styles=["longa-tomada"], descriptor="contemplativo", confidence="high",
    )


class _AgenteFalso:
    def __init__(self, *, falha: bool) -> None:
        self._falha = falha

    async def run(self, _text: str):
        if self._falha:
            raise RuntimeError("bedrock throttled (429)")
        return _Resultado()


def _instrumenta(monkeypatch, *, falha: bool) -> list[dict]:
    gravadas: list[dict] = []

    async def _row(*_a, **_k):
        return None

    async def _put(_tmdb, _mt, attrs):
        gravadas.append(attrs)

    monkeypatch.setattr(CP.store, "get_cine_row", _row)
    monkeypatch.setattr(CP.store, "put_cine_row", _put)
    monkeypatch.setattr(CP, "_agent", lambda: _AgenteFalso(falha=falha))
    return gravadas


class TestAPrimeiraAberturaNaoPagaOLLM:
    """⚠️ O BURACO QUE O CRON NÃO FECHA, e a medição o expôs.

    O cron aquece as chaves que JÁ existem. Quando não existe linha nenhuma
    (usuário novo, idioma novo) alguém está olhando a tela AGORA, e medido
    contra a biblioteca real:

        chave inédita COM o LLM   5.300 ms -> 12 trilhos
        chave inédita SEM o LLM   1.706 ms ->  8 trilhos

    A curadoria é 2/3 do custo e vale 4 trilhos. Oito trilhos com pôsteres
    reais agora valem mais que doze depois de dez segundos de tela parada.
    """

    @pytest.mark.asyncio
    async def test_sem_linha_de_cache_o_LLM_nao_e_chamado(self, monkeypatch) -> None:
        from hearqa_ai.enrichment import catalog_service as CS, catalog_store as ST

        chamou = {"v": False}

        async def _sem_linha(*_a, **_k):
            return None

        async def _curate(*_a, **_k):
            chamou["v"] = True
            return [{"label": "x", "tags": ["a"]}]

        # ⚠️ PRECISA DE TAGS RECORRENTES PARA CHEGAR AO RAMO.
        # A primeira versão deste teste usava UM título: `tag_counts` ficava
        # vazio, o `if tag_counts` barrava a curadoria antes de `skip_ai` ser
        # consultado, e a mutação revertendo a correção SOBREVIVEU. O teste
        # afirmava a verdade certa pelo motivo errado.
        async def _owned(*_a, **_k):
            return [{"tmdb_id": i, "media_type": "movie", "kind": "movie",
                     "source_id": "s", "play_id": f"p{i}", "name": f"T{i}",
                     "icon": None, "ext": "mp4", "is_adult": False,
                     "added_at": i} for i in range(1, 9)]

        async def _facets(ids):
            return {k: {"year": "2001", "ratingStr": "8.0", "votes": 900,
                        "genres": "Drama", "genreIds": "18"} for k in ids}

        async def _cine(ids):
            # Dois temas que se repetem → `tag_counts` não-vazio → o `if
            # tag_counts` deixa passar, e SÓ `skip_ai` decide.
            return {k: {"ver": CP.CINE_VERSION,
                        "data": CP.CineProfile(themes=["memoria", "perda"],
                                               movement="neorrealismo").model_dump_json()}
                    for k in ids}

        async def _put(*_a, **_k):
            return None

        monkeypatch.setattr(ST, "get_cached_rails", _sem_linha)
        monkeypatch.setattr(ST, "put_cached_rails", _put)
        monkeypatch.setattr(ST, "list_owned", _owned)
        monkeypatch.setattr(CS.store, "read_title_facets", _facets)
        monkeypatch.setattr(CS.store, "get_cine_rows", _cine)
        monkeypatch.setattr(CS.library_categories, "curate", _curate)

        await CS.build_rails("u1", locale="pt", include_adult=True)

        assert chamou["v"] is False, (
            "a primeira abertura chamou o LLM — são ~3,6 s a mais com o "
            "usuário olhando a tela parada"
        )

    @pytest.mark.asyncio
    async def test_o_CRON_continua_computando_a_versao_COMPLETA(
        self, monkeypatch
    ) -> None:
        """⚠️ A FRONTEIRA: `skip_ai` no cron tornaria os 4 trilhos de IA
        inalcançáveis para sempre — ninguém mais os computaria."""
        from hearqa_ai.enrichment import catalog_service as CS

        visto = {}

        async def _compute(user_id, *, locale, kind, include_adult, skip_ai=False):
            visto["skip_ai"] = skip_ai
            return [{"key": "x", "items": []}]

        async def _put(*_a, **_k):
            return None

        monkeypatch.setattr(CS, "_compute_rails", _compute)
        monkeypatch.setattr(CS.catalog_store, "put_cached_rails", _put)

        await CS.refresh_rails("u1", locale="pt", kind=None,
                               include_adult=True, key="pt:all:1")

        assert visto["skip_ai"] is False, (
            "o cron pulou a curadoria — os trilhos de IA nunca seriam gerados"
        )
