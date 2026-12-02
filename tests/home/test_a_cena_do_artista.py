"""O pool não guarda faixa de outra cena — e nunca apaga a cauda da própria.

O DEFEITO: `Xangai` é cantor de forró, a busca por ele devolveu **Shanghai**, e
Orange Caramel (k-pop), Lee Marrow (italo disco) e Nicki Minaj foram servidos
numa estação de forró.

⚠️ AS DUAS METADES SÃO NECESSÁRIAS, e cada uma foi medida sozinha primeiro:

    o modelo SOZINHO     recusa `Xangai` — *"é MPB e folk, não forró"*. Acerta
                         7 de 8 e o erro apaga o artista da cena dele.
    o catálogo SOZINHO   `lastfm.cenas_do_artista` avisa: *"JAMAIS COMO FILTRO
                         (…) em qawwali ela não confirma Sukhwinder Singh nem
                         Saeen Zahoor, que são legítimos"*.
    JUNTOS               etiquetas como evidência, modelo como juiz: 34 de 34
                         em 9 cenas e 6 línguas.

⚠️ E NÃO É RÉGUA: nenhuma contagem de ouvintes, nenhum piso, nenhuma lista de
artistas ou cenas. A guarda de tamanho (`_METADE`) é RELATIVA, como a de
variedade que este arquivo já tem — ela descarta a RESPOSTA do juiz, nunca o
pool.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery import station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=f"{artista} - Musica {vid}",
        subtitle=artista, durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


def _pool(*artistas: str) -> list[MediaEnvelope]:
    return [_env(f"v{i}", a) for i, a in enumerate(artistas)]


_DA_CENA = (
    "Luiz Gonzaga", "Falamansa", "Dominguinhos", "Alceu Valenca",
    "Trio Nordestino", "Xangai", "Zabe da Loca", "Elba Ramalho",
    "Jackson do Pandeiro", "Marines",
)


@pytest.fixture
def juiz(monkeypatch: pytest.MonkeyPatch):
    """Substitui o juiz por uma resposta declarada, sem rede."""
    def _com(de_fora: set[str]):
        async def _fake(cena: str, artistas: list[str]) -> set[str]:
            return {a for a in artistas if a in de_fora}

        import hearqa_ai.shared.cena_do_artista as mod

        monkeypatch.setattr(mod, "de_outra_cena", _fake)
        return _fake
    return _com


class TestAFaixaDeOutraCenaSai:
    @pytest.mark.asyncio
    async def test_o_impostor_de_nome_parecido_sai(self, juiz):
        """O caso do fundador: Shanghai numa estação de Xangai."""
        juiz({"Orange Caramel", "Lee Marrow", "Nicki Minaj"})
        pool = _pool(*_DA_CENA, "Orange Caramel", "Lee Marrow", "Nicki Minaj")

        fica = await station_pool._sem_as_de_outra_cena(pool, "forró")

        nomes = {e.subtitle for e in fica}
        assert "Orange Caramel" not in nomes
        assert "Lee Marrow" not in nomes
        assert "Nicki Minaj" not in nomes
        assert "Xangai" in nomes, (
            "o artista de forró cujo nome causou a confusão tem de FICAR — "
            "apagá-lo é o erro que o modelo sozinho comete"
        )

    @pytest.mark.asyncio
    async def test_quem_e_da_cena_fica_inteiro(self, juiz):
        juiz({"Orange Caramel"})
        pool = _pool(*_DA_CENA, "Orange Caramel")

        fica = await station_pool._sem_as_de_outra_cena(pool, "forró")

        assert len(fica) == len(_DA_CENA)


class TestNuncaApagaACena:
    """⚠️ A guarda que impede o conserto de virar um filtro de cauda."""

    @pytest.mark.asyncio
    async def test_um_juiz_que_marca_a_cena_inteira_e_ignorado(self, juiz):
        """Se sobraria menos da metade, a resposta do juiz é que está errada."""
        juiz(set(_DA_CENA))
        pool = _pool(*_DA_CENA)

        fica = await station_pool._sem_as_de_outra_cena(pool, "forró")

        assert fica == pool, (
            "o juiz marcou a cena inteira e o pool foi apagado — a guarda "
            "relativa tem de descartar a RESPOSTA, não as faixas"
        )

    @pytest.mark.asyncio
    async def test_sem_veredicto_ninguem_sai(self, juiz):
        """Falha ABERTA: um juiz que não respondeu lê como 'aprovou tudo'."""
        juiz(set())
        pool = _pool(*_DA_CENA, "Orange Caramel")

        fica = await station_pool._sem_as_de_outra_cena(pool, "forró")

        assert fica == pool

    @pytest.mark.asyncio
    async def test_o_juiz_que_levanta_nao_derruba_a_escrita(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        async def _explode(cena: str, artistas: list[str]) -> set[str]:
            raise RuntimeError("provedor fora do ar")

        import hearqa_ai.shared.cena_do_artista as mod

        monkeypatch.setattr(mod, "de_outra_cena", _explode)
        pool = _pool(*_DA_CENA)

        fica = await station_pool._sem_as_de_outra_cena(pool, "forró")

        assert fica == pool, (
            "um provedor fora do ar não pode esvaziar o pool de ninguém"
        )

    @pytest.mark.asyncio
    async def test_sem_cena_nao_pergunta(self, juiz):
        """Uma estação DE ARTISTA não tem cena para comparar."""
        juiz({"Orange Caramel"})
        pool = _pool(*_DA_CENA, "Orange Caramel")

        fica = await station_pool._sem_as_de_outra_cena(pool, "")

        assert fica == pool

    @pytest.mark.asyncio
    async def test_pool_vazio_nao_quebra(self, juiz):
        juiz({"Orange Caramel"})
        assert await station_pool._sem_as_de_outra_cena([], "forró") == []


class TestOJuizRecebeEvidencia:
    """O que separa este conserto de uma opinião do modelo."""

    def test_o_prompt_manda_usar_a_etiqueta_como_evidencia(self):
        from hearqa_ai.shared import cena_do_artista as mod

        assert "EVIDÊNCIA" in mod._PROMPT, (
            "o juiz decide sem as etiquetas do catálogo — foi assim que ele "
            "recusou `Xangai`, chamando um artista de forró de MPB"
        )

    def test_o_prompt_proibe_marcar_por_ausencia_de_etiqueta(self):
        """Sem esta linha o lote marcou `Zabé da Loca`, forró de pífano real
        com etiquetas só de região. É a cauda de toda cena pouco catalogada."""
        from hearqa_ai.shared import cena_do_artista as mod

        assert "NÃO É PROVA CONTRA" in mod._PROMPT

    def test_o_prompt_nao_nomeia_artista_nem_cena(self):
        """⚠️ A catraca do overfit: um nome no prompt é uma lista disfarçada."""
        from hearqa_ai.shared import cena_do_artista as mod

        proibidos = (
            "xangai", "shanghai", "orange caramel", "lee marrow",
            "nicki minaj", "forró", "forro", "fado", "classic rock",
            "luiz gonzaga", "falamansa", "enka", "qawwali",
        )
        achados = [p for p in proibidos if p in mod._PROMPT.casefold()]
        assert not achados, (
            f"o prompt nomeia {achados} — vira régua para essas cenas e não "
            "serve para as outras"
        )

    def test_a_escrita_do_pool_chama_o_juiz(self):
        """A catraca: se a chamada sair, o k-pop volta ao pool de forró."""
        import sys

        sys.path.insert(0, "tests")
        from ast_helpers import chama

        assert chama(station_pool.save, "_sem_as_de_outra_cena"), (
            "a escrita do pool não pergunta mais 'é desta cena?'"
        )
