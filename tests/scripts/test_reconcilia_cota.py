"""Reconciliar a contagem só é legítimo quando o Google discorda dela.

O INCIDENTE
===========
O contador marcou **429 de 100** num dia em que uma chamada direta ao Google
respondia **HTTP 200 com resultados**, e o log de produção registrava ZERO
eventos de cota. A cota real não tinha acabado; a nossa contagem é que havia
estourado (uma chamada RECUSADA cobrava, então uma vez estourado o número só
subia — ver `TestUmaRecusaNaoCobra`).

A causa foi corrigida, mas o número já inflado ficou — e **não havia caminho
nenhum** para consertá-lo: nem script, nem função, nem rota. A única saída era
escrever à mão na tabela de produção. Essa ausência transformou um erro de
contabilidade num bloqueio de doze horas.

⚠️ O PERIGO DESTE SCRIPT É O OPOSTO DO BUG. Subir o contador quando o Google
REALMENTE recusou troca um aviso honesto ("a busca do dia acabou") por um 403
dele — o app passa a tentar e falhar em silêncio, que é pior. Por isso ele
mede antes de escrever, e estes testes prendem essa ordem.
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

_MOD = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "reconcilia_cota.py"
_spec = importlib.util.spec_from_file_location("reconcilia_cota", _MOD)
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)


class TestNaoEscreveSemMedir:
    @pytest.mark.asyncio
    async def test_com_o_GOOGLE_RECUSANDO_nada_e_escrito(self, monkeypatch) -> None:
        """O caso que este teste existe para impedir: o contador está CERTO."""
        escritos: list = []

        async def _nao(): return False
        async def _gasto(): return 500
        async def _update(*a, **k): escritos.append(a)

        monkeypatch.setattr(rc, "_o_google_responde", _nao)
        monkeypatch.setattr("sys.argv", ["x", "--aplicar"])
        import hearqa_ai.shared.dynamodb as ddb
        from hearqa_ai.home.providers import youtube_budget as b
        monkeypatch.setattr(b, "spent_today", _gasto)
        monkeypatch.setattr(ddb, "update_item", _update)

        assert await rc.main() == 1, "devia sair com erro quando o Google recusa"
        assert not escritos, (
            "escreveu no contador com o Google RECUSANDO — o app passa a tentar "
            "e tomar 403 em silencio, em vez de dar o aviso honesto"
        )

    @pytest.mark.asyncio
    async def test_SEM_estouro_nao_escreve(self, monkeypatch) -> None:
        """Nada a reconciliar: a contagem e a realidade concordam."""
        escritos: list = []

        async def _gasto(): return 10
        async def _update(*a, **k): escritos.append(a)
        async def _sim(): raise AssertionError("nao devia nem perguntar ao Google")

        from hearqa_ai.home.providers import youtube_budget as b
        import hearqa_ai.shared.dynamodb as ddb
        monkeypatch.setattr(b, "spent_today", _gasto)
        monkeypatch.setattr(ddb, "update_item", _update)
        monkeypatch.setattr(rc, "_o_google_responde", _sim)
        monkeypatch.setattr("sys.argv", ["x", "--aplicar"])

        assert await rc.main() == 0
        assert not escritos


class TestOPadraoEEnsaio:
    @pytest.mark.asyncio
    async def test_SEM_aplicar_nao_escreve(self, monkeypatch) -> None:
        """⚠️ O padrão tem de ser inócuo. Um script de manutenção cujo padrão
        ESCREVE em produção é um acidente esperando o primeiro `--help` mal
        digitado — é a forma de `purge_pool_junk.py`, que tem `--dry-run`."""
        escritos: list = []

        async def _sim(): return True
        async def _gasto(): return 500
        async def _update(*a, **k): escritos.append(a)

        from hearqa_ai.home.providers import youtube_budget as b
        import hearqa_ai.shared.dynamodb as ddb
        monkeypatch.setattr(rc, "_o_google_responde", _sim)
        monkeypatch.setattr(b, "spent_today", _gasto)
        monkeypatch.setattr(ddb, "update_item", _update)
        monkeypatch.setattr("sys.argv", ["x"])

        assert await rc.main() == 0
        assert not escritos, "o padrao ESCREVEU — tem de ser ensaio"


class TestOPisoNaoEZero:
    def test_o_padrao_conserva_gasto(self) -> None:
        """⚠️ Zerar apagaria busca REAL já gasta, e o produto passaria a poder
        estourar o balde do Google sem aviso nenhum. Errar para MAIS é o lado
        seguro: no pior caso perde-se algumas buscas do dia."""
        assert rc._PISO_CONSERVADOR > 0, (
            "o piso virou zero — uma reconciliacao passa a APAGAR gasto real"
        )
