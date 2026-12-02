"""O nome da MÚSICA não pode ser gravado como artista.

O DEFEITO MEDIDO
================
O pool resolve o artista de cada upload com uma chamada de modelo
(`_com_artista_resolvido` → `artist_of_upload`), que lê `(título, canal)`. Mas
em português as duas ordens de título convivem, e sem o canal no título não há
desempate. MEDIDO nesta base:

    ("Xangai - Pequenina", "Kuarup Produtora")  ->  'Pequenina'
    ("Xangai – Kukukaya",  "Kuarup Produtora")  ->  'Kukukaya'

O nome da MÚSICA virou artista, e o índice **não tem TTL**: ficou
`s1|pequenina|xangai` para sempre, para todos os usuários.

⚠️ E ESTA ESCRITA ERA A ÚNICA DAS TRÊS SEM CONFERÊNCIA — a que grava 72% das
linhas (`_garante_linha_no_indice` mede: 683 de 948 faixas eram órfãs):

    colheita   `harvest.py`   `performs_track` sobre o canal
    busca      `search.py`    `_channel_actually_performs_it` no vencedor
    POOL       nada

A PERGUNTA CERTA, E POR QUE NÃO É UM PISO
=========================================
`performs_track` pergunta **"esta gravação existe neste catálogo?"** — nada
sobre audiência. Medido em holdout de 28 casos: **14/14 genuínos, 10/10
impostores**. Um piso de ouvintes aqui seria o filtro de idioma que a
invariante 2 proíbe: Amália Rodrigues tem 30.239 ouvintes, Nusrat 29.620.

MEDIDO contra o Last.fm real, 6 de 6 incluindo não anglófono:

    performs_track('Pequenina','Xangai')         False   <- a inversão
    performs_track('Xangai','Pequenina')         True
    performs_track('Luiz Gonzaga','Asa Branca')  True
    performs_track('石川さゆり','津軽海峡冬景色')        True

⚠️ DUAS AFIRMAÇÕES POSITIVAS PARA TROCAR, e é isso que protege a cauda: só
inverte quando o provedor diz que a ordem lida NÃO existe **e** que a invertida
existe. Silêncio, erro ou dúvida mantêm o que o modelo disse.

⚠️ ESTE ARQUIVO NÃO CHAMA A REDE. A medição acima é PROVENIÊNCIA no docstring;
os testes prendem a CONSEQUÊNCIA no código, a custo zero.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "hearqa_ai"
_POOL = "home/discovery/station_pool.py"


def _funcao(relativo: str, nome: str):
    arvore = ast.parse((_SRC / relativo).read_text(encoding="utf-8"))
    for no in ast.walk(arvore):
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and no.name == nome:
            return no
    raise AssertionError(f"`{nome}` não existe mais em {relativo}")


class TestAEscritaDoPoolConfereAOrdem:
    """A guarda central: a resposta do modelo passa pelo provedor."""

    def test_a_resolucao_por_modelo_e_conferida(self) -> None:
        """⚠️ A CONFERÊNCIA FICA DEPOIS DO MODELO, não antes.

        Minha primeira tentativa pôs a verificação em
        `_garante_linha_no_indice`, e MEDI que não pegava: `identity.artist_of`
        já lia 'Xangai' corretamente ali. Quem inverte é o modelo, em
        `_com_artista_resolvido`, que roda ANTES.
        """
        f = _funcao(_POOL, "_com_artista_resolvido")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "_ordem_confirmada" in chamadas, (
            "`_com_artista_resolvido` grava a resposta do modelo sem conferir a "
            "ordem. Um título 'MÚSICA - ARTISTA' volta a gravar o nome da "
            "música como artista no índice permanente, que não tem TTL."
        )

    def test_a_conferencia_pergunta_ao_provedor(self) -> None:
        """Não é regra de vocabulário nem lista de nomes: é o catálogo."""
        f = _funcao(_POOL, "_ordem_confirmada")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "performs_track" in chamadas, (
            "`_ordem_confirmada` não consulta `performs_track`. Decidir a ordem "
            "por heurística de texto seria uma régua de vocabulário, que esta "
            "base recusa — o provedor é quem sabe se a gravação existe."
        )

    def test_exige_DUAS_afirmacoes_para_inverter(self) -> None:
        """⚠️ A GUARDA QUE PROTEGE A CAUDA. Inverter com UMA resposta negativa
        faria toda abstenção do Last.fm virar inversão — e ele abstém
        justamente no catálogo que mal cataloga (enka, qawwali, fado)."""
        f = _funcao(_POOL, "_ordem_confirmada")
        perguntas = [
            no for no in ast.walk(f)
            if isinstance(no, ast.Call)
            and (getattr(no.func, "id", "") == "performs_track")
        ]
        assert len(perguntas) >= 2, (
            f"`_ordem_confirmada` chama `performs_track` {len(perguntas)}x. "
            "Inverter precisa de DUAS afirmações: a ordem lida não existe E a "
            "invertida existe. Com uma só, abstenção vira inversão."
        )


class TestAbstencaoNuncaInverte:
    """⚠️ A METADE QUE DECIDE SE A GUARDA SOBREVIVE. Uma conferência que
    inverte por dúvida apaga cena inteira."""

    @pytest.mark.parametrize(
        ("artista", "titulo"),
        [
            ("", "Alguma Musica"),             # sem artista
            ("Ato A", ""),                     # sem título
            ("Ato A", "Ato A"),                # artista == título
        ],
    )
    @pytest.mark.asyncio
    async def test_entrada_degenerada_devolve_o_que_veio(
        self, artista: str, titulo: str, monkeypatch
    ) -> None:
        """⚠️ O PROVEDOR AQUI DIRIA 'INVERTE' — e é isso que torna o teste
        capaz de ficar vermelho.

        A primeira versão deste teste NÃO passava por um fake, e
        `scripts/mutar.py` provou que ela era inerte: apagar a guarda de
        entrada degenerada deixava os 14 testes VERDES, porque o Last.fm real
        abstém-se nestas entradas e devolve o mesmo valor que a guarda. Com um
        provedor que afirma as duas ordens, só a guarda impede a troca.
        """
        from hearqa_ai.home.discovery.station_pool import _ordem_confirmada
        from hearqa_ai.home.providers import lastfm

        chamadas: list[tuple[str, str]] = []

        async def espia(artista_: str, titulo_: str) -> bool:
            chamadas.append((artista_, titulo_))
            return len(chamadas) > 1   # 1ª: não existe; 2ª: a invertida existe

        monkeypatch.setattr(lastfm, "performs_track", espia)
        assert await _ordem_confirmada(artista, titulo) == artista, (
            "uma entrada degenerada (sem artista, sem título, ou artista igual "
            "ao título) chegou a perguntar ao provedor e foi invertida. A "
            "guarda de entrada tem de devolver o que veio ANTES de qualquer "
            "pergunta."
        )
        assert not chamadas, (
            f"a guarda deixou {len(chamadas)} pergunta(s) chegarem ao provedor "
            f"({chamadas}) numa entrada degenerada — gasto e risco sem "
            "nenhuma informação a ganhar."
        )

    @pytest.mark.asyncio
    async def test_erro_do_provedor_mantem_o_modelo(self, monkeypatch) -> None:
        """Um provedor fora do ar não pode reescrever identidade."""
        from hearqa_ai.home.discovery.station_pool import _ordem_confirmada
        from hearqa_ai.home.providers import lastfm

        async def explode(*a, **k):
            raise RuntimeError("provedor fora")

        monkeypatch.setattr(lastfm, "performs_track", explode)
        assert await _ordem_confirmada("Ato A", "Ato A - Musica B") == "Ato A"

    @pytest.mark.asyncio
    async def test_as_duas_ordens_desconhecidas_mantem(self, monkeypatch) -> None:
        """⚠️ O CASO DA CAUDA: o Last.fm não conhece nem uma nem outra. Isso é
        abstenção, não evidência de inversão — e é o estado normal de
        `qawwali`, `enka` e `joik`."""
        from hearqa_ai.home.discovery.station_pool import _ordem_confirmada
        from hearqa_ai.home.providers import lastfm

        async def nao_sei(*a, **k):
            return False

        monkeypatch.setattr(lastfm, "performs_track", nao_sei)
        assert await _ordem_confirmada("Ato A", "Ato A - Musica B") == "Ato A"


class TestSobrescreverExigeApoioDoCatalogo:
    """⚠️ A LACUNA QUE O REPARO REAL REVELOU, e ela é separada da inversão.

    `_ordem_confirmada` só pergunta pela INVERSÃO (A↔B). Rodei
    `repair_artists` contra o pool vivo e ele trocou TRÊS nomes que o
    catálogo não confirmava, com `invertidos=0` — a guarda da inversão passou
    por cima porque não era inversão nenhuma:

        'Lukkas'  -> 'Luiz Gonzaga'   a faixa é "Lukkas, Luiz Gonzaga"
        'Piseiro' -> 'Gustavo'        o primeiro nome de um remixer
        'EUCALOL' -> 'Estampas'       um PEDAÇO do título da música

    As duas últimas são PIORES que o que havia antes, e iam para um índice
    sem TTL compartilhado por todos. O banco foi restaurado do backup.

    ⚠️ E A REGRA É ASSIMÉTRICA POR MEDIÇÃO. Exigir apoio para MANTER apagaria
    mais verdade que ruído: das 45 atribuições do pool, só 19 são
    corroboradas, e entre as 26 restantes estão `Falamansa`, `Marina Elali`,
    `Clara Nunes & Sivuca` e `Humberto e Ronaldo` — todas CERTAS. O Last.fm
    não cataloga ao vivo, medley, remix nem dupla.
    """

    def test_a_troca_passa_pelo_apoio_do_catalogo(self) -> None:
        """A guarda por AST: a escrita consulta `_o_catalogo_apoia`."""
        f = _funcao(_POOL, "_com_artista_resolvido")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "_o_catalogo_apoia" in chamadas, (
            "`_com_artista_resolvido` sobrescreve o nome só com a conferência "
            "de inversão. Um palpite do modelo que não seja inversão (um "
            "remixer, um pedaço do título) volta a substituir uma atribuição "
            "que já estava melhor."
        )

    def test_o_apoio_pergunta_ao_provedor(self) -> None:
        f = _funcao(_POOL, "_o_catalogo_apoia")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "performs_track" in chamadas, (
            "`_o_catalogo_apoia` não consulta `performs_track` — decidir apoio "
            "por heurística de texto seria a régua de vocabulário que esta "
            "base recusa."
        )

    @pytest.mark.asyncio
    async def test_sem_apoio_o_nome_gravado_fica(self, monkeypatch) -> None:
        """⚠️ OS TRÊS CASOS REAIS do reparo, como o pool os tinha."""
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def nunca_apoia(*a, **k):
            return False

        monkeypatch.setattr(lastfm, "performs_track", nunca_apoia)

        casos = [
            ("Lukkas", "Lukkas, Luiz Gonzaga - MTG XOTE DAS MENINAS", "Luiz Gonzaga"),
            ("Piseiro", "Falamansa - Xote Da Alegria - VERSAO PISEIRO", "Gustavo"),
            ("EUCALOL", "ESTAMPAS EUCALOL - Xangai", "Estampas"),
        ]
        envs = [
            MediaEnvelope(
                id=f"v{i}", src=f"v{i}", title=t, subtitle=s,
                durationSeconds=200, adapter="youtube", kind="music",
                provider=ProviderRef(id="youtube", label="YouTube"),
            )
            for i, (s, t, _) in enumerate(casos)
        ]
        propostos = [novo for _, _, novo in casos]

        async def modelo(_pares):
            return propostos

        monkeypatch.setattr(
            "hearqa_ai.shared.artist_of_upload.artists_of", modelo
        )
        saida = await station_pool._com_artista_resolvido(envs)
        for env, (gravado, _t, novo) in zip(saida, casos, strict=True):
            assert env.subtitle == gravado, (
                f"o nome gravado {gravado!r} foi substituído por {novo!r} sem "
                "apoio do catálogo — foi exactamente isto que o reparo real "
                "fez com 'Piseiro' -> 'Gustavo' e 'EUCALOL' -> 'Estampas'."
            )

    @pytest.mark.asyncio
    async def test_com_apoio_a_troca_acontece(self, monkeypatch) -> None:
        """⚠️ A OUTRA METADE: a guarda não pode congelar a resolução.

        Sem isto o teste acima passaria com a resolução por modelo
        inteiramente desligada — que é o defeito oposto, e o pool voltaria a
        gravar nome de canal como artista.
        """
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def sempre_apoia(*a, **k):
            return True

        monkeypatch.setattr(lastfm, "performs_track", sempre_apoia)

        env = MediaEnvelope(
            id="v1", src="v1", title="O Xote das Meninas",
            subtitle="Kuarup Produtora",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )

        async def modelo(_pares):
            return ["Luiz Gonzaga"]

        monkeypatch.setattr(
            "hearqa_ai.shared.artist_of_upload.artists_of", modelo
        )
        saida = await station_pool._com_artista_resolvido([env])
        assert saida[0].subtitle == "Luiz Gonzaga", (
            f"com apoio do catálogo a troca não aconteceu (ficou "
            f"{saida[0].subtitle!r}) — a guarda congelou a resolução e o pool "
            "volta a gravar o nome do CANAL como artista."
        )

    @pytest.mark.asyncio
    async def test_faixa_sem_nome_gravado_aceita_o_modelo(
        self, monkeypatch
    ) -> None:
        """⚠️ A GUARDA SÓ VALE PARA SOBRESCREVER. Com `subtitle` vazio não há
        nada a preservar, e exigir apoio deixaria a faixa anónima — pior que
        um palpite, porque sem nome a fama não tem o que julgar."""
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def nunca_apoia(*a, **k):
            return False

        monkeypatch.setattr(lastfm, "performs_track", nunca_apoia)

        env = MediaEnvelope(
            id="v1", src="v1", title="Uma Musica", subtitle="",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )

        async def modelo(_pares):
            return ["Algum Ato"]

        monkeypatch.setattr(
            "hearqa_ai.shared.artist_of_upload.artists_of", modelo
        )
        saida = await station_pool._com_artista_resolvido([env])
        assert saida[0].subtitle == "Algum Ato", (
            "uma faixa sem nenhum nome gravado ficou anónima. A guarda de "
            "corroboração existe para não PERDER identidade, não para "
            "impedir que ela seja atribuída pela primeira vez."
        )


class TestAGrafiaDoNomeEPreservada:
    """O nome do artista é lido por gente: `Xangai`, nunca `xangai`."""

    @pytest.mark.asyncio
    async def test_inverte_com_a_grafia_do_titulo(self, monkeypatch) -> None:
        """⚠️ `clean_title` normaliza para COMPARAR (minúsculas, acento
        dobrado). Gravar o resultado dobrado trocaria a grafia do artista no
        índice compartilhado."""
        from hearqa_ai.home.discovery.station_pool import _ordem_confirmada
        from hearqa_ai.home.providers import lastfm

        async def so_a_invertida(artista: str, titulo: str) -> bool:
            # ⚠️ COMPARA DOBRADO: `_ordem_confirmada` passa o título já
            # normalizado por `clean_title` ('ato maiusculo'), então um fake
            # que compare a grafia original nunca casa.
            return artista.casefold() == "ato maiusculo"

        monkeypatch.setattr(lastfm, "performs_track", so_a_invertida)
        r = await _ordem_confirmada("Musica B", "Ato Maiusculo - Musica B")
        assert r == "Ato Maiusculo", (
            f"devolveu {r!r} — a grafia do título cru tem de sobreviver, senão "
            "o índice compartilhado recebe o nome do artista em minúsculas."
        )


class TestOReparoCuraOQueJaEstaGravado:
    """⚠️ A LACUNA DO CAMINHO DO REPARO, medida contra o banco vivo.

    `_com_artista_resolvido` só confere a ordem quando o modelo propõe nome
    DIFERENTE do gravado. Numa linha já invertida o modelo ECOA o errado:

        ("Xangai - Pequenina", "Pequenina")  ->  'Pequenina'
        ("Xangai – Kukukaya",  "Kukukaya")   ->  'Kukukaya'

    Então o ramo da conferência nunca corria, e `repair_artists` deixava o
    nome da MÚSICA gravado como artista para sempre. O caminho de ESCRITA
    cura (ali o `subtitle` que chega é o CANAL, logo é diferente); só o
    reparo ficava sem cura.

    MEDIDO depois do conserto, no pool vivo: corrige **2** (`Pequenina` e
    `Kukukaya` → `Xangai`) e não toca nas outras **43**. `Jatobá` e `EUCALOL`
    continuam como estão — o Last.fm não conhece nenhuma das duas ordens, e
    isso é ABSTENÇÃO, não falha.
    """

    def test_o_reparo_confere_a_ordem_do_gravado(self) -> None:
        """⚠️ POR AST E NO PONTO DE CHAMADA. Um teste que só verificasse a
        existência de `_com_a_ordem_do_gravado` passaria com a chamada
        apagada de `repair_artists`."""
        f = _funcao(_POOL, "repair_artists")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "_com_a_ordem_do_gravado" in chamadas, (
            "`repair_artists` não confere a ordem do `subtitle` já gravado. "
            "Uma linha onde o modelo ecoa o nome errado (o caso MEDIDO de "
            "'Pequenina') nunca se cura — o reparo roda, diz que não mudou "
            "nada, e o nome da música fica como artista para sempre."
        )

    def test_a_conferencia_do_gravado_usa_a_MESMA_pergunta(self) -> None:
        """Não é régua nova: é `_ordem_confirmada`, que exige as duas
        afirmações (refuta a lida E confirma a invertida)."""
        f = _funcao(_POOL, "_com_a_ordem_do_gravado")
        chamadas = {
            getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            for no in ast.walk(f)
            if isinstance(no, ast.Call)
        }
        assert "_ordem_confirmada" in chamadas, (
            "`_com_a_ordem_do_gravado` decide a ordem por conta própria. Tem "
            "de reusar `_ordem_confirmada`, senão passam a existir DUAS regras "
            "para a mesma pergunta e elas divergem."
        )

    @pytest.mark.asyncio
    async def test_inverte_a_linha_gravada_invertida(self, monkeypatch) -> None:
        """O caso real: `subtitle` é o nome da MÚSICA."""
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def refuta_lida_confirma_invertida(artista: str, titulo: str):
            # 'Pequenina' NÃO canta 'xangai'; 'xangai' canta 'Pequenina'.
            return artista.casefold() == "xangai"

        monkeypatch.setattr(
            lastfm, "performs_track", refuta_lida_confirma_invertida
        )
        env = MediaEnvelope(
            id="v1", src="v1", title="Xangai - Pequenina", subtitle="Pequenina",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        saida = await station_pool._com_a_ordem_do_gravado([env])
        assert saida[0].subtitle == "Xangai", (
            f"ficou {saida[0].subtitle!r} — a linha gravada invertida não se "
            "curou, que é o defeito inteiro deste conserto."
        )

    @pytest.mark.asyncio
    async def test_a_ambiguidade_mantem_o_gravado(self, monkeypatch) -> None:
        """⚠️ A CATRACA ANTI-OVERFIT, e é ela que torna o conserto seguro.

        MEDIDO contra 9 linhas de outros mercados (Queen, 石川さゆり, Nusrat,
        BTS, Amália Rodrigues): ZERO inversões indevidas. `Queen` com
        "Bohemian Rhapsody" fica como está porque as DUAS ordens respondem
        `True` — e ambiguidade tem de manter o gravado, nunca inverter.
        """
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def as_duas_ordens_existem(*a, **k):
            return True

        monkeypatch.setattr(lastfm, "performs_track", as_duas_ordens_existem)
        env = MediaEnvelope(
            id="v1", src="v1", title="Queen - Bohemian Rhapsody",
            subtitle="Queen",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        saida = await station_pool._com_a_ordem_do_gravado([env])
        assert saida[0].subtitle == "Queen", (
            f"ficou {saida[0].subtitle!r} — com as duas ordens possíveis a "
            "conferência inverteu, e assim ela apagaria o artista certo de "
            "qualquer cena cujo nome também seja palavra de título."
        )

    @pytest.mark.asyncio
    async def test_abstencao_total_mantem_o_gravado(self, monkeypatch) -> None:
        """`Jatobá` e `EUCALOL` do pool real: o provedor não conhece nenhuma
        das ordens. Abstenção não é evidência de inversão."""
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def nao_conhece(*a, **k):
            return False

        monkeypatch.setattr(lastfm, "performs_track", nao_conhece)
        env = MediaEnvelope(
            id="v1", src="v1", title="Xangai - Matanca [Jatoba]",
            subtitle="Jatoba",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        saida = await station_pool._com_a_ordem_do_gravado([env])
        assert saida[0].subtitle == "Jatoba", (
            "uma cena que o provedor não cataloga teve a identidade reescrita "
            "— é assim que enka, qawwali e fado seriam apagados."
        )

    @pytest.mark.asyncio
    async def test_curar_o_nome_muda_a_chave_e_isso_e_o_GANHO(
        self, monkeypatch
    ) -> None:
        """⚠️ O QUE PARECE EFEITO COLATERAL E É O PRÓPRIO GANHO.

        `fame.chave_de` deriva a chave do ARTISTA, então curar o nome muda a
        chave: o pool passa a pedir `s1|xangai|pequenina` onde o índice guarda
        `s1|pequenina|xangai`. MEDIDO nas 4 linhas reais, a chave velha
        guardava `verdict: 'funda'` — a faixa estava rebaixada PARA SEMPRE sob
        um artista que não existe.

        Sem linha nova, `fame.ainda_vale` dá `False` e a música volta para a
        fila de perguntas, agora julgada como `Xangai`. Quem vier depois e
        achar que a chave órfã é bug tem de encontrar este teste primeiro.
        """
        from hearqa_ai.home.discovery import fame, station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def refuta_lida_confirma_invertida(artista: str, titulo: str):
            return artista.casefold() == "xangai"

        monkeypatch.setattr(
            lastfm, "performs_track", refuta_lida_confirma_invertida
        )
        env = MediaEnvelope(
            id="v1", src="v1", title="Xangai - Pequenina", subtitle="Pequenina",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        antes = fame.chave_de(env)
        depois = fame.chave_de((await station_pool._com_a_ordem_do_gravado([env]))[0])

        assert antes.sk != depois.sk, (
            "curar o nome não mudou a chave. Então o veredito continua preso "
            "ao artista falso, e a faixa fica rebaixada para sempre."
        )
        assert "xangai" in depois.sk.split("|")[1], (
            f"a chave nova é {depois.sk!r} — o campo do artista tem de passar "
            "a ser o artista de verdade, senão a cura não alcançou o índice."
        )
        # ⚠️ NÃO SE ASSERTA `fame.ainda_vale({}) is False` AQUI. Uma versão
        # deste teste fazia isso e era TAUTOLOGIA: não depende de nada neste
        # módulo, passaria com o conserto inteiro revertido. Quem já prende
        # essa regra é `test_degrada.py` ("uma linha nunca julgada volta para
        # a fila de perguntas") — conferido, não citado de memória.

    @pytest.mark.asyncio
    async def test_e_IDEMPOTENTE(self, monkeypatch) -> None:
        """⚠️ O DOCSTRING DE `repair_artists` PROMETE isto, e a promessa agora
        cobre um passo novo: *"rodar duas vezes não muda nada na segunda"*.

        Uma conferência que oscilasse reescreveria o índice compartilhado a
        cada execução. VERIFICADO contra o banco vivo: a segunda passada
        devolveu `trocados=0` e não escreveu pool nenhum.
        """
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.providers import lastfm
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        async def refuta_lida_confirma_invertida(artista: str, titulo: str):
            return artista.casefold() == "xangai"

        monkeypatch.setattr(
            lastfm, "performs_track", refuta_lida_confirma_invertida
        )
        env = MediaEnvelope(
            id="v1", src="v1", title="Xangai - Pequenina", subtitle="Pequenina",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        uma = await station_pool._com_a_ordem_do_gravado([env])
        duas = await station_pool._com_a_ordem_do_gravado(uma)
        assert uma[0].subtitle == "Xangai"
        assert duas[0].subtitle == uma[0].subtitle, (
            f"a segunda passada mudou {uma[0].subtitle!r} para "
            f"{duas[0].subtitle!r} — uma conferência que oscila reescreve o "
            "índice compartilhado a cada reparo."
        )

    @pytest.mark.asyncio
    async def test_faixa_sem_nome_nao_chega_a_perguntar(
        self, monkeypatch
    ) -> None:
        """Sem `subtitle` não há ordem para conferir.

        ⚠️ A ASSERÇÃO É SOBRE A CHAMADA, NÃO SOBRE O RESULTADO, e isto foi
        MEDIDO: `_ordem_confirmada("", …)` já devolve `''` por conta própria,
        então apagar a guarda do `subtitle` vazio não muda nada no valor de
        saída — `scripts/mutar.py` mostrou essa mutação SOBREVIVENDO a uma
        versão deste teste que só olhava o `subtitle`. O que a guarda faz de
        observável é não gastar a chamada, e é isso que se prende.
        """
        from hearqa_ai.home.discovery import station_pool
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        perguntas: list[str] = []

        async def espia(artista: str, titulo_cru: str) -> str:
            perguntas.append(artista)
            return artista

        monkeypatch.setattr(station_pool, "_ordem_confirmada", espia)
        env = MediaEnvelope(
            id="v1", src="v1", title="Alguma Musica", subtitle="",
            durationSeconds=200, adapter="youtube", kind="music",
            provider=ProviderRef(id="youtube", label="YouTube"),
        )
        saida = await station_pool._com_a_ordem_do_gravado([env])
        assert saida[0].subtitle == ""
        assert not perguntas, (
            f"chamou a conferência {len(perguntas)}x para uma faixa sem nome "
            "gravado. Não há ordem para conferir, e num reparo de 50 pools "
            "isso é uma ida ao provedor por faixa anónima, sem nada a ganhar."
        )
