"""Um ALVO: uma música nomeada que o pedido do usuário quer.

A LÍNGUA COMUM ENTRE O CACHE E A DESCOBERTA
===========================================
Hoje as duas pontas falam idiomas diferentes e por isso não conseguem se
ajudar:

    o banco     é indexado por `(artist_key, title_key)` — literalmente `song_key.sk`
    a descoberta recebe uma STRING de busca — `find_all("classic rock")`

Um cache não consegue "quase" responder a uma string. Ou ele tem aquela query
gravada ou não tem, e "não tem" não diz nada sobre o que falta. Por isso o
código só sabia perguntar "tenho este artista?" e nunca "quanto deste pedido eu
já cubro?".

Com um alvo NOMEADO as duas pontas passam a falar a mesma coisa: o banco
responde quais alvos já resolve, e o que falta vira uma SUBTRAÇÃO em vez de um
palpite. É essa subtração que a fórmula do gap precisa e que hoje não existe.

E as duas pontas já sabiam falar — o Last.fm devolve pares `(artista, título)`
de graça, e o índice é chaveado por exatamente isso. Traduzíamos os dois para
uma string de busca e perdíamos a informação no caminho. `Target` é só parar de
traduzir.

⚠️ `rank` É INTRA-ARTISTA, SEMPRE
=================================
A posição é dentro da tabela do PRÓPRIO artista, nunca entre artistas. Amália
Rodrigues no posto 0 vale tanto quanto Queen no posto 0.

Comparar `rank` entre artistas é um piso absoluto disfarçado, e um piso
absoluto apaga música não anglófona: rejeita Amália (30.208 ouvintes) e aceita
`Dildo` (8.362).
"""

from __future__ import annotations

from dataclasses import dataclass

from hearqa_ai.home.discovery import song_key
from hearqa_ai.home.discovery.song_key import SongKey


@dataclass(frozen=True, slots=True)
class Target:
    """Uma música que o pedido quer, nomeada o suficiente para virar chave."""

    #: O artista, na grafia que a fonte usou. `song_key.parts` dobra depois.
    artist: str

    #: O título nu — "Bohemian Rhapsody", não "Queen - Bohemian Rhapsody".
    title: str

    #: Posição na tabela do PRÓPRIO artista. Ver o aviso no cabeçalho.
    rank: int

    #: De onde este alvo veio. Não é decoração: é como se mede DEPOIS se a
    #: variedade veio da tag, do modelo ou da vizinhança — sem isso, uma queda
    #: de qualidade não tem como ser atribuída a um degrau da escada.
    source: str

    @property
    def key(self) -> SongKey:
        """A chave que este alvo teria no índice.

        É a mesma função que a ESCRITA usa (`song_key.parts`), e tem de ser:
        uma chave derivada por outro caminho não casaria com a linha gravada, e
        a cobertura mediria zero para músicas que temos.
        """
        return song_key.parts(self.artist, self.title)

    @property
    def query(self) -> str:
        """A busca que encontraria este alvo, se o banco não tiver.

        "Queen Bohemian Rhapsody" e não "classic rock": uma busca por gênero
        devolve livestreams e compilações, uma por música devolve a música.

        ⚠️ MAS SEM REPETIR O TÍTULO, e esta guarda é por COTA. MEDIDO em
        `forro` (2026-11-01), a única busca que o gap produziu foi:

            "Falamansa Xote dos Milagres FalaMansa Xote dos milagres"

        `build_seed_set` devolve sementes COMPOSTAS ("Artista Música"), o que é
        certo — é o que faz a busca achar a música. Mas `targets_for` recebe
        essa lista como se fosse de ARTISTAS, e `artist.getTopTracks` **nunca se
        abstém**: dado um nome que não é artista, ele improvisa. A memória do
        projeto registra o mesmo mecanismo custando 15 buscas por execução numa
        varredura (`convar hun` → "Daft Punk - Get Lucky (Official Video)").

        Então a consulta gasta uma das 100 chamadas/dia do produto inteiro
        procurando uma string que ninguém escreveu num título.

        ⚠️ É UMA COMPARAÇÃO DE STRINGS, nunca uma lista de nomes: vale igual
        para `qawwali`, `enka` e 石川さゆり. E só remove quando o artista JÁ
        contém o título — um alvo bem formado ("Falamansa" + "Xote dos
        Milagres") segue concatenando, que é o comportamento correto.
        """
        artista = (self.artist or "").strip()
        titulo = (self.title or "").strip()
        if titulo and titulo.casefold() in artista.casefold():
            # O artista já carrega o título: a semente composta veio inteira
            # no campo errado. Buscar o artista sozinho é a consulta honesta.
            return artista
        return f"{artista} {titulo}".strip()

    def __bool__(self) -> bool:
        """Falso quando não há música aqui.

        Segue `SongKey.__bool__` de propósito: um título que dobra para vazio
        (pontuação, o nome do artista sozinho) não produz chave, e um alvo sem
        chave não pode ser nem medido no banco nem procurado fora dele.
        """
        return bool(self.key)


def dedupe(targets: list[Target]) -> list[Target]:
    """Remove alvos repetidos, PRESERVANDO a ordem de chegada.

    A ordem é a da fama dentro de cada artista, e o primeiro a chegar é o mais
    conhecido — então quem sobrevive à dobra é o melhor, não um qualquer.

    Dobra pela CHAVE, não pelos campos: dois artistas podem escrever o mesmo
    título de formas diferentes ("Cuida Bem Dela" e "Cuida bem dela") e são a
    mesma música. É a mesma dobra que decide se o banco tem a linha.
    """
    vistos: set[str] = set()
    out: list[Target] = []
    for t in targets:
        if not t:
            continue
        sk = t.key.sk
        if sk in vistos:
            continue
        vistos.add(sk)
        out.append(t)
    return out


def by_artist(targets: list[Target]) -> dict[str, list[Target]]:
    """Agrupa por artista dobrado, mantendo a ordem de fama dentro de cada um.

    Serve a duas coisas que a fila precisa: intercalar entre artistas (para uma
    estação não virar discografia) e saber quantos artistas DISTINTOS o pedido
    alcança — que é diferente de quantas faixas, e é o número que separa "20
    faixas de 3 artistas" de "20 faixas de 13".
    """
    grupos: dict[str, list[Target]] = {}
    for t in targets:
        if not t:
            continue
        grupos.setdefault(t.key.artist_key, []).append(t)
    return grupos


__all__ = ["Target", "by_artist", "dedupe"]
