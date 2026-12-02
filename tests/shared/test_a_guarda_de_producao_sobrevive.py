"""A guarda contra escrita em produção continua de pé, mesmo com o banco local.

⚠️ ESTE ARQUIVO EXISTE PORQUE EU AFROUXEI UMA GUARDA DE SEGURANÇA.

`conftest._no_production_writes` embrulha `_table()` para que nenhum teste
escreva na tabela REAL — ela existe por causa de um incidente: uma faixa falsa
(`yt-99 / Real Artist - Real Song`) foi servida na estação de jazz VIVA, para
ouvintes reais, reenvenenada a cada execução da suíte.

Para testar o banco local eu precisei abrir uma exceção nessa guarda. Uma
exceção numa guarda de segurança é dívida, e o jeito de não ser negligência é
PROVAR que ela abre exatamente onde deve e em nenhum outro lugar:

    com `HEARQA_LOCAL_STORE`  -> escreve (é um arquivo SQLite, não a nuvem)
    sem a variável           -> BLOQUEIA, como sempre

⚠️ E A SEGUNDA METADE É A QUE IMPORTA. Testar só o caminho que eu queria que
funcionasse é o erro clássico: a guarda pareceria viva e estaria morta. Se um
dia alguém inverter a condição, o teste abaixo fica vermelho — e não um ouvinte
real recebendo uma faixa inventada.
"""

from __future__ import annotations

from typing import Any

import pytest

from hearqa_ai.shared import dynamodb as d


@pytest.fixture
def tabela_de_mentira(monkeypatch):
    """Uma tabela falsa no lugar da real, para medir SÓ a guarda.

    ⚠️ POR QUE ISTO É NECESSÁRIO, e a primeira versão deste arquivo errou:
    a guarda EMBRULHA o resultado de `_table()`, então alcançá-la exige
    construir a tabela real — e construí-la resolve credenciais na AWS, que
    não existe mais. Os seis testes falharam com `ProfileNotFound`, e isso não
    dizia nada sobre a guarda.

    Trocando a tabela real por esta, o que resta sob medição é exatamente o
    embrulho: quais verbos passam e quais levantam.
    """

    class _Falsa:
        def __init__(self) -> None:
            self.escritas: list[str] = []

        def put_item(self, **_kw: Any) -> str:
            self.escritas.append("put_item")
            return "escreveu"

        def update_item(self, **_kw: Any) -> str:
            self.escritas.append("update_item")
            return "escreveu"

        def delete_item(self, **_kw: Any) -> str:
            self.escritas.append("delete_item")
            return "escreveu"

        def batch_writer(self) -> str:
            self.escritas.append("batch_writer")
            return "escreveu"

        def get_item(self, **_kw: Any) -> dict[str, Any]:
            return {"Item": {"PK": "p", "SK": "s"}}

        def query(self, **_kw: Any) -> dict[str, Any]:
            return {"Items": []}

    falsa = _Falsa()

    # ⚠️ REMENDA `_resource`, NÃO `_table`: `_table` é o que a guarda do
    # `conftest` já substituiu, e sobrescrevê-lo apagaria justamente a coisa
    # sob teste. A guarda chama o `_table` ORIGINAL, que chama `_resource`.
    class _Recurso:
        async def Table(self, _n: str) -> Any:
            return falsa

    async def _recurso() -> Any:
        return _Recurso()

    monkeypatch.setattr(d, "_resource", _recurso)
    monkeypatch.setattr(d, "_ddb_table", None, raising=False)
    return falsa


class TestSemBancoLocalAGuardaBLOQUEIA:
    async def test_a_escrita_na_tabela_real_continua_proibida(
        self, monkeypatch, tabela_de_mentira
    ) -> None:
        """⚠️ A METADE QUE PROTEGE PRODUÇÃO.

        Com a nuvem pedida explicitamente (`HEARQA_STORE_BACKEND=aws`), a
        escrita tem de levantar `AssertionError` com a mensagem do incidente —
        e NÃO alcançar a tabela.

        ⚠️ O SINAL MUDOU EM 2026-12, A GUARDA NÃO. Antes "sem
        `HEARQA_LOCAL_STORE`" era o jeito de dizer "este teste fala com a
        AWS", porque a ausência da variável significava nuvem. Agora o padrão
        é o banco local e a nuvem é um pedido escrito — então é o pedido que
        liga a guarda. A proteção é a mesma, e o caminho para alcançá-la por
        acidente é mais estreito.
        """
        monkeypatch.setenv("HEARQA_STORE_BACKEND", "aws")

        with pytest.raises(AssertionError, match="REAL DynamoDB table"):
            await d.put_item("HOME#STATION", "s1|jazz||", {"candidates": ["yt-99"]})

        assert tabela_de_mentira.escritas == [], (
            "a guarda levantou MAS a escrita passou — era o incidente de novo"
        )

    @pytest.mark.parametrize(
        "verbo",
        ["put_item", "update_item", "delete_item", "batch_writer"],
    )
    async def test_os_quatro_verbos_mutantes_seguem_barrados(
        self, monkeypatch, tabela_de_mentira, verbo: str
    ) -> None:
        """Os quatro, nomeadamente. Um que escapasse seria o buraco inteiro —
        e `batch_writer` é justamente o que `put_items` usa."""
        monkeypatch.setenv("HEARQA_STORE_BACKEND", "aws")

        tabela = await d._table()
        with pytest.raises(AssertionError, match="REAL DynamoDB table"):
            getattr(tabela, verbo)()
        assert tabela_de_mentira.escritas == []

    async def test_a_leitura_continua_permitida(
        self, monkeypatch, tabela_de_mentira
    ) -> None:
        """⚠️ DELIBERADO, e o `conftest` explica: leitura não corrompe nada, e
        um teste depende de um cache `HOME#LASTFM` real. Falhar leitura
        transformaria uma pergunta de cobertura em ruído."""
        monkeypatch.setenv("HEARQA_STORE_BACKEND", "aws")

        tabela = await d._table()
        assert tabela.get_item()["Item"]["PK"] == "p"
        assert tabela.query()["Items"] == []


class TestComBancoLocalAEscritaPASSA:
    async def test_escreve_no_arquivo_e_nao_na_nuvem(
        self, tmp_path, monkeypatch
    ) -> None:
        """A exceção, e o seu limite: a escrita vai para o arquivo apontado.

        ⚠️ A PROVA É O ARQUIVO EXISTIR E CONTER A LINHA, não a ausência de
        erro. "Não levantou" seria compatível com a escrita ter sumido — que é
        o defeito que o `LocalStoreUnsupported` existe para impedir.
        """
        banco = tmp_path / "prova.db"
        monkeypatch.setenv("HEARQA_LOCAL_STORE", str(banco))
        d._recurso_local.cache_clear()

        await d.put_item("HOME#STATION", "s1|jazz||", {"candidates": ["yt-1"]})

        assert banco.is_file(), "o banco local não foi criado"
        linha = await d.get_item("HOME#STATION", "s1|jazz||")
        assert linha is not None and linha["candidates"] == ["yt-1"]

        d._recurso_local.cache_clear()
