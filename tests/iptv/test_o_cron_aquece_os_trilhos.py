"""Quem paga o recálculo da tela inicial não pode ser quem está esperando.

O DEFEITO, com a prova em produção
==================================
`build_rails` guarda os trilhos da home numa linha `RAILS#{locale}:{kind}:{adult}`
com TTL de 15 minutos. Mas o cache tinha UM escritor: a requisição do usuário.
Nada nunca o revalidou, e as seis linhas em produção tinham **16, 26, 37, 39,
41 e 44 DIAS**.

Quando falta a linha (usuário novo, idioma novo), o recálculo acontece com
alguém olhando a tela: 5.588 ms medidos numa biblioteca de 15.156 títulos, dos
quais 4.269 ms são a leitura da biblioteca inteira em 5 páginas sequenciais.

É a diferença de desenho que a Netflix tem: a home é um artefato materializado
por um trabalho de fundo, e servir é ler uma linha. A linha `RAILS#` já ERA
esse artefato — faltava quem a escrevesse.

⚠️ ESTES TESTES NÃO CRONOMETRAM NADA. Latência num laptop mede o ambiente, não
o produto. O que se prende aqui é ESTRUTURAL: quem é enumerado, quantas vezes,
e o que NUNCA pode ser gravado.
"""

from __future__ import annotations

import pytest

from hearqa_ai.enrichment import catalog_service, catalog_store
from hearqa_ai.iptv import router as iptv_router


class TestOCronAqueceOQueOUsuarioTEM:
    @pytest.mark.asyncio
    async def test_recomputa_as_chaves_existentes(self, monkeypatch) -> None:
        """⚠️ ENUMERA, NÃO ADIVINHA. A chave é `locale:kind:adult` — prever as
        combinações daria 8 locales × 3 kinds × 2 = 48 por usuário. Em produção
        existem SEIS linhas no total, todas `:all:`, porque o único cliente
        manda `kind` indefinido."""
        feitas = _instrumenta(
            monkeypatch,
            fontes=[_fonte("s1", "u1")],
            chaves={"u1": [("pt:all:1", 0), ("en:all:0", 0)]},
        )

        r = await iptv_router.rails_due(limit=5)

        assert sorted(k for _, k in feitas) == ["en:all:0", "pt:all:1"], (
            f"recomputou chaves que o usuário não tem: {feitas}"
        )
        assert r["keys"] == 2

    @pytest.mark.asyncio
    async def test_a_chave_e_DECOMPOSTA_corretamente(self, monkeypatch) -> None:
        """⚠️ Recompor `locale`/`kind`/`adult` errado gravaria a chave certa com
        o CONTEÚDO errado — trilhos em inglês numa linha `pt`, ou adulto visível
        para quem desligou o SafeSearch. Pior que não aquecer."""
        argumentos: list[dict] = []

        async def _refresh(user_id, *, locale, kind, include_adult, key):
            argumentos.append({"locale": locale, "kind": kind,
                               "adult": include_adult, "key": key})
            return [{"key": "x", "items": []}]

        _instrumenta(
            monkeypatch,
            fontes=[_fonte("s1", "u1")],
            chaves={"u1": [("pt:all:0", 0), ("en:movie:1", 0)]},
            refresh=_refresh,
        )

        await iptv_router.rails_due(limit=5)

        por_chave = {a["key"]: a for a in argumentos}
        assert por_chave["pt:all:0"] == {
            "locale": "pt", "kind": None, "adult": False, "key": "pt:all:0",
        }
        assert por_chave["en:movie:1"] == {
            "locale": "en", "kind": "movie", "adult": True, "key": "en:movie:1",
        }

    @pytest.mark.asyncio
    async def test_uma_linha_FRESCA_nao_e_recomputada(self, monkeypatch) -> None:
        """Cada recomputação lê a biblioteca inteira e pode disparar uma chamada
        de modelo. Uma linha dentro do TTL não ganha nada com isso."""
        import time as _t

        feitas = _instrumenta(
            monkeypatch,
            fontes=[_fonte("s1", "u1")],
            chaves={"u1": [("pt:all:1", int(_t.time()))]},   # gravada agora
        )

        await iptv_router.rails_due(limit=5)

        assert feitas == [], (
            "recomputou uma linha fresca — gasto sem ganho, e o cron tem "
            "orçamento de 75 s para gastar com quem precisa"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_um_usuario_com_DUAS_fontes_e_processado_UMA_vez(
        self, monkeypatch
    ) -> None:
        """⚠️ O GSI DEVOLVE FONTES; OS TRILHOS SÃO POR USUÁRIO.

        Sem deduplicar, quem tem duas fontes é recomputado duas vezes — e cada
        recomputação lê a biblioteca inteira e pode disparar o modelo.
        """
        feitas = _instrumenta(
            monkeypatch,
            fontes=[_fonte("s1", "u1"), _fonte("s2", "u1")],
            chaves={"u1": [("pt:all:1", 0)]},
        )

        r = await iptv_router.rails_due(limit=5)

        assert len(feitas) == 1, (
            f"o mesmo usuário foi recomputado {len(feitas)}x — o GSI devolve "
            "uma linha por FONTE, não por usuário"
        )
        assert r["users"] == 1

    @pytest.mark.asyncio
    async def test_usuario_SEM_linha_nenhuma_e_pulado(self, monkeypatch) -> None:
        """⚠️ NÃO ADIVINHAR O LOCALE. Sem linha, não se sabe em que idioma ele
        abriria — e a primeira abertura grava a chave certa de qualquer forma.
        Aquecer no escuro gastaria a biblioteca inteira para produzir uma linha
        que talvez ninguém leia."""
        feitas = _instrumenta(
            monkeypatch, fontes=[_fonte("s1", "u1")], chaves={"u1": []},
        )

        r = await iptv_router.rails_due(limit=5)

        assert feitas == []
        assert r["users"] == 0

    @pytest.mark.asyncio
    async def test_uma_biblioteca_QUEBRADA_nao_aborta_a_varredura(
        self, monkeypatch
    ) -> None:
        """Mesmo contrato do `enrich-due`: um usuário problemático não pode
        impedir que os outros sejam aquecidos."""
        async def _explode(user_id, **_k):
            if user_id == "u1":
                raise RuntimeError("biblioteca corrompida")
            return [{"key": "x", "items": []}]

        feitas = _instrumenta(
            monkeypatch,
            fontes=[_fonte("s1", "u1"), _fonte("s2", "u2")],
            chaves={"u1": [("pt:all:1", 0)], "u2": [("pt:all:1", 0)]},
            refresh=_explode,
        )

        r = await iptv_router.rails_due(limit=5)

        assert [u for u, _ in feitas] == ["u2"], (
            "uma biblioteca quebrada derrubou a varredura inteira"
        )
        assert r["keys"] == 1

    @pytest.mark.asyncio
    async def test_o_limite_de_usuarios_e_respeitado(self, monkeypatch) -> None:
        """O `_owned_cache` é global do processo e guarda a biblioteca INTEIRA
        de cada usuário por 45 s. Uma varredura larga acumularia tudo isso na
        memória do Lambda."""
        feitas = _instrumenta(
            monkeypatch,
            fontes=[_fonte(f"s{i}", f"u{i}") for i in range(12)],
            chaves={f"u{i}": [("pt:all:1", 0)] for i in range(12)},
        )

        await iptv_router.rails_due(limit=3)

        assert len({u for u, _ in feitas}) == 3


class TestOVazioNuncaEGravado:
    """⚠️ A ARMADILHA MAIS CARA DESTE TRABALHO, e ela é do CACHE, não do cron.

    O leitor de `build_rails` não revalida — serve a linha e só registra a
    defasagem. Então um `[]` gravado é servido PARA SEMPRE: a tela inicial de
    alguém fica permanentemente sem trilhos, e nada acusa.

    Hoje o risco é pequeno porque `_refresh_rails` só roda num miss, com um
    usuário esperando. Um cron chamando isso em varredura multiplica a
    exposição — por isso a guarda entra JUNTO com o cron, não depois.
    """

    @pytest.mark.asyncio
    async def test_uma_lista_vazia_nao_vira_linha_de_cache(self, monkeypatch) -> None:
        gravadas: list[tuple[str, dict]] = []

        async def _compute(*_a, **_k):
            return []          # biblioteca vazia, ou um momento ruim

        async def _put(user_id, key, attrs):
            gravadas.append((key, attrs))

        monkeypatch.setattr(catalog_service, "_compute_rails", _compute)
        monkeypatch.setattr(catalog_store, "put_cached_rails", _put)

        r = await catalog_service.refresh_rails(
            "u1", locale="pt", kind=None, include_adult=True, key="pt:all:1",
        )

        assert r == []
        assert gravadas == [], (
            "gravou uma lista vazia — como o leitor nunca revalida, essa linha "
            "seria servida para sempre e a home ficaria vazia permanentemente"
        )

    @pytest.mark.asyncio
    async def test_uma_lista_com_trilhos_E_gravada(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA: a guarda não pode virar 'nunca grava nada', senão o
        cron não serve para nada."""
        gravadas: list[tuple[str, dict]] = []

        async def _compute(*_a, **_k):
            return [{"key": "top_rated", "items": [{"tmdb_id": 1}]}]

        async def _put(user_id, key, attrs):
            gravadas.append((key, attrs))

        monkeypatch.setattr(catalog_service, "_compute_rails", _compute)
        monkeypatch.setattr(catalog_store, "put_cached_rails", _put)

        await catalog_service.refresh_rails(
            "u1", locale="pt", kind=None, include_adult=True, key="pt:all:1",
        )

        assert len(gravadas) == 1
        assert gravadas[0][0] == "pt:all:1"
        assert gravadas[0][1]["at"] > 0


def _fonte(source_id: str, owner: str) -> dict:
    return {"PK": f"IPTV#SRC#{source_id}", "ownerUserId": owner,
            "kind": "xtream", "access": "server"}


def _instrumenta(monkeypatch, *, fontes: list[dict], chaves: dict,
                 refresh=None) -> list[tuple[str, str]]:
    """Isola tudo que sai do processo e registra (usuário, chave) recomputados."""
    feitas: list[tuple[str, str]] = []

    async def _scan(**_k):
        return fontes

    async def _keys(user_id: str):
        return chaves.get(user_id, [])

    async def _refresh_padrao(user_id, *, locale, kind, include_adult, key):
        feitas.append((user_id, key))
        return [{"key": "x", "items": []}]

    async def _refresh_envolvido(user_id, *, locale, kind, include_adult, key):
        # ⚠️ REGISTRA DEPOIS, não antes. A primeira versão registrava a
        # TENTATIVA, então um usuário que levantava aparecia na lista como se
        # tivesse sido aquecido — e o teste da varredura resiliente falhava
        # medindo o próprio andaime, não o código.
        r = await refresh(user_id, locale=locale, kind=kind,
                          include_adult=include_adult, key=key)
        feitas.append((user_id, key))
        return r

    monkeypatch.setattr(iptv_router, "scan_enrich_due_sources", _scan)
    monkeypatch.setattr(catalog_store, "list_rails_keys", _keys)
    monkeypatch.setattr(
        catalog_service, "refresh_rails",
        _refresh_padrao if refresh is None else _refresh_envolvido,
    )
    return feitas
