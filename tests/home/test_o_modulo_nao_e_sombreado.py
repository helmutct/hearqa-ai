"""Nenhuma função de `radio.py` reatribui o nome de um MÓDULO importado.

POR QUE ISTO EXISTE
===================
`_do_pool_guardado` — o caminho do pool QUENTE, que responde quase toda
requisição real — tinha esta linha:

    fame = await fame.cached_fame_tables(fresh)

O `=` faz de `fame` uma variável LOCAL **em todo o corpo da função**, não só
dali para baixo. Então as três leituras do módulo mais abaixo
(`fame.sinais_da_fama`, `fame.fame_score_of`, `fame.ordem_da_cena`) passam a
ler a local, e a própria linha acima levanta:

    UnboundLocalError: cannot access local variable 'fame'
    where it is not associated with a value

⚠️ A SUÍTE INTEIRA FICAVA VERDE — 1.806 testes — porque nenhum deles alcança
esse caminho com um pool quente de verdade. Foi achado por ACIDENTE: o
`/hea-estacao` quebrou ao medir uma estação na segunda visita, quando o pool
já existia.

⚠️ E O VALOR NUNCA ERA LIDO. A tabela devolvida não é usada entre a atribuição
e o próximo uso do módulo — a chamada existe pelo EFEITO (popular o cache de
fama). Ou seja: a atribuição era só dano, e o conserto é tirar o nome e manter
a chamada.

Introduzido por `d53c33b1` ("os sinais de fama voltam para fame.py"): quando
`sinais_da_fama` saiu de `radio.py` para `discovery/fame.py`, as chamadas
passaram a ser qualificadas por módulo — e uma variável local que por acaso se
chamava igual virou uma bomba.

⚠️ POR AST, e é isto que torna o teste útil para o FUTURO: ele não procura a
linha conhecida, procura o PADRÃO. Qualquer função que reatribua o nome de um
módulo importado no topo fica vermelha, incluindo nomes que ainda não existem.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_HOME = pathlib.Path(__file__).resolve().parents[2] / "src/hearqa_ai/home"

#: Os módulos onde o padrão já apareceu ou pode aparecer: os que importam
#: vários irmãos por nome e têm funções longas.
_VARRIDOS = ["radio.py", "ordenacao.py", "fila.py"]


def _modulos_importados(arv: ast.Module) -> set[str]:
    """Os nomes que, no topo do arquivo, são MÓDULOS."""
    nomes: set[str] = set()
    for no in arv.body:
        if isinstance(no, ast.ImportFrom) and no.module:
            # `from x.y import a, b` — a e b podem ser módulos ou símbolos.
            # Consideramos candidatos todos; o filtro real é a reatribuição.
            for a in no.names:
                nomes.add(a.asname or a.name)
        elif isinstance(no, ast.Import):
            for a in no.names:
                nomes.add(a.asname or a.name.split(".")[0])
    return nomes


def _sombreamentos(arquivo: pathlib.Path) -> list[str]:
    """Funções que atribuem a um nome importado no topo E o usam como módulo.

    ⚠️ AS DUAS CONDIÇÕES, e a segunda evita o falso positivo: reatribuir um
    nome importado é legítimo quando a função não o usa mais como módulo
    (um parâmetro chamado `policy`, por exemplo). O defeito é atribuir E
    chamar `nome.algo()` no mesmo corpo — aí o Python resolve tudo para a
    local e levanta.
    """
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))
    importados = _modulos_importados(arv)

    achados: list[str] = []
    for no in ast.walk(arv):
        if not isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        atribuidos: dict[str, int] = {}
        for n in ast.walk(no):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                if n.id in importados:
                    atribuidos.setdefault(n.id, n.lineno)
        if not atribuidos:
            continue
        # usado como módulo? `nome.atributo`
        for n in ast.walk(no):
            if (
                isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name)
                and n.value.id in atribuidos
            ):
                achados.append(
                    f"{no.name}: atribui `{n.value.id}` na linha "
                    f"{atribuidos[n.value.id]} e usa `{n.value.id}."
                    f"{n.attr}` na linha {n.lineno}"
                )
                break
    return achados


class TestNenhumModuloESombreado:
    @pytest.mark.parametrize("nome", _VARRIDOS)
    def test_nenhuma_funcao_reatribui_um_modulo_que_usa(self, nome: str) -> None:
        achados = _sombreamentos(_HOME / nome)
        assert not achados, (
            f"{nome} sombreia um módulo importado:\n  " + "\n  ".join(achados)
            + "\n\nO `=` torna o nome LOCAL em todo o corpo da função, então as "
            "leituras do módulo levantam `UnboundLocalError` — inclusive ANTES "
            "da linha que atribui. Renomeie a variável local."
        )

    def test_os_arquivos_varridos_existem(self) -> None:
        """⚠️ Um `parametrize` sobre arquivos inexistentes passa vazio."""
        for nome in _VARRIDOS:
            assert (_HOME / nome).is_file(), f"{nome} não existe mais"

    def test_a_varredura_PEGA_o_padrao_de_verdade(self, tmp_path) -> None:
        """A asserção pode ficar vermelha? Reconstrói o defeito exato."""
        falso = tmp_path / "falso.py"
        falso.write_text(
            "from hearqa_ai.home.discovery import fame\n"
            "async def f(x):\n"
            "    fame = await fame.cached_fame_tables(x)\n"
            "    return fame.sinais_da_fama(x)\n",
            encoding="utf-8",
        )
        achados = _sombreamentos(falso)
        assert any("fame" in a for a in achados), (
            "a varredura não achou o sombreamento que ela existe para pegar"
        )

    def test_uma_local_com_outro_nome_nao_e_acusada(self, tmp_path) -> None:
        """A outra metade: o conserto correto tem de passar."""
        ok = tmp_path / "ok.py"
        ok.write_text(
            "from hearqa_ai.home.discovery import fame\n"
            "async def f(x):\n"
            "    tabelas = await fame.cached_fame_tables(x)\n"
            "    return tabelas, fame.sinais_da_fama(x)\n",
            encoding="utf-8",
        )
        assert _sombreamentos(ok) == []
