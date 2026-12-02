"""O refresh apagava o `playbackProfile`, e o canal parava de tocar sozinho.

O DEFEITO, relatado pelo fundador e reproduzido no log de produção
==================================================================
"a fonte que antes funcionava parou" — e um amigo dele, usando a MESMA fonte
em OUTRO app, viu o mesmo. Isso descartava culpa do nosso app… até o log do
cron mostrar o ciclo:

    08-29 07:51   due=1  refreshed=1  probed=1    <- a sonda GRAVOU o perfil
    08-29 16:51   due=1  refreshed=1  probed=0
    (horas depois, `playbackProfile` AUSENTE na META da fonte)

`_refresh_one_meta` e a sonda rodam na MESMA varredura, nesta ordem. O refresh
chama `upsert_source_meta`, que é um **`put_item`** — substitui a linha inteira.
O código preserva SETE campos da versão anterior copiando um a um (`country`,
`lastSeenAt`, `maxConnections`, `importPhase`, `xmltvHash`, `subStatus`,
`health`…) e `playbackProfile` ficou de fora dessa lista.

O ciclo resultante:

    sonda grava o perfil  ->  refresh (3h) apaga  ->  app serve a URL SEM proxy
    ->  os segmentos HLS dão 404  ->  o canal abre e não toca
    ->  a sonda re-executa (porque o perfil está ausente)  ->  recomeça

⚠️ E O SINTOMA NÃO ACUSA. Sem perfil, `router` lê `_pp = {}`, `_pp_trust` é
False, `prof_needs_proxy` vira False, e o app entrega a URL direta — que para
esta fonte (redireciona para CDN, manifesto com caminhos absolutos da raiz)
devolve 404 em cada segmento. Medido:

    segmento no host do REDIRECT   HTTP 200, 4,3 MB
    segmento no host ORIGINAL      HTTP 404

Nenhum erro é logado; o player apenas não toca.

⚠️ POR QUE ISTO NÃO TINHA TESTE: `upsert_source_meta` não é coberto por
nenhum. Os sete campos preservados foram acrescentados um a um, cada um depois
de um incidente próprio, e cada um trouxe só um comentário. Este arquivo
inverte isso: a asserção é sobre a LISTA inteira, então um oitavo campo
esquecido falha aqui em vez de em produção meses depois.
"""

from __future__ import annotations

import inspect

from hearqa_ai.iptv import cache


def _fonte() -> str:
    return inspect.getsource(cache.upsert_source_meta)


class TestOPerfilSobreviveAoRefresh:
    def test_playbackProfile_e_preservado(self) -> None:
        """⚠️ O CAMPO EXATO que causou o incidente."""
        assert "playbackProfile" in _fonte(), (
            "`upsert_source_meta` é um `put_item` (substitui a linha inteira) e "
            "não copia `playbackProfile` da versão anterior — a sonda grava, o "
            "refresh apaga 3h depois, e a fonte volta a servir a URL sem proxy"
        )

    def test_e_preservado_do_ITEM_EXISTENTE(self) -> None:
        """Não basta o nome aparecer: tem de vir de `existing`.

        Uma correção que apenas aceitasse `playback_profile` como PARÂMETRO não
        conserta nada — o cron não o passa, e o campo continuaria sendo apagado.
        """
        # ⚠️ SEM COMENTÁRIOS. O comentário que EXPLICA a preservação cita o campo
        # várias vezes, e `str.index` achava a primeira dessas menções em vez do
        # código — o teste ficava vermelho com a correção já aplicada. Armadilha
        # que este repositório registra em vários arquivos.
        fonte = "\n".join(
            l for l in _fonte().split("\n") if not l.strip().startswith("#")
        )
        assert 'existing.get("playbackProfile")' in fonte, (
            "`playbackProfile` aparece mas não é lido de `existing` — o refresh "
            "continua apagando o que a sonda gravou"
        )
        assert 'item["playbackProfile"] = existing[' in fonte, (
            "o campo é lido de `existing` e não é copiado para o item gravado"
        )


class TestOQueNAOPodeQUEBRAR:
    """⚠️ Os outros sete campos foram acrescentados um a um, cada um depois de
    um incidente. Perder qualquer um repete aquele incidente, e o `put_item`
    torna isso invisível até alguém reparar semanas depois."""

    def test_todos_os_campos_preservados_continuam_na_lista(self) -> None:
        # ⚠️ SEM COMENTÁRIOS, e testado por mutação: procurando o nome no texto
        # inteiro, apagar `if existing.get("health")` deixava o teste VERDE —
        # o comentário logo acima ainda dizia "health". A asserção tem de olhar
        # a leitura de `existing`, que é o que faz o trabalho.
        fonte = "\n".join(
            l for l in _fonte().split("\n") if not l.strip().startswith("#")
        )
        for campo, consequencia in (
            ("country", "a busca do TMDB perde o idioma do catálogo"),
            ("lastSeenAt", "o cron passa a refrescar fontes dormentes para sempre"),
            ("maxConnections", "some a dica 'você atingiu o limite de streams'"),
            ("importPhase", "um cliente que faz polling vê o estado sumir"),
            ("xmltvHash", "o guia congela ou é rebaixado sem necessidade"),
            ("subStatus", "a situação da assinatura capturada no connect se perde"),
            ("health", "o cartão e o admin param de ler a última verificação"),
            ("playbackProfile", "o canal abre e não toca, sem erro nenhum"),
            ("qualityEpoch", (
                "o carimbo de cache do cliente RETROCEDE, e uma TV que já tinha a "
                "ordem de feeds aprendida volta a servir a antiga do IndexedDB"
            )),
        ):
            # ⚠️ A LEITURA DE `existing`, não o nome solto. Mutação testada:
            # trocar `if existing.get("health")` por `if False:` deixa a linha
            # `item["health"] = existing["health"]` no corpo, então procurar só
            # o nome mantinha o teste VERDE com a preservação desativada.
            # `subStatus` e `subExpiresAt` vêm de um laço sobre uma tupla, então
            # a forma ali é `existing.get(f)` — ambas contam.
            lido = (
                f'existing.get("{campo}")' in fonte
                or (campo in ("subStatus", "subExpiresAt") and "existing.get(f)" in fonte)
            )
            assert lido, (
                f"`{campo}` deixou de ser lido do item existente no `put_item` — "
                f"{consequencia}"
            )

    def test_o_put_item_continua_sendo_um_PUT(self) -> None:
        """⚠️ A FRONTEIRA, e a razão de a correção ser uma cópia e não um
        `update_item`.

        Trocar por `update_item` parece mais limpo e muda o contrato: um PUT
        garante que a linha reflete EXATAMENTE o refresh atual (canais que
        sumiram, flags que deixaram de valer). Um update parcial deixaria
        atributos órfãos de refreshes antigos, que é um defeito diferente e
        mais difícil de ver. A preservação explícita é deliberada.
        """
        assert "put_item" in _fonte(), (
            "o upsert deixou de ser um PUT — atributos de refreshes antigos "
            "passam a sobreviver como lixo na linha"
        )
