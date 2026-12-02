"""Quais MÚSICAS respondem este pedido — na ordem em que a fonte as dá.

O DEFEITO QUE ISTO SUBSTITUI
============================
O veredito de fama era global: uma música ganhava o rótulo "famosa" por
aparecer em duas das 67 cenas do mundo, e depois era servida em QUALQUER
busca. Isso mede quanto o intérprete é taggeado, não se a música é a
referência daquele pedido:

    Queen "Bohemian Rhapsody"   5 cenas   #6 em `classic rock`
    Pink Floyd "Have a Cigar"   3 cenas   #79
    The Beatles "What Goes On"  2 cenas   FORA do top 200

As três passavam. MEDIDO, quantas das 20 servidas estavam no top 200 da
PRÓPRIA busca: classic rock 2, forró 1, jazz 3. O banco tinha 135, 50 e 26
delas tocáveis.

⚠️ A LISTA JÁ É A RESPOSTA. `tag.getTopTracks` devolve as músicas de uma cena
ordenadas por quem a ouve. Não há veredito a emitir — o que este módulo faz é
CRUZAR essa lista com o que o índice tem tocável, na ordem original.

⚠️ E NENHUM ESTILO APARECE AQUI. A lista vem do pedido do usuário; para um
pedido que não é tag (`"musica pra correr"`, `"rock nacional dos anos 90"`),
o modelo NOMEIA as tags e a fonte confirma quais existem. Medido, 5 de 8
pedidos reais não são tag e devolviam zero.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantas músicas pedir por tag. É o "top 200 de cada pesquisa" — a fonte
#: devolve ordenado, e o corte real quem faz é o que o índice tem.
POR_TAG = 200

#: Quantas tags o modelo pode nomear para um pedido que não é tag. Poucas e
#: ESTREITAS: `80s pop` e `80s new wave` respondem melhor que `pop`.
_TAGS_POR_PEDIDO = 6

#: Quantas músicas uma tag precisa ter para responder o pedido SOZINHA.
#:
#: ⚠️ CINQUENTA, e o número sai da fila: 20 vagas com variedade entre visitas
#: precisam de mais candidatos que vagas, e nem toda música de uma tag está no
#: índice. Medido, as tags que quebravam: `musica romantica` tem 17 e
#: `festa junina` 21 — as duas EXISTEM e nenhuma responde sozinha.
_TAG_QUE_RESPONDE_SOZINHA = 50

#: Abaixo de quantas músicas a FONTE não respondeu o pedido.
#:
#: ⚠️ VINTE, QUE É A FILA. O produto entrega 20; uma fonte que não chega lá não
#: respondeu, por definição — e é exatamente onde o modelo tem o que a fonte
#: não tem (pedido por atividade, cena que o Last.fm mal cataloga).
#:
#: ⚠️ E O PORTÃO É A CONTAGEM, NUNCA O ESTILO. Um limiar por gênero seria
#: overfit com prazo de validade; "a fonte devolveu 20?" vale para qualquer
#: pesquisa e se corrige sozinho quando o Last.fm melhora.
_POUCO_DA_FONTE = 20

_PROMPT = (
    "A listener asked for music. Name up to 6 Last.fm tags whose top tracks "
    "answer that ask.\n"
    "\n"
    "EVERY tag you name must be as SPECIFIC as the ask, or narrower. If the "
    "ask names a scene, a country, a language or an era, every tag must keep "
    "it: for 'rock nacional dos anos 90' name 'rock nacional', 'rock "
    "brasileiro', 'mpb' — never the bare 'rock', which answers a DIFFERENT, "
    "wider ask. A tag that drops any part of the ask can only add wrong "
    "answers, and it competes for the same slots as the right ones.\n"
    "\n"
    "NEVER name the bare genre word when the ask qualifies it. The same word "
    "is often a DIFFERENT scene once qualified: 'funk anos 2000' is Brazilian "
    "funk carioca (Bonde do Tigrão, Claudinho & Buchecha), while the bare tag "
    "'funk' is American funk/soul (Bruno Mars, Earth Wind & Fire) — the wrong "
    "continent, the wrong decade, the wrong music. Keep the qualifier in "
    "every tag you name, or name a different scene entirely.\n"
    "\n"
    "Name tags the way listeners actually write them — established genre, "
    "scene, era and mood names ('rock nacional', 'northern soul', 'new wave', "
    "'bolero', 'mpb', 'ambient'), not descriptions of the ask. Tags that "
    "nobody uses are discarded before they are read, so a name you are unsure "
    "of costs nothing: name it AND the closest scene you are sure of.\n"
    "\n"
    "Answer with the tag names separated by commas, nothing else. "
    "If the ask is not about music at all, answer with an empty string."
)


class _Tags(BaseModel):
    """⚠️ UMA STRING, NÃO UMA LISTA — e a diferença é o pedido inteiro.

    MEDIDO com o mesmo prompt e o mesmo pedido, 8 chamadas cada:

        output_type com `tags: list[str]`   0/8 ok
        output_type com `tags: str`         6/8 ok

    `funk anos 2000` falhava 75% das vezes com `UnexpectedModelBehavior`
    ("Exceeded maximum output retries") e a fila saía com 7 faixas. O modelo
    sabe a resposta — com saída livre ele devolve
    "funk, funk carioca, baile funk" — e tropeça em produzir o ARRAY.
    """

    tags: str


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Tags, retries=3)


async def tags_do_pedido(pedido: str) -> list[str]:
    """As tags que respondem este pedido — a própria, se ela existir.

    ⚠️ O PEDIDO PRIMEIRO, e sem pagar modelo quando ele já é uma tag. Medido,
    `forro` e `enka` respondem direto; `musica pra correr` e `rock nacional
    dos anos 90` devolvem ZERO e só o modelo os alcança.
    """
    from hearqa_ai.home.providers.lastfm import tag_top_tracks

    pedido = (pedido or "").strip()
    if not pedido:
        return []
    # ⚠️ UMA TAG MAGRA NÃO PODE SEQUESTRAR O PEDIDO. `musica romantica` É uma
    # tag do Last.fm — com 17 músicas. Aceitar qualquer tag que exista fazia o
    # pedido parar ali e nunca chamar o modelo, que nomearia `romantico`,
    # `bolero`, `mpb romantica`. O piso pergunta "esta tag SOZINHA responde?",
    # e a resposta é quantas músicas ela tem contra as vagas de uma fila.
    try:
        propria = await tag_top_tracks(pedido, limit=POR_TAG)
        if len(propria) >= _TAG_QUE_RESPONDE_SOZINHA:
            return [pedido]
    except Exception:  # noqa: BLE001 - a fonte muda não derruba o pedido
        propria = []

    # ⚠️ DUAS TENTATIVAS, PORQUE A FALHA AQUI É INTERMITENTE E NÃO DETERMINÍSTICA.
    #
    # `UnexpectedModelBehavior` ("Exceeded maximum output retries") aparece e
    # some para o MESMO pedido — este arquivo já registra 6/8 no `_Tags` com
    # saída `str`, e os 2 que faltam são isto. Uma única falha apagava o pedido
    # inteiro: MEDIDO, `rock nacional dos anos 90` voltou VAZIO numa rodada e
    # deu `['rock nacional', 'rock brasileiro']` na seguinte, sem nada mudar.
    #
    # ⚠️ E REPETIR AQUI NÃO É O MESMO QUE `retries=3` DO AGENTE: aquele
    # reapresenta o erro de validação na MESMA conversa, e `conjunto.py` já
    # registra que com `temperature=0.0` isso reproduz a mesma falha. Esta é
    # uma chamada nova.
    r = None
    for tentativa in (1, 2):
        try:
            r = await _agent().run(f"ask={pedido!r}")
            break
        except Exception as exc:  # noqa: BLE001 - o modelo falha, o pedido não
            if tentativa == 2:
                from hearqa_ai.shared.agents import note_unavailable

                note_unavailable("musicas_do_pedido", exc)
    if r is None:
        # ⚠️ UMA FALHA DO MODELO NÃO É "NÃO EXISTE TAG". Devolver `[]` aqui
        # apagava o pedido em silêncio — medido, `musica romantica` estourava
        # o modelo (`UnexpectedModelBehavior`) e a fila saía com 1 faixa. A
        # tag própria, mesmo magra, é melhor que nada.
        return [pedido] if propria else []
    propostas = [
        t.strip() for t in str(r.output.tags or "").split(",") if t.strip()
    ]
    # ⚠️ O MODELO PROPÕE, O LAST.FM DECIDE — e é o que torna o pedido de tags
    # ESTREITAS seguro. Ele não enxerga o vocabulário do Last.fm, então mandá-lo
    # ser específico o faz INVENTAR e mandá-lo ser grande o faz GENERALIZAR.
    # Medido nas 38 tags que ele propôs para 8 pedidos, 13 não existem:
    #
    #     2010 pop, 2010 rock, rock nacional dos anos 90   0 faixas
    #     rock nacional, rock brasileiro, 80s pop        200 faixas
    #
    # Verificar custa uma chamada cacheada por tag e nenhuma cota do YouTube,
    # e é o mesmo propor-e-verificar de `tag_canonical` e `scene_discovery`.
    tags = [t for t in propostas if await _tem_material(t)][:_TAGS_POR_PEDIDO]
    # ⚠️ E A TAG MAGRA NÃO É JOGADA FORA — ela é a mais específica que existe.
    # Ela vai junto, na frente: 17 músicas de `musica romantica` mais as
    # centenas de `bolero` respondem melhor que qualquer uma sozinha.
    if propria and pedido not in tags:
        tags = [pedido, *tags]
    # ⚠️ NENHUMA TAG SOBREVIVENTE NÃO É "NÃO EXISTE MÚSICA". Se o modelo só
    # inventou nomes, a tag própria — mesmo magra — ainda responde melhor que
    # uma fila vazia. É a mesma lição de `note_unavailable` acima.
    if not tags and propria:
        return [pedido]
    if not tags and propostas:
        # ⚠️ E SE NADA SOBREVIVEU, PERGUNTE DE NOVO EM VEZ DE DESISTIR.
        #
        # Exigir que toda tag guarde o qualificador do pedido é o que conserta
        # `funk anos 2000` (a tag nua `funk` é Bruno Mars e Earth, Wind & Fire
        # — outro continente), e a mesma exigência pode não ter resposta:
        # MEDIDO, `house dos anos 90` e `reggae jamaicano` voltavam VAZIOS
        # enquanto `90s house` (180 faixas) e `roots reggae` (200, Bob Marley)
        # existem e ninguém as propôs.
        #
        # Vazio aqui seria transformar "não achei o nome" em "não existe
        # música", que é a abstenção virando rejeição que este projeto já
        # registra várias vezes. A segunda pergunta pede a CENA MAIS AMPLA que
        # de fato existe, e a verificação continua valendo — então ela não
        # reabre a porta para nome inventado, só para nome mais largo.
        try:
            # ⚠️ E ELA DIZ POR QUE FALHOU, senão o modelo repete a mesma
            # forma. MEDIDO em `reggae jamaicano`: ele propôs as seis
            # variantes `reggae jamaicano roots`, `reggae jamaicano dub`,
            # `reggae jamaicano ska` — colando a frase do pedido em vez de
            # nomear a cena. As cenas certas (`roots reggae`, `dancehall`,
            # `rocksteady`) têm 200 faixas cada e nenhuma foi proposta.
            r2 = await _agent().run(
                f"ask={pedido!r}\n"
                "None of your tags exist on Last.fm. You repeated the words "
                "of the ask; a tag is what LISTENERS type, not a translation "
                "of the request. Name the scenes by their own established "
                "names, in the language the scene itself uses — the closest "
                "ones that certainly DO exist, even if broader than the ask."
            )
            largas = [
                t.strip()
                for t in str(r2.output.tags or "").split(",")
                if t.strip()
            ]
        except Exception as exc:  # noqa: BLE001 - o modelo falha, o pedido não
            from hearqa_ai.shared.agents import note_unavailable

            note_unavailable("musicas_do_pedido_amplo", exc)
            return []
        tags = [t for t in largas if await _tem_material(t)][:_TAGS_POR_PEDIDO]
        log.info(
            "musicas_do_pedido_segunda_pergunta",
            pedido=pedido[:40], propostas=len(propostas), tags=len(tags),
        )
    return tags


#: Quantas faixas uma tag proposta precisa ter para valer uma vaga. UMA — o
#: portão aqui separa "esta tag existe" de "o modelo inventou este nome", e não
#: julga tamanho: `80s synthpop` tem 7 faixas e é uma cena real, enquanto as 13
#: inventadas têm exatamente zero. Quem pondera profundidade é o intercalar.
_TAG_QUE_EXISTE = 1


async def _tem_material(tag: str) -> bool:
    """Esta tag existe no Last.fm, ou o modelo inventou o nome?"""
    from hearqa_ai.home.providers.lastfm import tag_top_tracks

    try:
        return len(await tag_top_tracks(tag, limit=POR_TAG)) >= _TAG_QUE_EXISTE
    except Exception:  # noqa: BLE001 - a fonte muda não derruba o pedido
        # ⚠️ FALHA DE REDE NÃO É "TAG INVENTADA". Descartar aqui apagaria tags
        # boas num soluço do provedor; o intercalar já ignora lista vazia.
        return True


async def musicas_do_pedido(pedido: str, *, limite: int = 200) -> list[Target]:
    """As músicas que respondem este pedido, na ordem da fonte.

    ⚠️ INTERCALA AS TAGS quando são várias: a 1ª de cada, depois a 2ª de cada.
    Concatenar faria a primeira tag ocupar a fila inteira, e um pedido que
    precisa de várias tags precisa delas JUNTAS — `anos 80 internacional` é
    `80s pop` E `80s new wave`.

    Zero cota do YouTube: `tag_top_tracks` é Last.fm, cacheado 7 dias.
    """
    from hearqa_ai.home.discovery import target as target_mod
    from hearqa_ai.home.providers.lastfm import tag_top_tracks

    # ⚠️ SEM TAG NÃO É "SEM RESPOSTA", e o retorno cedo que morava aqui era o
    # buraco: um pedido que a fonte não cataloga é exatamente onde o modelo
    # serve, e ele nunca era alcançado. MEDIDO, `funk anos 2000` voltava ZERO
    # nas rodadas em que a nomeação de tags falhava — e é um pedido cujo
    # cânone qualquer um conhece.
    tags = await tags_do_pedido(pedido)

    listas: list[list[tuple[str, str]]] = []
    for tag in tags:
        try:
            faixas = await tag_top_tracks(tag, limit=POR_TAG)
        except Exception:  # noqa: BLE001 - uma tag muda não derruba as outras
            continue
        if faixas:
            listas.append(faixas)

    alvos: list[Target] = []
    for i in range(POR_TAG):
        for lista in listas:
            if i >= len(lista):
                continue
            artista, titulo = lista[i]
            if artista and titulo:
                alvos.append(
                    Target(
                        artist=artista, title=titulo,
                        # ⚠️ `rank` É A POSIÇÃO NESTE PEDIDO, e é isso que faz
                        # dele uma medida comparável: não é a posição no
                        # catálogo de ninguém.
                        rank=len(alvos), source="pedido",
                    )
                )
        if len(alvos) >= limite:
            break

    alvos = target_mod.dedupe(alvos)
    # ⚠️ QUANDO A FONTE NÃO RESPONDE, O MODELO NOMEIA — e este portão é o que
    # impede isso de estragar o resto.
    #
    # Um pedido por ATIVIDADE tem tags no Last.fm (`running`, `sleep music`
    # existem) e o topo delas é obscuro, porque ninguém taggeia "Eye of the
    # Tiger" como `running` — as pessoas taggeiam por GÊNERO. MEDIDO:
    #
    #     musica pra correr   Farben Lehre, Gidropony, Azealia Banks
    #     musica pra dormir   mewithoutYou, Anugama, C418
    #
    # ⚠️ E O MODELO SÓ ENTRA ONDE A FONTE FALHA, nunca ao lado dela. Onde a
    # tag cobre a cena ele é PIOR — medido em `fado`, ele escolhe Amália
    # "Estrada da Vida" (0 ouvintes) e "O Mar" (0) enquanto a tag tem "Uma
    # Casa Portuguesa" (30.241) e "Barco Negro" (14.987). Ele aproxima de
    # memória; a fonte TEM o dado.
    #
    # O portão é a CONTAGEM, não o estilo: "a fonte devolveu material que
    # responde?". Vale para qualquer pesquisa, e nenhum gênero aparece aqui.
    from hearqa_ai.home.discovery import musicas_do_modelo

    # ⚠️ SEM TAG A FONTE NÃO RESPONDEU, seja o pedido uma cena ou não — e este
    # ramo não precisa perguntar nada ao portão. MEDIDO, `funk anos 2000`
    # voltava ZERO quando a nomeação de tags falhava (ela é intermitente, ver
    # `tags_do_pedido`), e o portão dizia "é uma cena" — corretamente, e sem
    # material nenhum atrás. Um pedido cujo cânone qualquer um conhece saía
    # vazio por um soluço do modelo.
    cataloga = (
        await musicas_do_modelo.a_fonte_cataloga(pedido) if tags else False
    )
    if len(alvos) < _POUCO_DA_FONTE or not cataloga:
        do_modelo = await musicas_do_modelo.musicas_nomeadas(pedido)
        if do_modelo:
            # ⚠️ NA FRENTE QUANDO O PEDIDO NÃO É UMA CENA, e atrás quando a
            # fonte só ficou curta. São dois casos e a ordem é oposta:
            #
            #   ATIVIDADE   a tag EXISTE e o topo dela é ruído (`running` abre
            #               com Farben Lehre). Pôr o modelo atrás o deixava
            #               fora do corte de 20 — medido, a fila não mudava
            #               em nada. Aqui ele é a resposta.
            #
            #   CENA CURTA  a fonte devolveu pouco mas o que devolveu é o
            #               cânone ORDENADO. O modelo completa a cauda e
            #               nunca desloca o que a cena reconhece.
            alvos = (
                target_mod.dedupe(do_modelo + alvos)
                if not cataloga
                else target_mod.dedupe(alvos + do_modelo)
            )
    alvos = alvos[:limite]
    log.info(
        "musicas_do_pedido",
        pedido=pedido[:40], tags=len(tags), musicas=len(alvos),
    )
    return alvos


async def do_banco(pedido: str, *, limite: int = 20) -> list:
    """As músicas deste pedido que o índice tem TOCÁVEIS, na ordem do pedido.

    É a consulta que o produto pede — "me dê as famosas desta busca" — e ela
    não julga nada: a fonte já ordenou, o índice diz o que toca.

    Medido: classic rock 135 tocáveis do top 200, samba 92, forró 50. Menos de
    um segundo, zero cota do YouTube.
    """
    from hearqa_ai.home.discovery import song_store
    from hearqa_ai.home.discovery.search import envelope_from_stored_song

    alvos = await musicas_do_pedido(pedido)
    if not alvos:
        return []

    fora: list = []
    #: Em lotes, porque `get_many` lê 100 chaves por vez — e parando assim que
    #: a fila enche, para não pagar leitura que ninguém vai usar.
    passo = 100
    for i in range(0, len(alvos), passo):
        bloco = [a for a in alvos[i:i + passo] if a.key]
        if not bloco:
            continue
        try:
            linhas = await song_store.get_many([a.key for a in bloco])
        except Exception:  # noqa: BLE001 - sem banco, o chamador busca
            break
        for alvo in bloco:
            for candidato in (linhas.get(alvo.key.sk) or [])[:1]:
                try:
                    fora.append(envelope_from_stored_song(candidato))
                except Exception:  # noqa: BLE001 - linha torta não afunda
                    continue
        if len(fora) >= limite:
            break

    log.info(
        "musicas_do_pedido_do_banco",
        pedido=pedido[:40], pedidas=len(alvos), tocaveis=len(fora),
    )
    return fora[:limite]


__all__ = ["POR_TAG", "do_banco", "musicas_do_pedido", "tags_do_pedido"]
