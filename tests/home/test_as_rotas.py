"""As rotas de música respondem, e nenhuma gasta cota sem autenticar.

A SUÍTE NOVA AFIRMA A ROTA E A FILA, NUNCA A FUNÇÃO INTERNA
===========================================================
Nenhum `inspect.getsource`, nenhuma asserção sobre ordem de chamada, nenhum
`ast_helpers` — é isso que faz estes testes sobreviverem a um refactoring. A
suíte anterior tinha 72 arquivos ancorados no TEXTO de `radio.py`, e eles ficavam
vermelhos com comportamento IDÊNTICO; era o atrito que travava a arquitetura.

⚠️ E O PRECEDENTE CONTRA A SUÍTE PEQUENA É REAL: 923 testes verdes com a home
vazia, 1.086 verdes com Brasil e Índia rejeitados, 3.149 verdes com a fila
servindo seis 'Confidências'. **Nos três casos a suíte era GRANDE e olhava para
o lugar errado** — 88 testes chamavam `build_radio_batch` e nenhum verificava a
fila resultante. Faltou ALTITUDE, não cobertura.

O registro das medições que justificavam os testes apagados está em
`docs/decisoes-medidas.md` (1.895 linhas, 92 arquivos citados).
"""

from __future__ import annotations

import pytest

#: As rotas que GASTAM — cota do YouTube, modelo, ou escrita no índice.
#: Uma delas sem autenticação é cota do produto inteiro exposta: `search.list`
#: são 100 CHAMADAS por dia para toda a base (`docs/decisoes-medidas.md` §3).
#:
#: ⚠️ VERIFICADAS CONTRA O ROUTER, não lembradas. Uma primeira versão deste
#: arquivo listava `POST /v1/home/search`, que **não existe** — devolve 404, e
#: a busca de música mora em `party/router.py`. Um teste que "prova" a
#: proteção de uma rota inexistente passa sem medir nada.
ROTAS_QUE_GASTAM = [
    ("POST", "/v1/home/radio"),
    ("POST", "/v1/home/play"),
    ("POST", "/v1/home/foryou"),
    ("GET", "/v1/home/cold-rail"),
]


class TestNenhumaRotaQueGastaEAberta:
    """⚠️ ESTA CLASSE DESLIGA O `signed_in_user`, e sem isso ela não mede nada.

    `tests/home/conftest.py` sobrepõe `get_user_sub` em **autouse** — todo teste
    deste diretório roda como uma conta logada. Uma primeira versão desta classe
    afirmava "sem token a rota recusa" COM a sobreposição ativa: a requisição ia
    autenticada, e o que o teste observava não era a proteção da rota.
    """

    @pytest.fixture(autouse=True)
    def _sem_sessao(self):
        from hearqa_ai.chats.router import get_user_email_optional, get_user_sub
        from hearqa_ai.main import app

        guardados = {
            k: app.dependency_overrides.pop(k, None)
            for k in (get_user_sub, get_user_email_optional)
        }
        try:
            yield
        finally:
            for k, v in guardados.items():
                if v is not None:
                    app.dependency_overrides[k] = v

    @pytest.mark.parametrize("metodo,rota", ROTAS_QUE_GASTAM)
    def test_sem_token_nao_gasta(self, client, metodo: str, rota: str) -> None:
        """401 — nunca 200, e nunca um 500 que já gastou a cota antes de
        descobrir que o chamador não tinha direito."""
        r = client.request(metodo, rota, json={"seed": "samba", "limit": 20})
        assert r.status_code == 401, (
            f"{metodo} {rota} respondeu {r.status_code} sem autenticação"
        )


class TestSemAPermissaoDeMusicaTambemNaoGasta:
    """⚠️ SÃO DOIS PORTÕES, E UM TESTE SÓ NÃO PRENDE OS DOIS.

    Uma primeira versão deste arquivo tinha apenas a classe acima, que desliga
    a sessão — então a requisição é recusada em `get_user_sub` (401) e
    `_require_music_soft` NUNCA RODA. Provado por mutação: anular aquela função
    inteira deixava todos os testes verdes.

    O risco que ficava solto é o que o próprio docstring dela descreve: uma
    conta LOGADA sem a permissão passaria a gastar `search.list` — 100 chamadas
    por dia para o produto inteiro, que não se compra a preço nenhum.

        sem sessão      -> 401, em `get_user_sub`
        sem permissão   -> 403, em `_require_music_soft`
    """

    def test_conta_logada_sem_permissao_recebe_403(
        self, client, monkeypatch
    ) -> None:
        # A sessão FICA (o `signed_in_user` autouse continua valendo); o que
        # falta é a permissão.
        monkeypatch.setattr(
            "hearqa_ai.home.router.has_permission", lambda *_a, **_k: False
        )

        r = client.post("/v1/home/radio", json={"seed": "samba", "limit": 20})

        assert r.status_code == 403, (
            f"conta sem a permissão MUSIC recebeu {r.status_code} — se for 200, "
            "ela está gastando a cota do produto inteiro"
        )


class TestARotaDaEstacaoDevolveUmaFila:
    async def test_a_fila_vem_completa_e_com_o_aviso(
        self, client, monkeypatch
    ) -> None:
        """A rota entrega o que `build_radio_batch` montou, incluindo
        `similar_to` quando a cena vizinha completou.

        ⚠️ O AVISO É PARTE DA RESPOSTA, não enfeite: trocar ou completar em
        silêncio é o que faz o ouvinte concluir que o app errou.
        """
        from hearqa_ai.home import radio
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        def _env(i: int) -> MediaEnvelope:
            return MediaEnvelope(
                id=f"yt-{i}", src=f"yt-{i}", title=f"Música {i}",
                durationSeconds=200, adapter="youtube", kind="music",
                provider=ProviderRef(id="youtube", label="YouTube"),
            )

        async def _fake_batch(*_a, aviso=None, **_k):
            if aviso is not None:
                aviso["similar_to"] = "italian folk"
            return [_env(i) for i in range(20)]

        monkeypatch.setattr(radio, "build_radio_batch", _fake_batch)
        # ⚠️ O 403 NÃO VINHA DA AUTENTICAÇÃO. `signed_in_user` sobrepõe
        # `get_user_sub`, mas o handler chama `_require_music_soft`, que
        # consulta `has_permission(email, MUSIC)` — uma conta de teste não tem
        # a permissão. Uma primeira versão deste teste culpou o fixture.
        monkeypatch.setattr(
            "hearqa_ai.home.router.has_permission", lambda *_a, **_k: True
        )

        r = client.post("/v1/home/radio", json={"seed": "canzone napoletana"})

        assert r.status_code == 200, r.text
        corpo = r.json()
        # ⚠️ A MENSAGEM DIZIA "a regra é sempre 20", e a regra mudou em
        # 2026-11-22: o comprimento cede, a qualidade não. O que a rota tem de
        # provar aqui é que ela ENTREGA a cena vizinha, não um número.
        assert corpo["items"], (
            "a rota não devolveu faixa nenhuma com a cena vizinha disponível"
        )
        assert len(corpo["items"]) <= 20, (
            f"a rota devolveu {len(corpo['items'])} faixas — passou do limite"
        )
        assert corpo.get("similar_to") == "italian folk", (
            "a rota não repassou ao cliente que a cena foi trocada"
        )
