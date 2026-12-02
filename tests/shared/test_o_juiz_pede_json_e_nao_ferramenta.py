"""O juiz pede a resposta como JSON, não como chamada de ferramenta.

O QUE O FUNDADOR VIU
====================
Nada. E esse é o ponto: o juiz de gravação falhava em silêncio, e o silêncio
custava duas coisas ao mesmo tempo — o lixo não era reprovado (`fails open`) e
CADA escrita de pool pagava ~5s esperando uma resposta que nunca vinha.

MEDIDO, intercalando as duas formas na MESMA sequência, mesma entrada, mesmo
minuto (senão a instabilidade do provedor se disfarça de conclusão — foi o que
me fez atribuir a causa a três coisas erradas antes: a `description`, o `name`
e o `title` do schema, cada uma "explicando" uma amostra pequena e se
invertendo na seguinte):

    como estava (chamada de ferramenta)   0 de 10 responderam
    json_schema nativo                   10 de 10

O MECANISMO
===========
`openai/gpt-oss-20b` é um modelo de RACIOCÍNIO. Pedido como ferramenta, ele
gastava o orçamento inteiro de saída pensando — `finish_reason: length`,
conteúdo VAZIO, 2.048 tokens — e o erro chegava como *"Exceeded maximum output
retries (1)"*, que parece orçamento de retentativa e não é. Ampliar o teto não
resolve: testado até 8.192, todos estouram.

⚠️ E NÃO É O PROVEDOR CAINDO. `temperature=0` e 6 rodadas idênticas davam 6
falhas; trocar o CANAL do mesmo título (`Free Fallin'` de `Tom Petty` para
`Eagles`) fazia responder na hora. Era a forma do pedido, não a saúde da API.

O CUSTO, MEDIDO NO POOL VIVO
============================
Uma faixa que responde custa 0,55s; uma presa custa 5,11s (9,3x). Como sempre
sobrava ao menos uma presa, `station_pool.save` pagava ~9s TODA VEZ — inclusive
re-salvando um pool inteiramente já julgado, onde o comentário do próprio
código promete que "re-saving a warm pool costs nothing".

E ficavam presas para sempre: 6 faixas em 6 pools distintos nunca entravam em
`judgedIds` — "Free Fallin'", "Kokomo", "Meat Grinder", "Jackie Chan",
"Cumbia Sobre El Mar". Uma por pool, eternamente re-perguntada.

O VEREDITO CONTINUA CERTO
=========================
Não é só "responder mais": 12 rodadas idênticas para cada caso, e o juiz segue
separando — `Free Fallin'` mantida, enquanto `Classic Rock Mix | Legendary
Hits`, `White room CREAM Cover SMILE!` e `Best Rock Songs - Video Mix` seguem
reprovados.
"""

from __future__ import annotations

import ast
import inspect
import pathlib

import pytest

from hearqa_ai.shared import agents, recording_judge
from tests.ast_helpers import argumentos_de, chamadas_em


def _fonte_de(modulo, nome: str) -> str:
    """O texto da função no ARQUIVO — a suíte troca símbolos por stubs."""
    fonte = pathlib.Path(modulo.__file__).read_text()
    arvore = ast.parse(fonte)
    for no in ast.walk(arvore):
        if isinstance(no, ast.AsyncFunctionDef | ast.FunctionDef) and no.name == nome:
            return ast.get_source_segment(fonte, no) or ""
    raise AssertionError(f"{nome} não existe em {modulo.__name__}")


class TestOPedidoEhNativo:
    def test_o_juiz_pede_nativo_no_PONTO_DE_CHAMADA(self) -> None:
        """⚠️ A LIGAÇÃO, não a função. `judge_agent` aceitar o parâmetro não
        prova nada se o juiz não o passar — e foi exatamente assim que a
        primeira versão deste conserto ficou verde sem funcionar."""
        fonte = _fonte_de(recording_judge, "_agent")
        assert "judge_agent" in chamadas_em(fonte), (
            "`_agent` não monta mais o agente pelo `judge_agent`"
        )
        nomeados = argumentos_de(fonte, "judge_agent")
        assert nomeados and any("nativo" in args for args in nomeados), (
            "o juiz voltou a pedir a resposta como CHAMADA DE FERRAMENTA — "
            "medido, 0 de 10 chamadas respondem nessa forma e cada falha "
            "custa 5s ao `station_pool.save`"
        )

    def test_o_parametro_chega_ao_agente(self) -> None:
        """Um parâmetro aceito e engolido é pior que um ausente: o chamador
        acredita ter comprado uma proteção que não existe. Este repositório já
        pagou por isso uma vez, com `retries`."""
        visto: dict = {}

        def _espiao(provider, model_id, system_prompt, output_type,
                    retries=1, nativo=False):
            visto["nativo"] = nativo
            return object()

        _espiao.cache_clear = lambda: None  # type: ignore[attr-defined]
        original = agents._cached_agent
        agents._cached_agent = _espiao  # type: ignore[assignment]
        try:
            agents.judge_agent(system_prompt="x", output_type=int, nativo=True)
        finally:
            agents._cached_agent = original  # type: ignore[assignment]

        assert visto.get("nativo") is True, (
            "`nativo` foi engolido entre `judge_agent` e `_cached_agent`"
        )

    def test_o_modo_faz_parte_da_chave_do_cache(self) -> None:
        """`_cached_agent` é `lru_cache`: dois pedidos com modos diferentes não
        podem devolver a MESMA instância, senão quem pede nativo recebe o
        agente de ferramenta pela porta dos fundos."""
        assinatura = inspect.signature(agents._cached_agent.__wrapped__)
        assert "nativo" in assinatura.parameters, (
            "fora da assinatura, o cache devolve o agente com o modo errado"
        )

    def test_o_padrao_continua_sendo_a_ferramenta(self) -> None:
        """⚠️ NÃO É "nativo é melhor". Medido nos outros chamadores, a forma de
        ferramenta responde 6/6 hoje, e forçar o nativo em todos PIOROU
        `musicas_do_pedido` (4/4 → 2 falhas). Quem precisa, pede."""
        for fn in (agents.judge_agent, agents._cached_agent.__wrapped__):
            assert inspect.signature(fn).parameters["nativo"].default is False, (
                "ligar o nativo por padrão muda a forma do pedido de TODOS os "
                "chamadores, inclusive os que respondem bem hoje"
            )


class TestOSchemaNaoCarregaProsa:
    """⚠️ A DOCSTRING DA CLASSE VIRA `description` NO SCHEMA, e o campo com
    `default` sai sem `required`. As duas coisas chegam ao provedor dentro do
    pedido — não são estilo."""

    def test_o_veredito_nao_tem_docstring(self) -> None:
        esquema = recording_judge._Verdict.model_json_schema()
        assert not esquema.get("description"), (
            "a docstring de `_Verdict` voltou e vai junto no schema; a prosa "
            "mora no comentário ACIMA da classe"
        )

    def test_o_campo_do_veredito_e_obrigatorio(self) -> None:
        esquema = recording_judge._Verdict.model_json_schema()
        assert esquema.get("required") == ["not_the_record"], (
            "um `default` no campo o tira do `required`, e o pedido estrito "
            "passa a ser recusado"
        )


class TestAFalhaContinuaAberta:
    """O conserto não pode ter trocado silêncio por veto: uma falha do modelo
    tem de continuar devolvendo `None`, nunca "reprovado"."""

    async def test_uma_falha_devolve_None_e_nao_um_veredito(self, monkeypatch) -> None:
        class _Cai:
            @staticmethod
            async def run(_prompt):
                raise RuntimeError("provedor fora")

        monkeypatch.setattr(recording_judge, "_agent", lambda *_a, **_k: _Cai())
        assert await recording_judge._judge_one("qualquer", "music") is None

    async def test_uma_falha_nao_entra_em_answered(self, monkeypatch) -> None:
        """`answered` é o que distingue "julgado e limpo" de "não deu para
        julgar" — um pool que confunde os dois marca lixo como examinado para
        sempre."""
        class _Cai:
            @staticmethod
            async def run(_prompt):
                raise RuntimeError("provedor fora")

        monkeypatch.setattr(recording_judge, "_agent", lambda *_a, **_k: _Cai())
        reprovados, respondidos = await recording_judge.judge_titles(["a", "b"])
        assert reprovados == set()
        assert respondidos == set(), (
            "uma falha entrou como resposta: o pool vai gravá-la como examinada"
        )


class TestOErroDizQualFoi:
    """MEDIDO em produção: 20 falhas de `reconhecimento` em 24h registraram
    `error="<empty: see error_type>"` — o substituto apontando para um campo
    que o próprio log nunca emitia. `str(TimeoutError())` é vazio."""

    def test_a_falha_registra_o_TIPO_da_excecao(self, capsys) -> None:
        import json

        agents.note_unavailable("recording_judge", TimeoutError())
        linhas = [
            json.loads(l)
            for l in capsys.readouterr().out.splitlines()
            if l.startswith("{")
        ]
        achou = [r for r in linhas if r.get("event") == "ai_provider_unavailable"]
        assert achou, "a falha não foi registrada"
        assert achou[0].get("error_type") == "TimeoutError", (
            "sem o tipo, uma exceção que stringifica vazio vira uma linha que "
            "diz que algo falhou e destrói a pista de qual era a falha"
        )


pytestmark = pytest.mark.anyio
