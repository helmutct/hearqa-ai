"""As DUAS saídas de `build_radio_batch` recebem o mesmo tratamento.

⚠️ ESTE ARQUIVO EXISTE PORQUE O MESMO DEFEITO APARECEU QUATRO VEZES, sempre na
mesma forma: uma saída é consertada e a irmã fica para trás. O sintoma nunca é
erro — é o caminho QUENTE (o que atende quase toda requisição) servindo pior
que o frio, em silêncio.

    1. `_drop_unheard` nasceu só no retorno final e nunca rodava no comum
    2. o preenchimento da fila entrou só na saída fria (fila de 11 virava
       resposta final no ramo quente)
    3. a escada da similaridade parava no `if not cenas: return servidas`,
       que é justamente o caso Kash Doll
    4. `country` foi passado só numa das duas chamadas de `completa_a_fila` —
       um ouvinte no Brasil receberia a prateleira universal em vez de samba

`build_radio_batch` tem duas saídas porque tem dois caminhos: o pool QUENTE
(cacheado, responde a maioria) e o FRIO (busca as fontes). Toda regra que
decide o CONTEÚDO da fila precisa correr nos dois.
"""

from __future__ import annotations

import ast
import inspect

import pytest

from hearqa_ai.home import radio


def _chamadas_de(nome_da_funcao: str, alvo: str) -> list[ast.Call]:
    """As chamadas a `alvo` dentro de `nome_da_funcao`, por AST.

    ⚠️ POR AST, NUNCA POR TEXTO: os comentários deste arquivo CITAM os nomes
    que descrevem, e uma busca textual conta a citação como se fosse chamada —
    foi assim que 30 arquivos da suíte antiga ficavam vermelhos com
    comportamento idêntico.
    """
    fonte = inspect.getsource(getattr(radio, nome_da_funcao))
    arv = ast.parse(fonte)
    return [
        no for no in ast.walk(arv)
        if isinstance(no, ast.Call)
        and (
            (isinstance(no.func, ast.Attribute) and no.func.attr == alvo)
            or (isinstance(no.func, ast.Name) and no.func.id == alvo)
        )
    ]


class TestOMercadoViajaNasDuasSaidas:
    def test_toda_chamada_de_completa_a_fila_passa_country(self) -> None:
        """⚠️ O DEFEITO Nº 4, prendido.

        Sem `country`, `stations_for(None)` devolve a prateleira UNIVERSAL —
        e o último degrau serve pop global a quem pediu um artista brasileiro.
        Não quebra nada; só entrega pior, no caminho mais usado.
        """
        chamadas = _chamadas_de("build_radio_batch", "completa_a_fila")
        assert len(chamadas) >= 2, (
            f"esperava as DUAS saídas, achei {len(chamadas)} — se virou uma, "
            "confirme que o outro caminho não ficou sem completar a fila"
        )
        sem_mercado = [
            c.lineno for c in chamadas
            if not any(k.arg == "country" for k in c.keywords)
        ]
        assert not sem_mercado, (
            f"{len(sem_mercado)} chamada(s) sem `country` (linhas relativas "
            f"{sem_mercado}) — o último degrau cairia na prateleira universal"
        )

    def test_toda_chamada_passa_o_que_ja_foi_servido(self) -> None:
        """⚠️ O DEFEITO Nº 2. Sem `ja_servidas`, o degrau SUBSTITUI em vez de
        COMPLETAR, e a fila que já existia é descartada."""
        chamadas = _chamadas_de("build_radio_batch", "completa_a_fila")
        sem = [
            c.lineno for c in chamadas
            if not any(k.arg == "ja_servidas" for k in c.keywords)
        ]
        assert not sem, f"chamada(s) sem `ja_servidas`: {sem}"


class TestOsDoisRetornosConferemOTamanho:
    def test_nenhum_return_lote_sem_conferir_limit(self) -> None:
        """⚠️ O DEFEITO Nº 1 e Nº 3. Uma fila de 11 não pode virar resposta
        final: todo `return lote` fica sob uma conferência de comprimento."""
        fonte = inspect.getsource(radio.build_radio_batch)
        arv = ast.parse(fonte)
        desguardados = []
        for no in ast.walk(arv):
            if not isinstance(no, ast.If):
                continue
            teste = ast.unparse(no.test)
            for n in no.body:
                if not (isinstance(n, ast.Return) and n.value is not None):
                    continue
                if ast.unparse(n.value).strip() != "lote":
                    continue
                if not ("len(lote)" in teste and "limit" in teste):
                    desguardados.append(n.lineno)
        assert not desguardados, (
            f"{len(desguardados)} `return lote` sem conferir o comprimento "
            f"(linhas relativas {desguardados})"
        )
