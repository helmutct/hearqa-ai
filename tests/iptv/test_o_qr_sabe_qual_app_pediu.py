"""Dois apps, um QR, um destino — e o destino era do outro app.

RELATO: *"escaneei o qrcode do app de iptv no celular, loguei, e me levou pra
tela inicial do app de karaoke. são apps diferentes."*

O app de TV (IPTV) e o de karaoke chamam o MESMO `POST /v1/tv/pair/start`, que
devolvia sempre `verification_uri = {WEB_BASE}/{lang}/portal/link-tv/`. E essa
página — escrita em 2026-08-05 para consertar exatamente este fluxo NO KARAOKE —
redireciona para `/portal/karaoke/` ao aprovar. O raciocínio dela está escrito
lá e é correto *para o karaoke*: "eles escanearam um código numa TV de karaoke,
então o próximo passo é controlá-la".

⚠️ O PAREAMENTO NUNCA ESTEVE QUEBRADO. O endpoint é legitimamente comum aos
dois apps, e aprovar funcionava. O que estava errado era só o destino depois —
e nada no fluxo carregava a informação de quem havia pedido.
"""

from __future__ import annotations

import pytest

from hearqa_ai.tv import router as tv_router


async def _noop(**_kwargs) -> None:
    return None


@pytest.fixture(autouse=True)
def _sem_io(monkeypatch):
    monkeypatch.setattr(tv_router.store, "create_pairing", _noop)
    monkeypatch.setattr(
        tv_router, "get_settings", lambda: type("S", (), {"tv_signing_key": "k"})(),
    )


def test_a_lista_de_apps_e_fechada() -> None:
    """⚠️ Validado contra uma lista pelo mesmo motivo que `locale`: o valor vira
    parte de um redirecionamento no navegador do usuário. Um valor inesperado
    tem de virar o padrão, não chegar ao browser."""
    assert tv_router._PAIR_APPS == frozenset({"tv", "karaoke"})


@pytest.mark.asyncio
async def test_o_qr_carrega_o_app(monkeypatch) -> None:
    """⚠️ NA URL, não só no registro. A página precisa da informação ANTES de
    aprovar — é ela que decide o destino, e o `approve` só responde depois que o
    usuário já confirmou."""
    gravado = {}

    async def _create(*, user_code, device_code, app="tv"):
        gravado["app"] = app

    monkeypatch.setattr(tv_router.store, "create_pairing", _create)
    r = await tv_router.pair_start(locale="pt", app="karaoke")
    assert "app=karaoke" in r.qr, f"o QR não diz quem pediu: {r.qr}"
    assert gravado["app"] == "karaoke", "o registro não guardou quem pediu"


@pytest.mark.asyncio
async def test_um_app_desconhecido_vira_tv() -> None:
    """Um valor inesperado não pode chegar ao redirecionamento. `tv` é o padrão
    porque é o comportamento que NÃO desvia — quem não é karaoke fica na página
    de confirmação."""
    for entrada in ("../evil", "KARAOKE'; DROP", "", None):
        r = await tv_router.pair_start(app=entrada)
        assert "app=tv" in r.qr, f"{entrada!r} não caiu no padrão: {r.qr}"


@pytest.mark.asyncio
async def test_sem_app_continua_pareando() -> None:
    """⚠️ A FRONTEIRA: um app antigo, ainda instalado numa TV, não manda o
    parâmetro. Ele tem de continuar pareando — só sem o desvio."""
    r = await tv_router.pair_start()
    assert r.user_code and r.qr, "um app sem o parâmetro deixou de parear"


@pytest.mark.asyncio
async def test_o_locale_continua_valendo() -> None:
    """O `app` não pode ter atropelado o `locale`, que conserta um bug anterior
    (uma TV em espanhol imprimia um link em inglês)."""
    r = await tv_router.pair_start(locale="pt", app="tv")
    assert "/pt/portal/link-tv/" in r.qr, f"o locale sumiu: {r.qr}"
