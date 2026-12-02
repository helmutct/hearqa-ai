"""É música? UMA regra, três respostas — e a terceira é o que salva o catálogo.

O QUE ESTAVA ERRADO
===================
A mesma pergunta tinha três respostas diferentes no mesmo índice:

    colheita  (harvest.py)      exige categoryId == 10, senão PULA a faixa
    busca     (search.py)       grava `categoryId: None` sem perguntar nada
    karaokê   (party/router.py) nem coleta o campo

E `_MUSIC_CATEGORY = "10"` estava declarado DUAS vezes, em dois módulos — a
duplicação que faz duas regras divergirem sem ninguém perceber.

⚠️ POR QUE TRÊS RESPOSTAS, E NÃO UM BOOLEANO
============================================
"não é música" e "não sei" são fatos diferentes, e colapsá-los é destrutivo.
MEDIDO no índice vivo, se `categoryId` ausente fosse tratado como "não é
música":

    jazz          120 -> 84   (-30%)
    midnight oil   60 -> 40   (-33%)
    queen          55 -> 40   (-27%)

E o que se perderia NÃO é lixo — é Queen "We Are The Champions", Led Zeppelin
"Bron-Yr-Aur", Elis Regina "Folhas Secas". Amostradas 268 faixas servidas
vindas de linhas sem categoria: TODAS eram música de verdade, artista certo,
cena certa. Zero vídeos de não-música.

A ausência do campo nunca foi contaminação — era o `refresh_sweep` que só
procurava por IDADE e nunca via uma linha recente e incompleta. Um filtro que
tratasse ausência como culpa teria a forma exata do que este projeto já
registra como "a preference with the force of a ban": duas regras de exclusão
que secaram a estação por 30 dias.

⚠️ A LISTA DE EXCLUSÃO NÃO SUBSTITUI A EXIGÊNCIA, e vice-versa.
`_NON_MUSIC_CATEGORIES` lista 11 categorias proibidas, mas `24` (Entertainment)
e `22` (People & Blogs) não estão nela — que é onde vive DVD, clipe caseiro e
vídeo de canal. Então NÃO-música é um veredito forte (a categoria diz o que é),
e música é `== 10`; o resto é `NAO_SEI`, que é mantido e re-perguntado, jamais
descartado.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

#: A categoria "Music" do YouTube. A ÚNICA definição — estava duplicada em
#: `harvest.py` e `search.py`, e as duas podiam divergir em silêncio.
MUSIC_CATEGORY = "10"

#: Categorias que provam NÃO ser música. Uma lista de exclusão é fraca de
#: propósito: ela não cobre `24`/`22`, onde mora muito upload musical legítimo.
#: Por isso ela só produz o veredito NAO, nunca o SIM.
NAO_MUSICA = frozenset({
    "2",   # Autos & Vehicles
    "15",  # Pets & Animals
    "17",  # Sports
    "19",  # Travel & Events
    "20",  # Gaming
    "23",  # Comedy
    "25",  # News & Politics
    "26",  # Howto & Style
    "27",  # Education
    "28",  # Science & Technology
    "29",  # Nonprofits & Activism
})


class Veredito(Enum):
    """⚠️ TRÊS estados. `NAO_SEI` é uma resposta, não a ausência de uma."""

    MUSICA = "musica"
    NAO_MUSICA = "nao_musica"
    NAO_SEI = "nao_sei"


def da_categoria(category_id: Any) -> Veredito:
    """O veredito a partir do `categoryId` que `videos.list` devolveu.

    ⚠️ SEM CATEGORIA É `NAO_SEI`, JAMAIS `NAO_MUSICA`. O campo falta quando a
    cota estourou, quando o enrich não rodou, ou quando a linha é anterior ao
    backfill — nenhuma dessas coisas é evidência sobre o conteúdo. Foi tratar
    ausência como culpa que teria apagado 30% do pool de jazz.
    """
    if category_id is None or category_id == "":
        return Veredito.NAO_SEI
    cid = str(category_id)
    if cid == MUSIC_CATEGORY:
        return Veredito.MUSICA
    if cid in NAO_MUSICA:
        return Veredito.NAO_MUSICA
    # `24` (Entertainment), `22` (People & Blogs) e afins: a categoria não
    # decide. Muito clipe e DVD legítimo mora aqui, e muito vídeo que não é
    # música também — quem separa são as regras estruturais (`isLive`, duração)
    # e a atribuição, não a taxonomia.
    return Veredito.NAO_SEI


def pode_gravar(category_id: Any) -> bool:
    """Esta faixa pode entrar no índice?

    Só `NAO_MUSICA` barra. `NAO_SEI` entra e é revisitada pelo
    `refresh_sweep`, que agora enxerga linha incompleta — antes ela ficava
    parada para sempre, e eram 5.166 delas.
    """
    return da_categoria(category_id) is not Veredito.NAO_MUSICA


#: Abaixo disto é um Short / clipe, nunca uma música de verdade.
SHORT_MAX_SECONDS = 45

#: Acima disto é uma compilação / mix / álbum inteiro.
#:
#: ⚠️ QUARENTA E CINCO MINUTOS, E NÃO QUINZE — o número tem uma medição atrás.
#: Um teto de 15 min apagava 11 de 23 resultados de khyal hindustani, 7 de 25
#: de alapana carnático e 12 de 26 de qawwali, incluindo as gravações do
#: próprio Nusrat Fateh Ali Khan. A faixa de 15-45 min é quase toda lixo e o
#: clássico genuíno vai de 16 a 59 min: só o SENTIDO separa os dois, e quem
#: faz isso é `recording_judge`. Esta constante pega só o extremo.
LONG_MIN_SECONDS = 2700


def e_faixa_tocavel(*, is_live: Any, duration_seconds: Any) -> bool:
    """Isto é uma FAIXA, ou um vídeo que por acaso tem música dentro?

    Só sinais ESTRUTURAIS e agnósticos de idioma — nunca lista de palavras no
    título, que é anglocêntrica e um jogo infinito de gato e rato:

        `isLive`                    uma livestream 24/7 não é uma faixa
        duração < 45s               um Short / clipe
        duração > 45min             uma compilação / mix / álbum inteiro

    ⚠️ MORA EM L0 PORQUE OS DOIS LADOS PRECISAM DELA. Nasceu em `search` (L1)
    e `station_pool` (L0) passou a precisar da MESMA resposta para não gravar
    vídeo de compilação num pool que é permanente e compartilhado. É a mesma
    história de `version_kind`, `fame.tables_for` e `policy` — um helper sem
    dependências para cima pertence embaixo, onde os dois chamadores alcançam.

    ⚠️ DEGRADA ABERTO. Sem `duration_seconds` (a enriquecimento não rodou, ou
    a cota acabou) só a guarda de `isLive` vale — e é o certo: tratar campo
    ausente como culpa é a forma exata do que este projeto já registra como
    "a preference with the force of a ban".
    """
    if is_live:
        return False
    dur = duration_seconds
    if isinstance(dur, (int, float)) and dur > 0 and (
        dur < SHORT_MAX_SECONDS or dur > LONG_MIN_SECONDS
    ):
        return False
    return True


__all__ = [
    "LONG_MIN_SECONDS",
    "MUSIC_CATEGORY",
    "NAO_MUSICA",
    "SHORT_MAX_SECONDS",
    "Veredito",
    "da_categoria",
    "e_faixa_tocavel",
    "pode_gravar",
]
