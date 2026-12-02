"""A reserva tem de sobreviver até a promoção por fama — e não além dela.

O DEFEITO MEDIDO
================
`_completa_a_fila` (o caminho FRIO) cortava o lote antes de promover:

    servidas = (await _drop_unheard(pool, seed))[:b.limit]   # 40 -> 20
    ...
    servidas = _so_as_famosas(servidas, b.vereditos, b.limit) # escolhe 20 de 20

`_spaced` pediu `_com_reserva(b.limit)` candidatos justamente porque intercala
por artista: a SEGUNDA famosa de um artista já representado vai para a cauda
POR CONSTRUÇÃO. Cortando em 20 antes da promoção, uma famosa na posição 25
nunca é considerada.

⚠️ TRÊS DE QUATRO SÍTIOS JÁ PASSAVAM RESERVA — este era o único fora:

    quente       `radio.py`      `_so_as_famosas(espacado, …, _com_reserva(limit))`
    publicação   `fila.py`       `_publica_as_famosas`, reserva nos dois argumentos
    ordenação    `ordenacao.py`  reserva, e devolve sem truncar
    FRIO         `radio.py`      `[:b.limit]` cru

MEDIDO com a distribuição real de um pool vivo (15 famosas, 25 fundas, as
famosas espalhadas pela cauda como `_spaced` as deixa):

    entrada de 20 ->  7 famosas servidas
    entrada de 40 -> 15 famosas servidas

⚠️ E A RESERVA NÃO PODE ESCAPAR PARA O CLIENTE. `queue_builder` corta em
`limit`, mas o endpoint do refil NÃO — ele devolveria as 40. Por isso os DOIS
retornos de `_completa_a_fila` truncam, e é isso que a segunda classe prende.

⚠️ `_so_as_famosas` NÃO TINHA NENHUM TESTE COMPORTAMENTAL. O único que a
mencionava verificava ordem de chamada por AST. A suíte verde não distinguia
reserva de corte cru em sítio nenhum.

⚠️ ESTE ARQUIVO NÃO CHAMA A REDE NEM GASTA COTA.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "hearqa_ai"
_RADIO = "home/radio.py"


def _funcao(relativo: str, nome: str):
    """A árvore de uma função, lida do DISCO.

    Não usa `inspect.getsource`: `radio` exporta nomes que sombreiam o próprio
    módulo em alguns pontos, e ler o disco também sobrevive a um edit durante a
    suíte.
    """
    arvore = ast.parse((_SRC / relativo).read_text(encoding="utf-8"))
    for no in ast.walk(arvore):
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and no.name == nome:
            return no
    raise AssertionError(f"`{nome}` não existe mais em {relativo}")


def _env(id_: str, artista: str, titulo: str):
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    return MediaEnvelope(
        id=id_, src=id_, title=titulo, subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestOCorteNaoVemAntesDaPromocao:
    """A guarda central: `_drop_unheard` não pode entregar já truncado."""

    def test_o_lote_nao_e_cortado_antes_de_so_as_famosas(self) -> None:
        """⚠️ O DEFEITO ERA UM `[:b.limit]` NA ATRIBUIÇÃO.

        `servidas = (await _drop_unheard(...))[:b.limit]` fazia a promoção
        escolher as melhores 20 de 20 em vez de 20 de 40.
        """
        f = _funcao(_RADIO, "_completa_a_fila")
        atribuicoes_de_drop = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Assign)
            and any(
                isinstance(c, ast.Call)
                and (getattr(c.func, "id", "") or getattr(c.func, "attr", ""))
                == "_drop_unheard"
                for c in ast.walk(no.value)
            )
        ]
        assert atribuicoes_de_drop, (
            "`_completa_a_fila` não atribui mais o resultado de `_drop_unheard` "
            "— esta guarda parou de olhar para o lugar certo"
        )
        for no in atribuicoes_de_drop:
            assert not any(
                isinstance(x, ast.Subscript) for x in ast.walk(no.value)
            ), (
                "o resultado de `_drop_unheard` é cortado na própria "
                "atribuição. A reserva que `_spaced` pediu morre aqui, e "
                "`_so_as_famosas` volta a escolher 20 de 20 — uma famosa que o "
                "rodízio por artista empurrou para a posição 25 nunca é "
                "considerada."
            )

    def test_a_promocao_recebe_a_reserva(self) -> None:
        """O terceiro argumento de `_so_as_famosas` é `_com_reserva(...)`,
        nunca `b.limit` cru — é ele que diz quantas a promoção pode manter."""
        f = _funcao(_RADIO, "_completa_a_fila")
        chamadas = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Call)
            and (getattr(no.func, "id", "") or getattr(no.func, "attr", ""))
            == "_so_as_famosas"
        ]
        assert chamadas, "`_completa_a_fila` não promove mais por fama"
        for c in chamadas:
            nomes = {
                getattr(x.func, "id", "") or getattr(x.func, "attr", "")
                for a in c.args for x in ast.walk(a)
                if isinstance(x, ast.Call)
            }
            assert "_com_reserva" in nomes, (
                "`_so_as_famosas` é chamada com o limite cru. Mesmo recebendo "
                "40 candidatos ela devolveria 20 — mas o CORTE dela é o teto "
                "do que pode sair, e sem reserva a folga que cobre o filtro de "
                "`exclude` do cliente desaparece."
            )

    def test_a_contagem_de_famosas_e_sobre_as_que_vao_tocar(self) -> None:
        """⚠️ A OUTRA METADE, e sem ela o conserto vira um bug novo.

        `servidas` passa a carregar folga, e `quem_completa` compara este
        número com `b.limit` para decidir se vale esperar a colheita. Contar as
        40 responderia "já tenho famosas de sobra" quando a fila de 20 não tem
        — e o degrau que busca as que faltam nunca rodaria.
        """
        f = _funcao(_RADIO, "_completa_a_fila")
        contagens = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Call)
            and (getattr(no.func, "id", "") or getattr(no.func, "attr", ""))
            == "_quantas_famosas"
        ]
        assert contagens, "`_completa_a_fila` não conta mais as famosas servidas"
        for c in contagens:
            assert c.args and isinstance(c.args[0], ast.Subscript), (
                "`_quantas_famosas` recebe a lista COM reserva. Com 40 itens a "
                "contagem infla, `quem_completa` conclui que a fila está "
                "cheia de famosas, e a colheita que preencheria as vagas "
                "reais nunca é agendada."
            )


class TestAReservaNaoEscapaParaOCliente:
    """⚠️ A METADE QUE DECIDE SE O CONSERTO É SEGURO.

    `queue_builder` corta em `limit`, mas o endpoint do refil NÃO. Um retorno
    sem corte entregaria 40 faixas ao cliente — defeito pior que o original.
    """

    def test_todos_os_retornos_truncam(self) -> None:
        f = _funcao(_RADIO, "_completa_a_fila")
        retornos = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Return) and no.value is not None
        ]
        assert len(retornos) >= 2, (
            f"`_completa_a_fila` tem {len(retornos)} retorno(s) com valor. "
            "Este arquivo registra QUATRO bugs de uma regra corrigida num "
            "retorno e esquecida no outro — se a função foi reestruturada, "
            "esta guarda precisa ser refeita, não removida."
        )
        # Um `return nome` vale pelo que foi atribuído a `nome` — o rastro
        # (`passo`) precisa do resultado numa variável antes de devolvê-lo, e
        # isso não muda onde o corte acontece.
        atribuicoes = {
            no.targets[0].id: no.value
            for no in ast.walk(f)
            if isinstance(no, ast.Assign) and len(no.targets) == 1
            and isinstance(no.targets[0], ast.Name)
        }
        for r in retornos:
            # ⚠️ DUAS FORMAS LEGÍTIMAS DE CORTAR, e MEDI a segunda depois de
            # escrever esta guarda errada: o terceiro retorno delega a
            # `_completa_repetindo(..., limit=b.limit)`, que abre com
            # `disponiveis[:limit]` e corta por DENTRO. Exigir um slice
            # literal aqui ficaria vermelho com o código correto.
            valor = r.value
            if isinstance(valor, ast.Name) and valor.id in atribuicoes:
                valor = atribuicoes[valor.id]
            corta_por_slice = isinstance(valor, ast.Subscript)
            corta_por_limite = isinstance(valor, ast.Call) and any(
                kw.arg == "limit" for kw in valor.keywords
            )
            assert corta_por_slice or corta_por_limite, (
                f"o retorno da linha {r.lineno} devolve a lista sem corte nem "
                "`limit=`. Com a reserva ligada isso são 40 faixas, e o "
                "endpoint do refil não corta — o cliente receberia o dobro da "
                "fila."
            )


class TestAPromocaoAproveitaAReserva:
    """O comportamento, com a distribuição medida num pool vivo."""

    def _lote(self, famosas: int, fundas: int):
        """15 famosas e 25 fundas, as famosas na CAUDA.

        ⚠️ É ASSIM QUE `_spaced` DEIXA O LOTE, e é o que torna o teste
        discriminante: com as famosas no início, cortar em 20 não perderia
        nenhuma e a mutação sobreviveria.
        """
        envs: list = []
        vereditos: dict[str, str | None] = {}
        from hearqa_ai.home.discovery import fame

        for i in range(fundas):
            e = _env(f"d{i}", f"Ato Funda {i}", f"Musica Funda {i}")
            envs.append(e)
            vereditos[fame.chave_de(e).sk] = "funda"
        for i in range(famosas):
            e = _env(f"f{i}", f"Ato Famoso {i}", f"Musica Famosa {i}")
            envs.append(e)
            vereditos[fame.chave_de(e).sk] = "famosa"
        return envs, vereditos

    def test_a_entrada_maior_serve_mais_famosas(self) -> None:
        """⚠️ O NÚMERO QUE JUSTIFICA O CONSERTO: 7 contra 15."""
        from hearqa_ai.home.fila import _com_reserva, _so_as_famosas
        from hearqa_ai.home.ordenacao import _quantas_famosas

        envs, vereditos = self._lote(famosas=15, fundas=25)
        limite = 20

        cortado = _so_as_famosas(envs[:limite], vereditos, limite)
        com_reserva = _so_as_famosas(envs, vereditos, _com_reserva(limite))

        n_cortado = _quantas_famosas(cortado[:limite], vereditos)
        n_reserva = _quantas_famosas(com_reserva[:limite], vereditos)

        assert n_reserva > n_cortado, (
            f"cortar antes da promoção serve {n_cortado} famosas e manter a "
            f"reserva serve {n_reserva}. Se os dois empatam, ou o lote de "
            "teste deixou de ter famosas na cauda, ou a promoção parou de "
            "aproveitar o material extra."
        )
        assert n_reserva == 15, (
            f"com reserva saíram {n_reserva} famosas de 15 disponíveis — a "
            "promoção deveria levar todas, porque há vaga para 20."
        )

    def test_a_fila_entregue_nunca_passa_do_limite(self) -> None:
        """A reserva é material para escolher, não fila para entregar.

        ⚠️ ESTE TESTE AFIRMAVA `== 20` COM 15 FAMOSAS E 25 FUNDAS, e isso era a
        regra antiga: o comprimento mandava e as 5 vagas restantes eram
        preenchidas com `funda`. O fundador inverteu em 2026-11-22 — *"podemos
        retornar menos de 20 musicas (...) mas o que trazer precisa ser famoso
        e sem repeticao"*. Com 15 famosas (acima de `PISO_SERVIVEL`), a
        resposta certa é 15, e nenhuma `funda` entra.

        O que o teste continua prendendo é o que o nome dele diz: a fila
        entregue NUNCA passa do limite, mesmo com a reserva cheia de material.
        """
        from hearqa_ai.home.fila import _com_reserva, _so_as_famosas

        envs, vereditos = self._lote(famosas=15, fundas=25)
        promovidas = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(promovidas) <= 20, "a reserva escapou para a fila entregue"
        assert len(promovidas) == 15, (
            "acima do piso a fila entrega só as famosas — uma `funda` entrou "
            "para encher vaga, que é a regra que o fundador revogou"
        )

    @pytest.mark.parametrize("sem_veredito", [0, 10, 40])
    def test_abstencao_nunca_e_removida(self, sem_veredito: int) -> None:
        """⚠️ A CATRACA ANTI-OVERFIT, e ela vale mais que o conserto.

        `_so_as_famosas` PROMOVE, nunca filtra. Uma faixa sem veredito ("não
        sei") completa a fila — filtrar `!= "famosa"` apagaria enka, qawwali e
        fado inteiros no dia em que o juiz ficar mudo.
        """
        from hearqa_ai.home.fila import _com_reserva, _so_as_famosas

        envs = [_env(f"s{i}", f"Ato {i}", f"Musica {i}") for i in range(sem_veredito)]
        # Vereditos NÃO VAZIO (vazio é um early-return), mas sem nenhuma das
        # faixas deste lote: é o estado "o juiz não conhece esta cena".
        vereditos: dict[str, str | None] = {"s1|outro|outra": "famosa"}
        saida = _so_as_famosas(envs, vereditos, _com_reserva(20))
        assert len(saida) == min(sem_veredito, _com_reserva(20)), (
            f"{sem_veredito} faixas sem veredito entraram e {len(saida)} "
            "saíram. Abstenção não é reprovação: uma cena que o Last.fm não "
            "cataloga ficaria sem fila nenhuma."
        )

    def test_so_famosas_nao_perde_vaga_para_funda(self) -> None:
        """Com famosas de sobra, nenhuma funda entra."""
        from hearqa_ai.home.discovery import fame
        from hearqa_ai.home.fila import _com_reserva, _so_as_famosas

        envs, vereditos = self._lote(famosas=30, fundas=25)
        saida = _so_as_famosas(envs, vereditos, _com_reserva(20))[:20]
        for e in saida:
            assert vereditos[fame.chave_de(e).sk] == "famosa", (
                "uma faixa funda ocupou vaga havendo 30 famosas no lote"
            )
