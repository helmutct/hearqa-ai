"""Esta faixa já está representada no lote? E ela se diz do artista pedido?

POR QUE ESTE MÓDULO EXISTE
==========================
Quatro caminhos precisam da MESMA resposta — o fan-out ao vivo, o pool guardado,
a contribuição do pool e o refil. Enquanto ela morava no meio de `radio.py`, era
uma função privada que quatro lugares alcançavam por proximidade, não por
contrato; e o pool cacheado já reintroduziu uma vez a duplicata que o fan-out
tinha acabado de resolver.

⚠️ `e_duplicata` MUTA OS DOIS CONJUNTOS — ela também é o passo de "reivindicar
esta faixa". É por isso que não mora em `identity`: aquele módulo é de funções
PURAS sobre strings, e misturar estado de lote lá apagaria a distinção que o
torna confiável.

⚠️ A DOBRA PELA ÂNCORA É ESCOPADA DE PROPÓSITO. Dobrar só pelo título fundiria
o "Hello" de Adele com o de Lionel Richie — a colisão que `song_key` existe para
impedir. Restringir à faixa que SE DIZ do artista da estação é o que torna a
dobra segura: duas músicas de mesmo nome não podem ambas ser dele.

⚠️ CAMADAS: importa só `identity` (peer em `discovery/`) e o envelope. NUNCA
`radio`. `tests/home/test_as_camadas.py` prende a direção.
"""

from __future__ import annotations

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.discovery.identity import artist_of
from hearqa_ai.home.schemas import MediaEnvelope


def reivindica_o_artista(env: MediaEnvelope, artist: str) -> bool:
    """Does this upload present itself as that artist's recording?

    Their own channel, or their name in the title — which is how a reupload
    identifies what it copied ("convar HUN" uploading "Guns N' Roses - You
    Could Be Mine"). A containment test rather than an equality one, because
    the title carries more than the name.
    """
    want = identity.artist_key(artist)
    if not want:
        return False
    if identity.artist_key(artist_of(env)) == want:
        return True
    return identity.normalise(artist) in identity.normalise(env.title or "")
def e_duplicata(
    env: MediaEnvelope,
    seen: set[str],
    seen_song_keys: set[str],
    *,
    anchor: str = "",
) -> bool:
    """True when this track is already represented in the batch.

    Mutates both sets, so it doubles as the "claim this track" step. Extracted
    because the station-pool path needs exactly the same dedup the live
    fan-out does — a cached pool must not reintroduce the duplicate-song
    problem the fan-out path already solved.

    Keyed by `identity.song_key`, which ACCENT-FOLDS. The previous key did not,
    so "Marília Mendonça - Infiel" and "Marilia Mendonca - Infiel" were two
    songs and a station played both — on the Brazilian catalogue, where the
    accented and unaccented upload of one track is the normal case. The comment
    below this function claimed the same-song problem was solved batch-wide; it
    was solved for ASCII.
    """
    if env.id in seen:
        return True
    # O ARTISTA, NUNCA O CANAL — e esta era a ÚNICA linha do módulo que lia
    # `subtitle` cru. `_spaced`, `admit`, `_artist_is_full`, `fame_tables` e
    # `_drop_unheard` todos já chamam `artist_of`; só a chave de deduplicação
    # ficou para trás. É a forma que este projeto mais paga: uma cópia
    # corrigida, a outra esquecida.
    #
    # MEDIDO na fila do fundador (`classic rock`, 23 faixas):
    #
    #   TheBeachBoys   + "The Beach Boys - Wouldn't It Be Nice"
    #                    -> thebeachboys|the beach boys wouldn t it be nice
    #   The Beach Boys + "Wouldn't It Be Nice"
    #                    -> the beach boys|wouldn t it be nice
    #
    # Duas chaves para a MESMA gravação, então as duas passavam: 3x Beatles,
    # 3x Eagles, 3x Beach Boys, 3x Steely Dan e 3x Doors na mesma fila.
    #
    # `artist_of` já resolve os dois para "The Beach Boys" (ele lê o prefixo do
    # título quando o subtitle é um canal), e o `clean_title` do lado direito
    # melhora junto: com o artista certo, "The Beach Boys - Wouldn't It Be
    # Nice" dobra para "wouldn t it be nice" e casa com o outro upload.
    key = identity.song_key(artist_of(env), env.title or "")
    if key and key in seen_song_keys:
        return True

    # ON AN ARTIST STATION, ALSO FOLD AGAINST THAT ARTIST.
    #
    # `song_key` is `artist|title`, and for a REUPLOAD the "artist" is the
    # uploader — so the official track and a fan's copy of it get different
    # keys and both play. Measured on a live Guns N' Roses station, three songs
    # played twice:
    #
    #     guns n roses|you could be mine       <- "Guns N' Roses - Topic"
    #     convar hun|guns n roses you could…   <- "convar HUN"
    #
    # Same recording; the artist sits in the CHANNEL on one side and in the
    # TITLE on the other. Folding both titles against the anchor collapses them.
    #
    # NOT title-only folding, which was measured and rejected: it merges
    # Adele's "Hello" with Lionel Richie's, the collision `song_key` exists to
    # prevent. Scoping it to the station's OWN artist is what makes it safe —
    # two songs sharing a title cannot both be by the artist being played.
    # ONLY FOR TRACKS THAT CLAIM THE ANCHOR ARTIST — on their channel, or with
    # their name in the title. Applying it to every track on the station merges
    # two DIFFERENT songs that share a name: on an Adele station, "Hello" by
    # Adele and "Hello" by Lionel Richie both fold to "hello" and one silently
    # vanishes. Measured; the first version of this did exactly that.
    anchor_key = ""
    if anchor and reivindica_o_artista(env, anchor):
        anchor_key = identity.clean_title(env.title or "", artist=anchor)
        if anchor_key and anchor_key in seen_song_keys:
            return True

    # ⚠️ O MESMO ATO COM DOIS CRÉDITOS, e só quando o TÍTULO já bate.
    #
    # `song_key` é `artista|título` como STRING, então `Los Ecos de Beto
    # Cuestas` e `Los Ecos` são duas chaves. Medido em `cumbia`: a mesma
    # gravação de "Paloma Ajena" ocupando DUAS das vinte vagas.
    #
    # ⚠️ E O ESCOPO É O QUE TORNA ISTO SEGURO. A dobra só acontece entre faixas
    # cujo título já é o mesmo — dois intérpretes DIFERENTES da mesma música
    # continuam passando, que é repertório legítimo e a razão de "Windows"
    # tocar por Chick Corea E por Joe Pass numa estação de jazz. Medido nos
    # três pares repetidos de `cumbia`, `identity.mesmo_ato` funde só o
    # primeiro:
    #
    #     Los Ecos de Beto Cuestas / Los Ecos          -> MESMO ato
    #     La Tropa Vallenata / La Tropa Colombiana     -> diferentes
    #     Grupo 5 / Américo                            -> diferentes
    #
    # Sem tabela de fama aqui: a fila é montada antes dela, e a prova por
    # tokens (`los ecos` ⊂ `los ecos de beto cuestas`) é a que sobra. Ver
    # `identity.mesmo_ato`, que documenta as duas provas e por que a segunda
    # não é uma regra de prefixo.
    if key:
        titulo = key.split("|", 1)[-1]
        ato = identity.artist_key(artist_of(env))
        for vista in seen_song_keys:
            outro, _, t_visto = vista.partition("|")
            if t_visto == titulo and identity.mesmo_ato(ato, outro):
                return True

    seen.add(env.id)
    if key:
        seen_song_keys.add(key)
    if anchor_key:
        seen_song_keys.add(anchor_key)
    return False


__all__ = ["e_duplicata", "reivindica_o_artista"]
