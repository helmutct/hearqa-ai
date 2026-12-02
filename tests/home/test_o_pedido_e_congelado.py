"""O PEDIDO não muda; o ESTADO DE TRABALHO muda. Duas vidas, duas classes.

⚠️ O QUE ISTO CONSERTA — a causa real da ilegibilidade do `radio.py`.

`_Batch` tinha **32 campos mutáveis compartilhados por 16 funções**. Com isso,
toda pergunta sobre comportamento virava *"quem escreveu nele antes desta
linha?"* — e responder obrigava a ler o arquivo inteiro. Contagem de linhas era
sintoma; isto era a doença.

MEDIDO antes de cortar, por AST, contando `Store`, mutação por método
(`.append`/`[x]=`) e ESCAPE (campo passado como argumento a quem pode mutá-lo):

    13 campos NUNCA mudam depois de construidos  -> `Requisicao`, frozen
    19 campos mudam                              -> `_Batch`, como antes

⚠️ A PRIMEIRA MEDIÇÃO ESTAVA ERRADA E QUASE QUEBROU PRODUÇÃO. Ela disse "21
imutáveis" porque só varreu funções de topo que recebem `b`. Mas `admit` e
`_recusa` mutam `pool`, `per_artist` e `recusas` via `self.`, e `seen` /
`seen_song_keys` / `shared_*` ESCAPAM para `dedupe.e_duplicata`, que muta os
conjuntos que recebe. Congelar aquela lista teria quebrado o único
`pool.append` do módulo inteiro.

⚠️ AS 70 LEITURAS NÃO MUDARAM. `b.limit`, `b.anchor`, `b.seed` continuam
funcionando, por propriedades que delegam à `Requisicao`. É isso que fez a
separação ser um corte de uma classe em duas, e não uma reescrita de 70 sítios
— que é exatamente onde os erros cegos de texto acontecem.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect

from hearqa_ai.home import radio


def _requisicao() -> radio.Requisicao:
    return radio.Requisicao(
        seed="samba", anchor="", country="BR", lang=None, limit=20,
        user_sub="u", genre=True, youtube_down=False,
    )


class TestOPedidoNaoMuda:
    def test_reatribuir_um_campo_do_pedido_levanta(self) -> None:
        """⚠️ SEM ISTO O REFACTOR É DECORAÇÃO. `frozen=True` é a única coisa
        que transforma "estes campos não mudam" de comentário em garantia."""
        r = _requisicao()
        try:
            r.limit = 99  # type: ignore[misc]
        except dataclasses.FrozenInstanceError:
            return
        raise AssertionError(
            "`Requisicao` deixou reatribuir `limit` — se o `frozen=True` caiu, "
            "o leitor voltou a ter de procurar quem escreveu no campo"
        )

    def test_o_lote_expoe_o_pedido_como_somente_leitura(self) -> None:
        """As 70 leituras continuam `b.limit`, mas ninguém escreve por ali."""
        b = radio._Batch(requisicao=_requisicao(), seeds=["samba"])
        assert b.limit == 20 and b.country == "BR" and b.seed == "samba"
        try:
            b.limit = 99  # type: ignore[misc]
        except AttributeError:
            return
        raise AssertionError("`b.limit` virou gravável — a propriedade sumiu")


class TestOEstadoDeTrabalhoAindaMuda:
    def test_o_lote_continua_acumulando(self) -> None:
        """⚠️ O OUTRO LADO DO CONTRATO. Congelar demais quebraria `admit`, que
        é o único `pool.append` do módulo — toda faixa de toda fonte passa ali.
        """
        b = radio._Batch(requisicao=_requisicao(), seeds=["samba"])
        b.pool.append("faixa")  # type: ignore[arg-type]
        b.vereditos["sk"] = "famosa"
        b.recusas["duplicata"] = 1
        assert b.pool and b.vereditos and b.recusas


class TestASeparacaoNaoRegride:
    def test_nenhum_campo_do_pedido_voltou_a_ser_mutavel(self) -> None:
        """⚠️ A CATRACA. Um campo novo em `Requisicao` que alguém escreva vira
        `FrozenInstanceError` em produção — e um campo de trabalho declarado ali
        por engano é o bug silencioso que esta separação existe para impedir.

        Então: todo campo de `Requisicao` tem de ser lido, nunca escrito, em
        `radio.py` inteiro. Por AST, porque os nomes aparecem em comentários.
        """
        campos = {f.name for f in dataclasses.fields(radio.Requisicao)}
        arv = ast.parse(inspect.getsource(radio))
        escritos: set[str] = set()
        for no in ast.walk(arv):
            if (
                isinstance(no, ast.Attribute)
                and isinstance(no.ctx, ast.Store)
                and isinstance(no.value, ast.Name)
                and no.value.id in {"b", "self"}
                and no.attr in campos
            ):
                escritos.add(no.attr)
        assert not escritos, (
            f"campos do PEDIDO sendo escritos: {sorted(escritos)} — ou o campo "
            "é de trabalho e está na classe errada, ou a escrita é um bug"
        )

    def test_o_pedido_carrega_os_campos_que_a_medicao_apontou(self) -> None:
        """Se um campo migrar de classe, esta lista tem de ser remedida — não
        ajustada para passar."""
        campos = {f.name for f in dataclasses.fields(radio.Requisicao)}
        assert campos == {
            "seed", "anchor", "country", "lang", "limit", "user_sub", "genre",
            "youtube_down", "background_capable", "per_artist_cap",
            "atribuicao_do_alvo", "pedido", "funil",
        }, f"a fronteira mudou: {sorted(campos)}"
