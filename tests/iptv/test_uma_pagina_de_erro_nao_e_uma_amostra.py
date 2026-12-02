"""Uma página HTML de erro com HTTP 200 virava evidência de reprodução.

O DEFEITO
=========
`_probe_one` barra a amostra pelo STATUS e só por ele::

    if resp.status_code >= 400:
        return out              # ok fica False
    body = await _read_capped(...)
    container = _sniff_container(body, ctype, final)
    out["container"] = container
    out["ok"] = True           # ← incondicional, sem olhar o que foi farejado

`_sniff_container` não tem ramo para HTML: cai no `return "unknown"` final. Então
643 bytes de `<!DOCTYPE html><title>Acceso bloqueado</title>` entram no perfil
como uma amostra BOA, com `container: "unknown"`.

⚠️ E `unknown` não é neutro — `_derive_profile` o encaminha para o `else` final::

    else:
        preferred = "direct"       # e needs_proxy = False

MEDIDO contra as funções reais: **6 páginas de bloqueio produzem
`confidence: high`, `preferredFeed: "direct"`, `needsProxy: False`** — e `high`
é justamente o nível em que o serializer roteia a FONTE INTEIRA. Uma fonte que
precisa do proxy seria mandada para direto, e todo canal falharia até a escada
de heal socorrer um a um.

⚠️ ISTO NÃO É SOBRE UMA FONTE. Devolver HTML com 200 é o comportamento NORMAL de
painel IPTV para assinatura vencida, limite de conexões simultâneas atingido, IP
não autorizado e captive portal de hotel/ISP. Nenhum desses é `>= 400`. O caso
das conexões simultâneas é o mais perigoso: bloqueia SÓ PARTE dos canais, então
a fonte continua com amostras boas suficientes para alcançar `high` com um
perfil metade inventado.

⚠️ POR QUE O SINTOMA ESCAPOU EM PRODUÇÃO: a fonte observada dá `okCount: 0`
porque do IP do datacenter ela não responde — a requisição levanta e morre no
`except`. O caminho HTML precisa de uma origem que RESPONDA, e por isso não
aparecia nos dados. Sete User-Agents diferentes (VLC, TiviMate, ExoPlayer,
Tizen, Lavf, navegador, nenhum) receberam a MESMA página de bloqueio, o que
descarta User-Agent como causa e confirma que é filtro por IP.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import source_probe
from hearqa_ai.iptv.source_probe import _derive_profile, _sniff_container

# Uma página de bloqueio real, encurtada. O `<!DOCTYPE` e o `<html` são o que
# qualquer painel devolve; o idioma varia e não é usado por nada aqui.
HTML_BLOQUEIO = (
    b'<!DOCTYPE html>\n<html lang="es">\n<head>\n<meta charset="UTF-8">\n'
    b"<title>Acceso bloqueado</title>\n</head>\n<body>Acceso bloqueado</body>\n</html>"
)


class TestOQueNaoEMidiaNaoEAmostra:
    """⚠️ A REGRA É POSITIVA, E ISSO É DELIBERADO.

    A tentação era acrescentar um ramo `html` ao farejador. MEDI os 13 casos
    antes de escrever e o farejador JÁ separa tudo corretamente::

        HTML (es/en/pt/tr), captive portal, JSON de erro Xtream,
        XML de erro, corpo vazio               -> unknown
        HLS/TS/MP4, inclusive com content-type ERRADO -> reconhecidos pelo corpo

    Então o farejador nunca foi o defeito — falta alguém USAR o que ele já diz.
    Um ramo `html` seria overfit por vocabulário: amanhã um painel devolve YAML,
    `text/plain` com uma frase, ou um JSON que ninguém previu, e a lista fica
    para trás de novo.

    A regra que vale para QUALQUER fonte, presente ou futura, sem enumerar nada:
    **uma amostra é boa quando foi reconhecida como container de MÍDIA.**
    `unknown` significa "não sei o que é isto" — e isso nunca é evidência de
    como a fonte entrega vídeo.
    """

    @pytest.mark.parametrize(
        "rotulo,body,ctype",
        [
            ("html-es", HTML_BLOQUEIO, "text/html"),
            ("html-en", b"<html><body>Your subscription has expired</body></html>", "text/html"),
            ("html-pt", b"<!doctype html><h1>Limite de conexoes atingido</h1>", "text/html"),
            ("html-tr-sem-doctype", b'<html lang="tr"><body>Hesap bulunamadi</body></html>', "text/html"),
            ("captive-portal", b"<HTML><HEAD><TITLE>Login</TITLE></HEAD></HTML>", "text/html"),
            ("json-xtream", b'{"user_info":{"auth":0,"status":"Expired"}}', "application/json"),
            ("xml-erro", b'<?xml version="1.0"?><error>denied</error>', "application/xml"),
            ("corpo-vazio", b"", "text/html"),
        ],
    )
    def test_nenhuma_resposta_sem_midia_conta_como_amostra(
        self, rotulo: str, body: bytes, ctype: str
    ) -> None:
        """⚠️ OITO FORMAS DE UM PAINEL DIZER "NÃO" COM HTTP 200, em quatro
        idiomas e três formatos. Nenhuma vem da fonte do fundador — são os
        modos de falha do ecossistema: assinatura vencida, limite de conexões
        simultâneas, IP não autorizado, captive portal de hotel/ISP.

        A asserção é sobre `okCount`, não sobre o rótulo farejado: o que
        importa é que a resposta não entre no perfil."""
        container = _sniff_container(body, ctype, "http://p.com/live/u/p/43")
        prof = _derive_profile(
            [{"ok": True, "status": 200, "container": container, "redirected": False}]
        )
        assert int(prof["okCount"]) == 0, (
            f"{rotulo}: farejado como {container!r} e contado como amostra boa — "
            "uma resposta sem mídia nenhuma vira evidência de como a fonte entrega"
        )

    def test_uma_amostra_html_NAO_conta_como_ok(self) -> None:
        """⚠️ O DEFEITO EXATO, no lugar onde ele decide. `_derive_profile` filtra
        por `ok`, então é `ok` que tem de ser falso — corrigir só o farejador
        deixaria a amostra contando, apenas com outro rótulo."""
        amostras = [
            {"ok": True, "status": 200, "container": "unknown", "redirected": False}
            for _ in range(6)
        ]
        prof = _derive_profile(amostras)
        assert int(prof["okCount"]) == 0, (
            f"okCount={prof['okCount']} — páginas de erro contadas como amostras boas"
        )

    def test_seis_paginas_de_bloqueio_nao_produzem_confianca_alta(self) -> None:
        """⚠️ O IMPACTO MEDIDO, e a razão de o bug ser sério e não cosmético.
        `high` é o nível em que o serializer roteia a fonte INTEIRA; chegar lá a
        partir de HTML de erro manda para 'direct' uma fonte que talvez precise
        do proxy."""
        amostras = [
            {"ok": True, "status": 200, "container": "unknown", "redirected": False}
            for _ in range(6)
        ]
        prof = _derive_profile(amostras)
        assert prof.get("confidence") == "low", (
            f"confidence={prof.get('confidence')!r} a partir de 6 páginas de "
            "bloqueio — o serializer passaria a rotear a fonte inteira com base "
            "em HTML de erro"
        )

    def test_o_caso_PARCIAL_e_o_perigoso(self) -> None:
        """⚠️ O CASO REAL MAIS COMUM: limite de conexões simultâneas bloqueia só
        PARTE dos canais. A fonte é HLS-com-redirect (precisa de proxy), mas
        metade das amostras é HTML. Se o HTML contar, ele dilui os fatos
        verdadeiros e pode virar a decisão."""
        reais = [
            {
                "ok": True, "status": 200, "container": "hls", "vcodec": "h264",
                "redirected": True, "segmentAddressing": "relative",
                "segHost": "cdn.p.com", "segHttps": True,
            }
            for _ in range(3)
        ]
        bloqueadas = [
            {"ok": True, "status": 200, "container": "unknown", "redirected": False}
            for _ in range(3)
        ]
        prof = _derive_profile(reais + bloqueadas)

        assert prof.get("container") == "hls", (
            f"container={prof.get('container')!r} — as páginas de erro diluíram "
            "os fatos reais na contagem"
        )
        assert prof.get("needsProxy") is True, (
            "a fonte é HLS-com-redirect e PRECISA do proxy; as páginas de bloqueio "
            "empurraram o veredito para direto, e todo canal falharia até a escada "
            "de heal socorrer um a um"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.parametrize(
        "body,ctype,url,esperado",
        [
            (b"#EXTM3U\n#EXT-X-VERSION:3\n", "application/vnd.apple.mpegurl", "http://p/x.m3u8", "hls"),
            (b"#EXTM3U\n", "text/html", "http://p/x", "hls"),
            (b"\x00\x00\x00\x18ftypisom", "video/mp4", "http://p/x.mp4", "mp4"),
            (b"<MPD xmlns=", "application/dash+xml", "http://p/x.mpd", "dash"),
        ],
        ids=["hls-normal", "hls-com-ctype-html", "mp4", "dash"],
    )
    def test_os_containers_reais_continuam_reconhecidos(
        self, body: bytes, ctype: str, url: str, esperado: str
    ) -> None:
        """⚠️ A FRONTEIRA MAIS IMPORTANTE: `hls-com-ctype-html`.

        Muitos painéis servem uma playlist M3U8 legítima com `content-type:
        text/html` — configuração errada de servidor, extremamente comum. Barrar
        por content-type SOZINHO tornaria essas fontes inteiras insondáveis, o
        que é um estrago maior que o bug original. O corpo manda: começa com
        `#EXTM3U`, é HLS, venha o cabeçalho que vier."""
        assert _sniff_container(body, ctype, url) == esperado

    def test_um_TS_cru_continua_valido(self) -> None:
        """MPEG-TS cru não tem assinatura textual — é detectado pelo byte 0x47 no
        passo de 188. Uma checagem de HTML mal escrita (ex.: procurar '<' no
        começo) poderia atrapalhar binários."""
        ts = bytearray(400)
        ts[0] = 0x47
        ts[188] = 0x47
        assert _sniff_container(bytes(ts), "video/mp2t", "http://p/live/u/p/43") == "ts"

    def test_amostras_boas_continuam_produzindo_perfil(self) -> None:
        """A correção não pode ter deixado o filtro estrito demais a ponto de
        rejeitar as amostras verdadeiras — isso zeraria a sondagem de todas as
        fontes do mundo, silenciosamente."""
        amostras = [
            {
                "ok": True, "status": 200, "container": "hls", "vcodec": "h264",
                "acodec": "aac", "redirected": True, "segmentAddressing": "relative",
                "segHost": "cdn.p.com", "segHttps": True,
            }
            for _ in range(5)
        ]
        prof = _derive_profile(amostras)
        assert int(prof["okCount"]) == 5
        assert prof.get("confidence") == "high"
        assert prof.get("needsProxy") is True

    @pytest.mark.asyncio
    async def test_o_probe_marca_ok_FALSE_para_html(self, monkeypatch) -> None:
        """⚠️ TESTA A FUNÇÃO REAL, NÃO SÓ AS PEÇAS. Os testes acima montam o
        dicionário da amostra à mão — se `_probe_one` gravasse `ok` por outro
        caminho, todos passariam e o bug continuaria vivo. Este exercita
        `_probe_one` de ponta a ponta contra uma resposta de bloqueio."""

        class _Resp:
            status_code = 200
            headers = {"content-type": "text/html"}
            url = "http://p.com/live/u/p/43"

            async def aclose(self):
                pass

        class _Cli:
            async def aclose(self):
                pass

        async def _abre(url, **_k):
            return _Resp(), _Cli()

        async def _le(_resp, _cap):
            return HTML_BLOQUEIO

        monkeypatch.setattr(source_probe, "open_stream", _abre)
        monkeypatch.setattr(source_probe, "_read_capped", _le)

        out = await source_probe._probe_one("http://p.com/live/u/p/43", country=None)
        assert out.get("ok") is not True, (
            "`_probe_one` marcou uma página de bloqueio como amostra boa — é "
            "exatamente o defeito, e testar só as peças não o pegaria"
        )
