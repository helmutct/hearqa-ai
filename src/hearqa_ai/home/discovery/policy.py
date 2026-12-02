"""A POLÍTICA DA PLAYLIST: o que entra, em que proporção.

POR QUE ESTE MÓDULO EXISTE
==========================
Depois que "só famosas", "sempre 20" e "randomicidade" passaram a funcionar, a
pergunta seguinte do fundador foi a certa:

    "o que pode faltar é eu pedir pra alterar o que é retornado nas playlists em
     determinadas situações. ex: talvez eu decida que se o usuário pediu um
     artista e não música, pra focar no artista na playlist."

Essa mudança já era possível — mas exigia achar uma constante entre 3.788 linhas
de motor e conferir seus 3 ou 4 pontos de uso. As decisões de PRODUTO ficavam
misturadas com a mecânica que as aplica.

Aqui elas ficam juntas, e só elas. Mudar a proporção de uma playlist é editar um
número neste arquivo; nada no motor precisa ser lido para isso.

⚠️ O QUE NÃO ENTRA AQUI, e a distinção é o valor do módulo
==========================================================
Só entra o que responde **"que playlist o ouvinte deveria receber?"**. Fica de
fora tudo que responde "quanto isto custa?" ou "como isto é feito?":

    _MAX_SEED_SET = 4        FICA EM `radio.py`: é orçamento de COTA, não de
                             conteúdo. Cada semente é uma busca de 100 unidades
                             do balde de ~100/dia do produto inteiro. Trazê-la
                             para cá convidaria a "melhorar a playlist" subindo
                             um número que gasta o recurso mais escasso que
                             existe — a única coisa que não se compra.

    OVERSHOOT = 10           FICA EM `plan.py`: é a fórmula do gap
                             (`alvo = limit × OVERSHOOT`), derivada de quatro
                             taxas medidas, não uma preferência.

    _MIN_SERVEABLE, _MAX_POOL, os prazos de rede
                             mecânica: dizem quando o motor pode responder,
                             não que resposta é boa.

⚠️ E ESTES NÚMEROS SÃO MEDIDOS, não escolhidos. Cada um carrega abaixo o caso
real que o fixou. Mudar é legítimo — é para isso que estão aqui — mas o
comentário diz o que se perde na direção contrária, para que a mudança seja uma
decisão e não um palpite.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Quanto de uma estação de ARTISTA pertence ao artista que a nomeia.
#:
#: Metade: o bastante para que "uma estação do Queen" toque Queen, limitado o
#: bastante para que os vizinhos — que a tornam uma estação e não uma
#: discografia — tenham lugar.
#:
#: SUBIR aproxima da discografia; DESCER faz "toca Queen" responder com dois
#: Queen e dezoito parecidos. É a alavanca do exemplo do fundador: focar mais
#: no artista quando o pedido nomeia um artista é subir este número.
ANCHOR_SHARE = 0.5

#: O máximo de uma playlist que o catálogo bancado pode fornecer.
#:
#: O índice guarda só o artista da SEMENTE, então este é o teto de um artista
#: só. A 0.4, uma estação de 15 faixas tira no máximo 6 do índice e deixa 9
#: para os artistas parecidos. Medido: acima de ~0.5 a fila lê como
#: discografia, não como estação.
CATALOGUE_MAX_SHARE = 0.4

#: Quantas faixas de UM artista cabem num pool de GÊNERO.
#:
#: Medido nos 14 pools de gênero vivos em produção: **8 estavam dominados**,
#: com um artista respondendo por metade ou mais do pool inteiro. Este teto vale
#: só em gênero — um pool de ARTISTA deve ser concentrado, e os 8 pools de
#: artista medidos estão todos assim, corretamente.
#:
#: SEIS, e o número saiu da medição do custo, não de intuição: com 6, os pools
#: dominados encolhem muito (afrobeats 33 -> 9, anos 90 36 -> 10) e isso é
#: exatamente o certo, porque o que sai são repetições do mesmo artista. Um
#: pool magro NÃO serve pela metade — `radio` exige `len(fresh) >= limit` para
#: servir do cache, então um pool de 9 cai para a busca real e volta variado.
#: Com 4 o corte era desnecessariamente duro em pools já saudáveis
#: (funk carioca 46 -> 31), e com 10 metade dos dominados continuava dominado.
#:
#: ⚠️ E O TETO SÓ AGE NA ESCRITA porque o pool acumula lotes: cada refill chega
#: dentro do seu próprio limite e a união vira um artista só.
MAX_POR_ARTISTA_GENERO = 6

#: Abaixo disto a fila DEGRADA (completa com material pior, repete, pega do
#: índice sem veredito); daqui para cima ela entrega só o que é famoso e
#: distinto, mesmo que não chegue a `limit`.
#:
#: ⚠️ A REGRA INVERTEU, E ESTA CONSTANTE É A INVERSÃO. Até 2026-11-22 o
#: comprimento era inegociável e a qualidade cedia: "20 músicas famosas precisam
#: sempre ser retornadas". O fundador trocou os dois:
#:
#:     "em casos dificeis podemos retornar menos de 20 musicas (...) mas o que
#:      trazer precisa ser famoso e sem repeticao"
#:     "piso de 8 com trazer o que tem até 20"
#:
#: ⚠️ NÃO É NÚMERO-ALVO, e a distinção é o que separa isto da régua que esta
#: base rejeitou quatro vezes. Não há meta de 8: a fila entrega o que a cena
#: TEM. O 8 é só o ponto onde a degradação volta a ser permitida, porque abaixo
#: dele uma fila honesta é curta demais para ouvir.
#:
#: OITO, e o número é o que o banco entrega hoje, medido nas 5 cenas guardadas
#: — famosas E distintas (veredito `famosa`, gravação no topo do catálogo do
#: próprio artista, composições diferentes):
#:
#:     forró 11 · classic rock 8 · reggae 3 · maracatu 0 · fado 0
#:
#: ⚠️ E OS DOIS ZEROS SÃO FALTA DE JULGAMENTO, não de música: o pool de fado tem
#: 20 faixas com veredito ausente e nenhuma `famosa`/`funda`. "Zero porque
#: medimos e não há" e "zero porque não medimos" têm de ler diferente.
PISO_SERVIVEL = 8

#: De quantos artistas do topo de um gênero uma playlist pode ser construída.
#:
#: Largo de propósito: artistas-por-lote é o que limita quão variada uma estação
#: consegue ser, e a 4 um lote de 15 faixas dá ~4 por artista, que soa como
#: repetição. Alargar é grátis porque só artistas JÁ BANCADOS passam por este
#: número — a contagem de buscas frias é limitada em separado.
GENRE_ARTIST_WINDOW = 12

#: Até que POSIÇÃO da cena a rotação por ouvinte pode descer.
#:
#: ⚠️ A ROTAÇÃO ANDAVA PARA FORA DO CÂNONE. `window_start` dá a cada ouvinte uma
#: página diferente e os refis SOMAM a partir dela, então com 25 páginas de 12 o
#: alcance ia até o artista ~300 — e uma tag tem 13.557 nomes (`new wave`).
#:
#: Medido no relato do fundador ("não é nem perto de famoso"), a estação de
#: `new wave` dele leu as posições 81-94 da tag:
#:
#:     The Sound 82 · ABC 81 · Molchat Doma 84 · The Fixx 94     <- o que tocou
#:     a-ha 13 · Spandau 19 · Simple Minds 20 · Soft Cell 23     <- o que faltou
#:
#: A tag JÁ vem ordenada por popularidade DENTRO da cena. O defeito não era o
#: ranqueamento das faixas: era a seleção do ARTISTA andar além do topo.
#:
#: ⚠️ POR QUE 60, E POR QUE NÃO UMA FRAÇÃO. As tags vão de 1 artista (`catira`)
#: a 13.557 (`new wave`), então uma fração é dois erros: 25% de `new wave` ainda
#: é a posição 250, e qualquer fração de `catira` é o próprio catira. O cânone
#: de uma cena é uma QUANTIDADE, não uma proporção — medido em 8 cenas,
#: 33 de 35 artistas canônicos estão nos 60 primeiros (as 2 exceções não estão
#: na tag em posição nenhuma, então nenhum teto as alcança):
#:
#:     forró 5/5 · fado 5/5 · qawwali 4/4 · clássica 4/4 · raï 4/4 · enka 4/4
#:
#: ⚠️ E A VARIEDADE QUASE NÃO PAGA, que era o risco. A rotação existe para que
#: dois cliques difiram; medido em 200 pares de ouvintes, a chance de caírem na
#: MESMA janela vai de 6% (hoje, 25 janelas) para 18% (5 janelas) — enquanto o
#: alcance sai de 300 para 60. Com teto 96 seria 13%, mas 96 ainda inclui as
#: quatro bandas do relato. A variedade continua vindo de onde ela deve vir: do
#: sorteio dentro da banda e do rodízio por artista, não de descer a lista.
#:
#: Uma cena MENOR que isto não é afetada — `min(GENRE_ROTATION_DEPTH, len)` — e
#: uma tag fina continua protegida pelo `stride` de 1 em `_build_seed_set`.
GENRE_ROTATION_DEPTH = 60


@dataclass(frozen=True)
class Politica:
    """As proporções de UMA playlist.

    POR QUE UM OBJETO, e não só as constantes acima: para que a próxima
    pergunta do fundador — "e se o pedido for um artista, quero outra
    proporção" — seja uma política nova em vez de um `if` no motor.

    Hoje há uma só (`PADRAO`), e isso é deliberado: um segundo perfil deve
    nascer de um pedido real, não de especulação sobre qual seria útil. O ponto
    é que quando ele nascer, nada no motor precisa mudar de forma.
    """

    anchor_share: float = ANCHOR_SHARE
    catalogue_max_share: float = CATALOGUE_MAX_SHARE
    max_por_artista_genero: int = MAX_POR_ARTISTA_GENERO
    genre_artist_window: int = GENRE_ARTIST_WINDOW


#: A política de hoje, e a única. Ver `Politica` para por que não há outras.
PADRAO = Politica()


__all__ = [
    "ANCHOR_SHARE",
    "CATALOGUE_MAX_SHARE",
    "GENRE_ARTIST_WINDOW",
    "MAX_POR_ARTISTA_GENERO",
    "PISO_SERVIVEL",
    "PADRAO",
    "Politica",
]
