"""Cada faixa guardada no pool diz QUAL BUSCA a trouxe.

⚠️ O DEFEITO QUE ISTO CONSERTA É A FALTA DE UMA RESPOSTA, não uma fila errada.
Medido no pool vivo de `forro`: 16 das 45 faixas guardadas vieram de uma busca
pelo cantor *Xangai*, e com elas entraram Orange Caramel ("Shanghai Romance",
k-pop), Nicki Minaj ("Shanghai") e Lee Marrow (italo-disco de 1985). A pergunta
"como isso entrou numa estação de forró?" não tinha como ser respondida: a
linha guardada tem título, canal e id do vídeo, e nada sobre o pedido que a
trouxe.

O pool não tem prazo de validade e é compartilhado por todos os ouvintes, então
esse anonimato era permanente — e nenhum conserto de ordenação o alcançaria.

⚠️ O QUE ESTE ARQUIVO **NÃO** PRENDE: que a semente seja "certa". Isto é
procedência, não juízo. Nada no produto lê `achadoPor` para decidir — se um dia
ler, vira régua por nome, que é o que este produto recusa.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RAIZ / "src"))

from hearqa_ai.home.schemas import MediaEnvelope  # noqa: E402
from tests.ast_helpers import envelope  # noqa: E402


class TestOCampoExisteESobreviveAoBanco:
    def test_o_envelope_aceita_a_procedencia(self) -> None:
        e = envelope("Pequenina", "Xangai", achadoPor="Xangai")
        assert e.achadoPor == "Xangai"

    def test_ausente_por_padrao(self) -> None:
        """O que já está salvo não tem o campo, e isso é correto: o passado
        não é reconstruível, e inventar uma semente seria pior que admitir
        que não se sabe."""
        assert envelope("Asa Branca", "Luiz Gonzaga").achadoPor is None

    def test_sobrevive_a_ida_e_volta_do_banco(self) -> None:
        """⚠️ O POOL GUARDA `model_dump_json`. Um campo que não sobrevive à
        serialização não existe para quem investiga depois — que é o único
        momento em que ele serve."""
        original = envelope("Estampas Eucalol", "Xangai", achadoPor="Xangai")
        voltou = MediaEnvelope.model_validate_json(original.model_dump_json())
        assert voltou.achadoPor == "Xangai"

    def test_uma_linha_antiga_sem_o_campo_ainda_carrega(self) -> None:
        """As 45 faixas já salvas não têm `achadoPor`. Se a leitura quebrasse
        nelas, este conserto apagaria todas as estações existentes."""
        antiga = (
            '{"id":"yt:v1","kind":"music","adapter":"youtube","title":"Asa Branca",'
            '"subtitle":"Luiz Gonzaga","src":"v1",'
            '"provider":{"id":"youtube","label":"YouTube"}}'
        )
        assert MediaEnvelope.model_validate_json(antiga).achadoPor is None


class TestAProcedenciaNAODecideNada:
    """⚠️ A GUARDA CONTRA A RÉGUA PELA PORTA DOS FUNDOS. Procedência que
    pontua vira "faixa trazida pela semente X vale menos", que é uma regra por
    nome — exatamente o que o produto recusa."""

    def test_nenhuma_funcao_de_decisao_le_o_campo(self) -> None:
        import subprocess

        saida = subprocess.run(
            ["grep", "-rn", "achadoPor", str(_RAIZ / "src" / "hearqa_ai")],
            capture_output=True, text=True,
        ).stdout
        decisores = [
            ln for ln in saida.splitlines()
            if any(d in ln for d in ("ordenacao.py", "fila.py", "fame.py", "track_quality.py"))
        ]
        assert not decisores, (
            "uma função que ORDENA ou PONTUA passou a ler a procedência:\n  "
            + "\n  ".join(decisores)
            + "\n\nIsto é rastro, não juízo — ver o docstring de `achadoPor`."
        )


class TestOFanOutCarimbaASementeCERTA:
    """⚠️ O PAR SEMENTE→RESULTADO, e não "um campo preenchido". Carimbar a
    semente errada seria pior que não carimbar: mandaria quem investiga para
    o pedido errado, com a confiança de um dado gravado."""

    @pytest.mark.asyncio
    async def test_cada_faixa_leva_a_semente_que_a_achou(self, monkeypatch) -> None:
        from hearqa_ai.home import radio

        achados = {
            "Luiz Gonzaga": envelope("Asa Branca", "Luiz Gonzaga", vid="g1"),
            "Xangai": envelope("Pequenina", "Xangai", vid="x1"),
            "Falamansa": envelope("Xote da Alegria", "Falamansa", vid="f1"),
        }

        async def _find_all(semente, **kw):
            return achados[semente], []

        monkeypatch.setattr(radio, "find_all", _find_all)

        b = _batch(list(achados))
        await radio._from_fanout(b, max_buscas=3, search_lang="pt")

        carimbos = {e.title: e.achadoPor for e in b.pool}
        assert carimbos == {
            "Asa Branca": "Luiz Gonzaga",
            "Pequenina": "Xangai",
            "Xote da Alegria": "Falamansa",
        }, f"a semente foi trocada entre faixas: {carimbos}"

    @pytest.mark.asyncio
    async def test_uma_busca_que_falha_nao_desloca_as_outras(self, monkeypatch) -> None:
        """⚠️ O `gather` devolve na ordem das sementes INCLUSIVE as exceções.
        Se o emparelhamento ignorasse a falha em vez de consumi-la, toda faixa
        seguinte levaria a semente da anterior — um dado errado e confiante."""
        from hearqa_ai.home import radio

        async def _find_all(semente, **kw):
            if semente == "Xangai":
                raise RuntimeError("a busca caiu")
            return envelope(f"musica de {semente}", semente, vid=semente[:3]), []

        monkeypatch.setattr(radio, "find_all", _find_all)

        b = _batch(["Xangai", "Falamansa"])
        await radio._from_fanout(b, max_buscas=2, search_lang="pt")

        assert [(e.title, e.achadoPor) for e in b.pool] == [
            ("musica de Falamansa", "Falamansa")
        ]


def _batch(sementes: list[str]):
    """Um `_Batch` mínimo, com o pedido congelado que o fan-out lê."""
    from hearqa_ai.home.radio import Requisicao, _Batch

    return _Batch(
        seeds=sementes,
        requisicao=Requisicao(
            seed=sementes[0], anchor="", country="BR", lang="pt", limit=20,
            user_sub="teste", genre=True, youtube_down=False,
        ),
    )
