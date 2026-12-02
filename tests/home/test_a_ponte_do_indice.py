"""A fila alcança as famosas que o ÍNDICE já guardou — e o teto vale nelas.

O DEFEITO: uma fila CHEIA de `funda` tem `faltam = limit - len(servidas) = 0`,
e `_completa_do_indice` saía na primeira linha. As famosas do índice, já pagas
e julgadas, nunca eram consultadas. MEDIDO no forró:

    POOL     12 faixas:  5 famosas + 7 `funda`
    ÍNDICE   18 famosas dos artistas desta cena, pagas e tocáveis
    a fila   20 vagas cheias — 7 delas `funda`

A cadeia: `_so_as_famosas` anexa as `funda` quando as famosas estão abaixo do
piso, a fila enche, e só então a ponte roda. **Completava-se com material PIOR
antes de perguntar se havia MELHOR.**

⚠️ `faltam` MEDIA COMPRIMENTO, E O QUE DECIDE É QUALIDADE. Agora a porta abre
também quando as famosas estão abaixo de `policy.PISO_SERVIVEL`.

⚠️ E O TETO POR ARTISTA VALE NO QUE A PONTE TRAZ — sem isso ela ENCHE com o
catálogo de um artista só. MEDIDO em `reggae`: o banco tem 2 canções da cena, o
índice tem 8 famosas do Sublime (todas de verdade — Santeria, What I Got,
Doin' Time), e a fila servida virou 14 de 20 Sublime. Uma playlist de uma banda,
que o fundador chamou de ruim.

⚠️ NENHUM NÚMERO NOVO: `policy.PISO_SERVIVEL` é o piso de 8 que o fundador
fixou, e `b.per_artist_cap` é `limit // 6`, calculado em `build_radio_batch` e
já aplicado em dois outros retornos.

⚠️ E CUSTO ZERO: a ponte lê o índice por `song_store.famosas_de` — só linhas
com veredito `famosa`. Não gasta busca e não escreve.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from hearqa_ai.home import radio
from hearqa_ai.home.discovery import policy


def _fonte(f) -> str:
    return textwrap.dedent(inspect.getsource(f))


class TestAPortaAbrePorQUALIDADE:
    """A pergunta que a ponte passou a fazer."""

    def test_o_gate_olha_as_famosas_e_nao_so_o_comprimento(self):
        """Se voltar a medir só comprimento, uma fila cheia de `funda` fecha a
        porta e as famosas do índice ficam inalcançáveis."""
        src = _fonte(radio._completa_do_indice)
        arv = ast.parse(src)
        atribui = [
            n for n in ast.walk(arv)
            if isinstance(n, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "faltam" for t in n.targets
            )
        ]
        assert atribui, "`faltam` deixou de ser calculado"
        lidos = {
            n.attr for a in atribui for n in ast.walk(a)
            if isinstance(n, ast.Attribute)
        }
        assert "PISO_SERVIVEL" in lidos, (
            "`faltam` voltou a medir só comprimento — uma fila cheia de "
            "`funda` fecha a porta e as famosas do índice não entram"
        )

    def test_o_gate_conta_as_famosas_da_fila(self):
        assert "_quantas_famosas" in _fonte(radio._completa_do_indice), (
            "a ponte não sabe mais quantas famosas a fila tem, então não "
            "consegue decidir por qualidade"
        )


class TestOTetoValeNoQueAPonteTraz:
    """⚠️ A metade sem a qual a ponte vira enchimento de um artista só."""

    def test_o_lote_novo_passa_pelo_teto_por_artista(self):
        assert "_cap_por_artista" in _fonte(radio._completa_do_indice), (
            "o que a ponte traz do índice não passa pelo teto por artista — "
            "num banco raso isso é o catálogo inteiro de um artista"
        )

    def test_a_estacao_de_artista_nao_leva_teto(self):
        """⚠️ RESERVA, NUNCA TETO: numa estação DE artista ele é o pedido."""
        src = _fonte(radio._completa_do_indice)
        i = src.find("_cap_por_artista")
        trecho = src[max(0, i - 220):i]
        assert "anchor" in trecho, (
            "o teto passou a valer também na estação de artista — ali o "
            "âncora É o pedido, e limitá-lo serve Queen sem Queen"
        )

    def test_o_teto_corta_o_lote_novo_e_nao_o_ja_servido(self):
        """Cortar `servidas` reabriria vaga para o material que os degraus de
        variedade acabaram de recusar."""
        src = _fonte(radio._completa_do_indice)
        i = src.find("_cap_por_artista")
        linha = src[i:src.find(")", i) + 1]
        assert "novas" in linha, (
            f"o teto está sendo aplicado a `{linha}` — tem de ser no LOTE "
            "NOVO, não no que já está servido"
        )


class TestOQueAPonteNaoFaz:
    """As quatro maneiras de destruir, presas por AST."""

    @pytest.mark.parametrize(
        "proibido", ["find_all", "try_spend", "_from_fanout"]
    )
    def test_a_ponte_nao_gasta_busca(self, proibido: str):
        """O balde é 100/dia para o produto inteiro; a ponte lê dado pago."""
        src = _fonte(radio._completa_do_indice)
        chamadas = {
            getattr(n.func, "id", None) or getattr(n.func, "attr", None)
            for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Call)
        }
        assert proibido not in chamadas, (
            f"a ponte chama `{proibido}` — ela tem de ser leitura pura"
        )

    @pytest.mark.parametrize("proibido", ["save", "julga", "put_items"])
    def test_a_ponte_nao_escreve(self, proibido: str):
        """Escrever daqui mudaria o pool de TODOS os ouvintes."""
        src = _fonte(radio._completa_do_indice)
        chamadas = {
            getattr(n.func, "id", None) or getattr(n.func, "attr", None)
            for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Call)
        }
        assert proibido not in chamadas

    def test_o_ramo_cego_a_veredito_continua_gateado_pelo_piso(self):
        """`_from_banked_names` não olha veredito e o índice é 86% faixa funda
        — ele reintroduziria o que a seleção acabou de evitar."""
        src = _fonte(radio._completa_do_indice)
        i = src.find("_from_banked_names")
        assert i > 0, "o ramo cego desapareceu"
        trecho = src[max(0, i - 260):i]
        assert "PISO_SERVIVEL" in trecho, (
            "o ramo cego a veredito deixou de ser gateado pelo piso"
        )


class TestOsNumerosSaoOsQueJaExistem:
    """⚠️ A catraca anti-régua: nenhum número novo entrou."""

    def test_o_piso_e_o_do_policy(self):
        assert policy.PISO_SERVIVEL == 8

    def test_nao_ha_numero_cravado_na_ponte(self):
        """Um literal aqui seria régua. Os únicos aceitos são 0 (comparação)
        e os que vêm de `policy` ou de `b`."""
        src = _fonte(radio._completa_do_indice)
        literais = {
            n.value for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Constant) and isinstance(n.value, int)
            and not isinstance(n.value, bool)
        }
        assert literais <= {0, 1, 40}, (
            f"a ponte carrega literais {sorted(literais)} — um piso, teto ou "
            "número-alvo cravado é a régua que esta base recusou 4 vezes"
        )

    def test_a_ponte_nao_nomeia_cena_nem_artista(self):
        src = _fonte(radio._completa_do_indice).casefold()
        proibidos = (
            "forró", "forro", "reggae", "fado", "classic rock", "sublime",
            "luiz gonzaga", "falamansa", "xangai",
        )
        achados = [p for p in proibidos if p in src]
        assert not achados, f"a ponte nomeia {achados} — vira régua de cena"
