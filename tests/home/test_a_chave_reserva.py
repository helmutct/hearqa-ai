"""A segunda chave do YouTube é uma RESERVA, não uma cota maior.

O PEDIDO, do fundador: *"coloque a de prod como fallback pra nao acabar"*.

O CONTEXTO. A cota do YouTube é por PROJETO do Google — 100 buscas/dia cada.
`YOUTUBE_API_KEY_PROD` estava no `.env` com **100 de 100 intactas** e nenhuma
linha de código a lia, enquanto a principal esgotava e o app dizia que não
achava música. Duas chaves de projetos diferentes são **dois baldes
independentes**, não uma cota de 200: por isso se gasta a primeira inteira
antes de tocar na segunda.

⚠️ E O PERIGO AQUI NÃO É A ESCOLHA, É A CONTABILIDADE. `youtube._api_key()`
decide com que chave BUSCAR; `youtube_budget._grant_id()` decide em que linha
CONTAR. Se as duas discordarem, o contador regista gastos num balde enquanto a
busca consome outro — e nenhum dos dois números é verdadeiro. O módulo já
regista o incidente de 2026-08-07, em que isso custou uma noite inteira de cota
e o relatório disse que tinha funcionado.
"""

from __future__ import annotations

import hashlib

import pytest

from hearqa_ai.home.providers import youtube, youtube_budget


@pytest.fixture(autouse=True)
def _chaves(monkeypatch: pytest.MonkeyPatch):
    """Duas chaves distintas, e a reserva desligada no início de cada teste."""
    monkeypatch.setenv("YOUTUBE_API_KEY", "chave-principal")
    monkeypatch.setenv("YOUTUBE_API_KEY_PROD", "chave-reserva")
    youtube.usar_reserva(False)
    yield
    youtube.usar_reserva(False)


def _fp(k: str) -> str:
    return hashlib.sha256(k.encode()).hexdigest()[:8]


class TestAEscolha:
    def test_gasta_a_principal_primeiro(self) -> None:
        """Uma reserva que se usa desde o início não é reserva — é a metade do
        dia jogada fora, porque os dois baldes acabam juntos."""
        assert youtube._api_key() == "chave-principal"

    def test_so_depois_de_esgotar_e_que_vai_para_a_reserva(self) -> None:
        youtube.usar_reserva(True)
        assert youtube._api_key() == "chave-reserva"

    def test_sem_reserva_configurada_continua_na_principal(self, monkeypatch) -> None:
        """Ligar a reserva sem ter uma não pode apagar a chave que existe."""
        monkeypatch.delenv("YOUTUBE_API_KEY_PROD", raising=False)
        monkeypatch.setattr(youtube, "_chave_reserva", lambda: None)
        youtube.usar_reserva(True)
        assert youtube._api_key() == "chave-principal"


class TestAContabilidade:
    def test_QUEM_CONTA_SEGUE_QUEM_BUSCA(self) -> None:
        """⚠️ A IRMÃ. Esta é a asserção que o incidente de 2026-08-07 pede.

        `_grant_id` lia `get_settings().youtube_api_key` enquanto `_api_key()`
        preferia `os.environ` — duas respostas para "qual chave?". Coincidiam
        por acaso, e divergiriam no instante em que a reserva entrasse.
        """
        for reserva in (False, True):
            youtube.usar_reserva(reserva)
            assert youtube_budget._grant_id() == _fp(youtube._api_key() or ""), (
                f"com reserva={reserva} o contador aponta para um balde e a "
                "busca consome outro — nenhum dos números é verdadeiro"
            )

    def test_cada_chave_tem_a_SUA_linha(self) -> None:
        """Dois baldes, duas linhas. Uma linha só descreveria dois grants
        independentes como se fossem um."""
        youtube.usar_reserva(False)
        principal = youtube_budget._grant_id()
        youtube.usar_reserva(True)
        assert youtube_budget._grant_id() != principal


class TestAVirada:
    def test_A_RESERVA_EXPIRA_COM_O_DIA(self, monkeypatch) -> None:
        """⚠️ UM BOOLEANO FICARIA LIGADO PARA SEMPRE.

        A cota renova à meia-noite do Pacífico e este processo roda por dias.
        Um `True` cravado mandaria todo o tráfego de amanhã para a reserva com
        o balde da principal cheio e intocado — o mesmo desperdício que isto
        existe para evitar, com o sinal invertido.
        """
        youtube.usar_reserva(True)
        assert youtube.reserva_ativa() is True
        # O dia virou.
        monkeypatch.setattr(youtube, "_dia_do_pacifico", lambda: "2099-01-01")
        assert youtube.reserva_ativa() is False, (
            "a reserva sobreviveu à virada do dia — amanhã gasta o balde "
            "errado com o da principal cheio"
        )
        assert youtube._api_key() == "chave-principal"
