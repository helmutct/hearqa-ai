"""Uma falha transitória não pode virar um veredito permanente.

O DEFEITO, medido em produção
=============================
`_classify_llm` devolvia "other" tanto para "o modelo disse other" quanto para
"o modelo não respondeu". O chamador gravava os dois no cache GLOBAL, cross-user,
com TTL de 180 dias.

E não havia re-teste. `refresher.py` pula a classificação enquanto `genreVersion`
estiver corrente — e a própria falha gravava esse carimbo. Então um timeout do
Bedrock durante um refresh marcava grupos como "other" **para sempre**, e
`live_now` só lê `sports`/`ppv_events`: os canais sumiam da trilha de eventos,
para todos os usuários daquele provedor.

É exatamente o incidente TELECINE que os bumps v2/v3 em `genre.py` foram escritos
para limpar — bumps que consertam o dano à mão e deixam o mecanismo de pé.

O repositório já tinha a regra escrita, em `streamPref.ts`:

    "um 429 transitório foi depositado como 'esta música não tem letra', e a
     resposta errada ficou gravada para sempre"

⚠️ SÃO DOIS LADOS, e consertar um só não resolve nada. Não cachear o palpite é
necessário mas insuficiente: se o carimbo for gravado, o próximo refresh nem
pergunta. Não carimbar sem limpar o cache também não: a linha ruim responderia
antes. Os dois testes abaixo existem porque cada metade sozinha é inerte.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import genre


class TestOPalpiteNaoEGravado:
    @pytest.mark.asyncio
    async def test_uma_falha_do_modelo_nao_escreve_no_cache(self, monkeypatch) -> None:
        """⚠️ O CERNE: o Bedrock cai, e o cache global fica INTACTO."""
        gravado: list[dict] = []

        async def _cache_vazio(chaves):
            return {}

        async def _grava(m):
            gravado.append(m)

        class _AgenteQueCai:
            async def run(self, _):
                raise RuntimeError("bedrock timeout")

        monkeypatch.setattr(genre, "get_genre_cache", _cache_vazio)
        monkeypatch.setattr(genre, "put_genre_cache", _grava)
        monkeypatch.setattr(genre, "_agent", lambda: _AgenteQueCai())

        mapa, irresolvidos = await genre.classify_groups_checked(["ESPORTES", "FILMES"])

        assert gravado == [], (
            "um timeout foi gravado como veredito de 180 dias no cache global"
        )
        assert irresolvidos == 2, "a falha não foi reportada ao chamador"
        # O chamador ainda recebe um valor utilizável para ESTA resposta.
        assert mapa["ESPORTES"][0] == "other"

    @pytest.mark.asyncio
    async def test_um_grupo_omitido_na_resposta_tambem_e_palpite(self, monkeypatch) -> None:
        """A fronteira sutil: a chamada FUNCIONA e o modelo ignora um grupo.

        Não é um erro — nada levanta exceção —, mas o veredito para o grupo
        omitido é tão inventado quanto o de um timeout, e cachear vale 180 dias
        igual. Só um `try/except` deixaria este caso passar.
        """
        gravado: list[dict] = []

        async def _cache_vazio(chaves):
            return {}

        async def _grava(m):
            gravado.append(m)

        class _Item:
            def __init__(self, g):
                self.group, self.genre, self.is_adult = g, "sports", False

        class _Saida:
            items = [_Item("ESPORTES")]  # FILMES não veio

        class _Resultado:
            output = _Saida()

        class _AgenteParcial:
            async def run(self, _):
                return _Resultado()

        monkeypatch.setattr(genre, "get_genre_cache", _cache_vazio)
        monkeypatch.setattr(genre, "put_genre_cache", _grava)
        monkeypatch.setattr(genre, "_agent", lambda: _AgenteParcial())

        mapa, irresolvidos = await genre.classify_groups_checked(["ESPORTES", "FILMES"])

        assert irresolvidos == 1, "o grupo omitido passou por resposta real"
        assert len(gravado) == 1, "gravou mais de um lote"
        escrito = gravado[0]
        assert len(escrito) == 1, f"gravou um palpite junto: {escrito}"
        assert mapa["ESPORTES"][0] == "sports", "a resposta REAL foi descartada junto"

    @pytest.mark.asyncio
    async def test_tudo_respondido_ainda_grava(self, monkeypatch) -> None:
        """⚠️ O CASO SEM NADA ERRADO, que é o que separa consertar de desligar.

        Sem este teste, "nunca gravar" passaria nos dois de cima — e o cache
        (que existe para poupar chamadas de LLM em toda fonte que compartilhe o
        provedor) estaria morto, silenciosamente.
        """
        gravado: list[dict] = []

        async def _cache_vazio(chaves):
            return {}

        async def _grava(m):
            gravado.append(m)

        class _Item:
            def __init__(self, g):
                self.group, self.genre, self.is_adult = g, "sports", False

        class _Saida:
            items = [_Item("ESPORTES"), _Item("FILMES")]

        class _Resultado:
            output = _Saida()

        class _AgenteOk:
            async def run(self, _):
                return _Resultado()

        monkeypatch.setattr(genre, "get_genre_cache", _cache_vazio)
        monkeypatch.setattr(genre, "put_genre_cache", _grava)
        monkeypatch.setattr(genre, "_agent", lambda: _AgenteOk())

        _, irresolvidos = await genre.classify_groups_checked(["ESPORTES", "FILMES"])

        assert irresolvidos == 0
        assert len(gravado) == 1 and len(gravado[0]) == 2, (
            "uma classificação COMPLETA precisa ser cacheada — senão o cache "
            "morreu e toda fonte paga LLM de novo"
        )


class TestOCarimboENegadoQuandoIncompleto:
    def test_o_refresh_retem_o_carimbo(self) -> None:
        """A OUTRA METADE: `genreVersion` é o que faz o próximo refresh pular.

        Carimbar depois de uma classificação parcial congela a fonte em "other"
        mesmo com o cache limpo — o refresh seguinte nem pergunta.
        """
        import pathlib

        from hearqa_ai.iptv import refresher

        src = pathlib.Path(refresher.__file__).read_text()
        assert "genre_version=genre_stamp" in src, (
            "o carimbo é incondicional — uma queda do Bedrock vira permanente"
        )
        assert "if unresolved" in src, "nada decide entre carimbar e não carimbar"

    def test_o_carimbo_anterior_e_preservado(self) -> None:
        """Não carimbar ≠ apagar o carimbo.

        Zerar forçaria uma reclassificação completa de uma fonte que já estava
        correta — transformando uma queda do Bedrock em gasto de LLM para toda
        fonte atualizada durante ela.
        """
        import pathlib

        from hearqa_ai.iptv import refresher

        src = pathlib.Path(refresher.__file__).read_text()
        assert "prior_stamp" in src, "o carimbo anterior não é lido"
        assert "min(prior_stamp, GENRE_SCHEMA_VERSION)" in src, (
            "um refresh incompleto apaga um carimbo bom em vez de mantê-lo"
        )
