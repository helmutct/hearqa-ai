"""Converte o GAP em sementes de busca nomeadas.

O QUE ISTO CONSERTA, e a medição é o argumento inteiro
======================================================
A busca da estação pergunta pelo NOME DO ARTISTA — `find_all("Jorge Ben")` — e
aceita os ~25 resultados que vierem. O índice cresce largo e raso, e o filtro
de fama depois joga fora o que não é canônico. Medido ao vivo, o que sobra:

    genero          linhas no indice   servivel apos o filtro   artistas com ZERO
    classic rock          110                   38                    0/12
    samba                 143                   39                    0/12
    forro                 114                   26                    6/12
    jazz                   47                   18                    7/12

Dois terços do índice são descartados — CORRETAMENTE, `_catalogue_share` está
certo. Jorge Ben tem 18 linhas e o filtro devolve UMA (`Taj Mahal`), porque as
outras 17 são a ordem alfabética crua do DynamoDB: `Adelita`, `ALELUIA`,
`AMOR DE CARNAVAL`. Nenhuma reordenação conserta 17 linhas erradas.

Então o problema nunca foi ordenar melhor; é COMPRAR a coisa certa. E a coisa
certa tem nome: `coverage.missing` já diz `Jorge Ben - Mas, Que Nada!`, não
"mais Jorge Ben".

    find_all("Jorge Ben")                 25 resultados, ~1 canonica
    find_all("Jorge Ben Mas, Que Nada!")  o alvo, e o resto e bonus

Mesma unidade de cota das 100 diárias, resultado dirigido em vez de sorteado.

⚠️ POR QUE ISTO NÃO É UMA LISTA DE MÚSICAS FAMOSAS
==================================================
Nada aqui sabe o que é famoso. Os alvos vêm de `targets_for`, que pergunta ao
Last.fm os hits DO PRÓPRIO artista — a mesma abstenção que protege forró, enka
e fado continua valendo: artista sem tabela não gera alvo e é servido pelo
caminho de sempre. Nenhum gênero, artista, idioma ou país aparece neste
arquivo, e a catraca anti-overfit verifica isso.

O TETO É O DA COTA, e ele já existe
===================================
`_MAX_SEED_SET` limita quantas buscas uma requisição pode fazer. Este módulo
não o afrouxa: ele decide QUAIS sementes ocupam as vagas que já havia, e a
decisão é "as que faltam, mais famosas primeiro" em vez de "o nome do artista".
"""

from __future__ import annotations

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Até que posição na tabela do artista vale gastar uma busca.
#:
#: ⚠️ O MESMO NÚMERO DE `coverage.HITS_ATE`, e de propósito: as duas peças
#: respondem à mesma pergunta ("isto é um hit dele?") e divergir faria o plano
#: mandar comprar o que este módulo recusa. Se um mudar, o outro muda junto.
#:
#: DEZ porque é onde a curva de audiência cai para a cauda na maioria dos
#: artistas — medido, a média é de 3,5 músicas acima de 500 mil ouvintes e 8
#: acima de 100 mil.
_RANK_QUE_VALE_COMPRAR = 10

#: Quantos ouvintes uma MÚSICA precisa ter para valer uma das 100 buscas do dia.
#:
#: ⚠️ BAIXO DE PROPÓSITO, e não é frouxidão. Um piso alto é um filtro de idioma
#: disfarçado: Nusrat "Mustt Mustt" tem 14.700 ouvintes e é famosa, Amália
#: "Uma Casa Portuguesa" 30.239, 氷川きよし 1.724. O piso existe só para
#: recusar a cauda óbvia — "AC/DC - Ain't No Fun" (10.346) fica no limite, e é
#: por isso que a decisão principal é a ORDEM, não o corte.
_OUVINTES_QUE_VALEM_COMPRAR = 5_000

#: Quantas músicas um pedido precisa ter para estar respondido.
#:
#: ⚠️ VINTE, QUE É A FILA — e não um número de estoque. A fonte devolve a cena
#: ordenada, então as 20 primeiras SÃO a resposta daquele pedido: as mais
#: conhecidas que ela tem. Da 21 em diante é cauda, por construção.
#:
#: Isto não é um teto de cobertura: o banco continua crescendo em direção aos
#: 200 (ver `plan.OVERSHOOT`), e quem já tem os 20 aprofunda. É a ORDEM em que
#: a busca escassa é gasta.
_MUSICAS_QUE_RESPONDEM = 20


def _entre_os_primeiros(a: Target) -> bool:
    """Este alvo está entre as músicas que RESPONDEM o pedido?

    ⚠️ SÓ VALE PARA ALVO DE CENA. Num alvo de ARTISTA o `rank` é a posição no
    catálogo dele, e "as 20 primeiras do Queen" não é a resposta de um pedido
    por uma cena — é o catálogo de um intérprete. Aquele caminho já tem o seu
    limiar em `_RANK_QUE_VALE_COMPRAR`.

    ⚠️ ABSTENÇÃO NÃO É CAUDA. `rank is None` significa "a fonte não ordenou
    isto", e tratá-lo como fundo empurraria para o fim toda cena que o Last.fm
    mal cataloga — exatamente as que mais precisam de busca.
    """
    if a.source != "cena":
        return True
    return a.rank is None or a.rank < _MUSICAS_QUE_RESPONDEM


#: Até que posição NA CENA vale gastar uma busca.
#:
#: ⚠️ OUTRA ESCALA, e por isso outro número. `_RANK_QUE_VALE_COMPRAR` mede a
#: posição no catálogo de um intérprete, onde a 11ª faixa já é cauda. A posição
#: na CENA é o que a fonte devolve ordenado — as 200 primeiras de `enka` são o
#: cânone dela, não a cauda de ninguém.
#:
#: DUZENTAS porque é o que `tag_top_tracks` devolve por cena, e o corte real
#: quem faz é a cobertura: só se compra o que o banco ainda não tem.
_RANK_DA_CENA_QUE_VALE_COMPRAR = 200


def seeds_from_gap(
    missing: list[Target],
    *,
    limit: int,
    per_artist: int = 1,
    audiencia: dict[tuple[str, str], int] | None = None,
    da_cena: set[str] | None = None,
) -> list[str]:
    """As buscas que valem a pena, a partir do que o banco não cobre.

    UM ALVO POR INTÉRPRETE por padrão, e isso não é economia — é variedade
    numa estação de CENA. Os alvos chegam em ordem de fama dentro de cada
    intérprete, então pegar os primeiros de um só gastaria as vagas todas
    aprofundando quem já está no lote.

    ⚠️ MAS UM PEDIDO POR UM NOME É O CASO OPOSTO, e o padrão o destrói. Quem
    pede "queen" quer as músicas do Queen; rodar entre intérpretes gasta três
    das quatro vagas em vizinhos e projetos paralelos. MEDIDO, o gap comprava:

        "Roger Taylor Happiness", "Freddie Mercury Barcelona"

    para uma estação do Queen, enquanto 134 músicas do próprio Queen faltavam
    no banco. Nesse caso o chamador passa `per_artist` alto — ver
    `radio._seeds_do_gap`, que sabe se houve cena.

    Pura: sem I/O, sem rede. A decisão inteira é testável sem cota.
    """
    if limit <= 0:
        return []

    # ⚠️ MAIS FAMOSAS PRIMEIRO, e o docstring acima já prometia isso — o código
    # não cumpria. `missing` chega agrupado por ARTISTA (todos os alvos do
    # primeiro, depois do segundo), então percorrê-lo na ordem pega o primeiro
    # que falta de cada um, seja ele o rank 2 ou o rank 25.
    #
    # E O QUE FALTA É, POR CONSTRUÇÃO, O MENOS FAMOSO: o banco adquire os hits
    # primeiro, então a lista de faltantes é a cauda. Medido em `rock anos 80`:
    #
    #     o banco TEM    49 alvos, rank mediano  6
    #     o gap BUSCAVA 113 alvos, rank mediano 19
    #
    #     comprava: "Bon Jovi Have a Nice Day", "Def Leppard Animal",
    #               "Guns N' Roses Yesterdays"
    #
    # A cota escassa — 100 buscas por dia no produto INTEIRO — era gasta
    # comprando exatamente as músicas que ninguém pediu, e o pool afundava a
    # cada refil.
    #
    # ⚠️ ORDENAÇÃO ESTÁVEL, e ela preserva a variedade que a rotação abaixo
    # garante: com o mesmo rank, a ordem original (agrupada por artista) fica
    # intacta, então o rodízio continua levando UM de cada antes de aprofundar.
    #
    # ⚠️ E `rank` PODE SER None — um alvo sem posição conhecida não é "o pior",
    # é "não sei". Ele vai para o fim, onde só é comprado se sobrar vaga: é a
    # mesma abstenção que protege artista sem tabela no Last.fm.
    # ⚠️ A AUDIÊNCIA DA MÚSICA MANDA, e `rank` só decide onde ela falta.
    #
    # `rank` mistura DUAS ESCALAS incompatíveis: para um alvo de artista é a
    # posição no catálogo dele, para um alvo de cena é a posição na cena. O
    # `rank=0` de um artista pequeno empata com o `rank=0` da cena inteira, e a
    # cota escassa vai para o empate errado. MEDIDO numa estação de `jazz`, as
    # 15 primeiras buscas compravam 12 alvos de catálogo — "MUTT" do Leon
    # Thomas, "Holly Jolly Christmas" do Michael Bublé — contra 3 do que a cena
    # reconhece. Ordenando por ouvintes da MÚSICA: "Back to Black", "What a
    # Wonderful World", "Hit the Road Jack", e 10 dos 15 vêm da cena.
    #
    # Ouvintes é uma medida da MÚSICA e comparável entre artistas, que é
    # exatamente o que `rank` não é.
    _SEM_RANK = 10**6
    ouvintes = audiencia or {}

    # ⚠️ A CENA CONFIRMA ANTES DA AUDIÊNCIA, e sem ela ordenar por ouvintes
    # AMPLIFICA o intruso: quanto mais famoso quem foi marcado por engano,
    # mais alto ele sobe. MEDIDO em `forro`, o topo por audiência era Milton
    # Nascimento, Marina Sena, Ney Matogrosso e Lady Gaga — nenhum deles tem
    # `forro` nas próprias tags. Com a confirmação: Alceu Valença, Falamansa,
    # Desejo de Menina.
    #
    # ⚠️ E É ORDEM, NUNCA CORTE. Em `qawwali` a confirmação não alcança
    # Sukhwinder Singh nem Saeen Zahoor, que são legítimos — descartá-los
    # apagaria a cauda de toda cena pouco catalogada. Eles vêm depois, não
    # ficam de fora.
    confirmados = {identity.artist_key(n) for n in (da_cena or set())}

    def _ordem(a: Target) -> tuple[int, int, int, int]:
        k = a.key
        medida = ouvintes.get((k.artist_key, k.title_key)) if k else None
        cena_ok = 0 if (not confirmados or (k and k.artist_key in confirmados)) else 1
        # ⚠️ O QUE RESPONDE O PEDIDO VEM ANTES DA AUDIÊNCIA, e esta chave é a
        # primeira de todas. A fonte devolve a cena ORDENADA: as 20 primeiras
        # são a resposta daquele pedido e o resto é cauda, por construção.
        #
        # Sem isto a audiência INVERTIA a compra — MEDIDO, com ouvintes
        # medidos nos alvos de rank 150 e 199, a busca comprava os dois ANTES
        # dos de rank 0 e 3. É a armadilha que este projeto já registra em
        # todo lugar: ouvintes medem a penetração do Last.fm num mercado, não
        # o quanto a música é conhecida. "Evidências" tem 1.709 e "Funiculì
        # Funiculà" tem 15.
        #
        # MEDIDO, onde estão os tocáveis do índice: `classic rock` tem 18 dos
        # 20 primeiros e 133 do top 200; `cumbia` 5 e 13; `enka` 1 e 3. Onde
        # os 20 primeiros já respondem, os outros são cauda; onde não
        # respondem, o top 200 não salva. E `search.list` são 100 chamadas por
        # dia no produto inteiro — fechar os 20 de 12 pedidos custaria 166.
        #
        # ⚠️ ORDENA, NUNCA CORTA: a cauda continua comprável logo abaixo, e o
        # banco cresce devagar rumo aos 200 em buscas orgânicas.
        responde = 0 if _entre_os_primeiros(a) else 1
        if medida:
            # Mais ouvida primeiro, dentro do grupo que a cena confirma.
            return (cena_ok, responde, 0, -medida)
        # ⚠️ SEM MEDIDA NÃO É "PIOR", É "NÃO SEI" — e o `rank` continua sendo a
        # melhor evidência que resta. Rebaixar a abstenção para o fim absoluto
        # apagaria as cenas que o Last.fm mal cataloga, que é o filtro que este
        # produto já pagou para aprender a não fazer.
        return (cena_ok, responde, 1, a.rank if a.rank is not None else _SEM_RANK)

    missing = sorted((a for a in missing if a), key=_ordem)

    # ⚠️ E A CAUDA NÃO SE COMPRA, que é a diferença entre um pool que melhora
    # e um que afunda.
    #
    # Ordenar não bastou, e a medição diz por quê: quando o banco já tem os
    # hits de uma janela, **só sobra cauda para comprar**. Medido em
    # `rock anos 80`, os seis primeiros faltantes eram:
    #
    #     rank=17  Bon Jovi - Misunderstood                8,6% da #1 dele
    #     rank=18  Bon Jovi - Someday I'll Be Saturday…    8,4%
    #     rank=19  Bon Jovi - This Ain't A Love Song       7,8%
    #
    # E o plano manda comprar, porque conta FAIXAS: 33 no pool contra um alvo
    # de 200 lê como "topping_up". Então a cota escassa comprava a cauda, ela
    # entrava no pool, e a estação piorava a cada refil — 4, 13 e 4 músicas
    # conhecidas em três voltas seguidas.
    #
    # ⚠️ NÃO É ESCASSEZ: a cena tem **134 músicas conhecidas** disponíveis
    # (medido em 12 artistas, 315 alvos). O que falta é a janela RODAR para
    # outros artistas em vez de aprofundar os cinco atuais — e recusar a cauda
    # é o que força isso, porque uma janela sem hit a comprar devolve lista
    # vazia e a rotação avança.
    #
    # ⚠️ ABSTENÇÃO PASSA: um alvo sem rank não é "cauda", é "não sei" — e
    # bloqueá-lo apagaria toda cena que o Last.fm mal cataloga.
    # ⚠️ E A CAUDA SÓ SE RECUSA POR EVIDÊNCIA DA MÚSICA quando ela existe.
    # Um alvo COM audiência medida é julgado por ela; sem audiência, o `rank`
    # ainda é o que se tem, e a abstenção (`rank is None`) sempre passa.
    antes_do_corte = missing

    def _vale_comprar(a: Target) -> bool:
        k = a.key
        medida = ouvintes.get((k.artist_key, k.title_key)) if k else None
        if medida is not None:
            return medida >= _OUVINTES_QUE_VALEM_COMPRAR
        # ⚠️ DUAS ESCALAS, DOIS LIMIARES. `rank` num alvo de ARTISTA é a
        # posição no catálogo dele (0-30); num alvo de CENA é a posição na
        # cena (0-199). Medir as duas com o mesmo número recusa o cânone:
        # MEDIDO em `enka`, 99 alvos de cena faltavam e só 9 passavam, e o
        # banco ficou com 1 das 100 primeiras.
        teto = (
            _RANK_DA_CENA_QUE_VALE_COMPRAR if a.source == "cena"
            else _RANK_QUE_VALE_COMPRAR
        )
        return a.rank is None or a.rank < teto

    missing = [a for a in missing if _vale_comprar(a)]
    if not missing:
        # NADA A COMPRAR NESTA JANELA, e devolver vazio é a resposta certa: a
        # requisição não gasta busca, e a rotação leva a próxima a outros
        # artistas. Comprar cauda "porque sobrou vaga" é o defeito.
        log.info("named_seeds_so_cauda", faltantes=len(antes_do_corte))
        return []

    por_artista: dict[str, int] = {}
    saida: list[str] = []
    # DUAS PASSADAS, e a segunda só corre se sobrar vaga. A primeira leva UM de
    # cada artista (variedade); a segunda aprofunda os mesmos artistas até
    # `per_artist`, o que só acontece quando há menos artistas que vagas.
    for rodada in range(max(1, per_artist)):
        for alvo in missing:
            if len(saida) >= limit:
                return saida
            if not alvo:
                continue
            chave = alvo.key.artist_key
            if por_artista.get(chave, 0) > rodada:
                continue
            consulta = alvo.query
            if not consulta or consulta in saida:
                continue
            por_artista[chave] = por_artista.get(chave, 0) + 1
            saida.append(consulta)
    return saida


__all__ = ["seeds_from_gap"]
