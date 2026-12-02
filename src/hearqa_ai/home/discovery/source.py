"""O que uma FONTE de faixas devolve, e por que ela devolve em vez de mutar.

O PROBLEMA QUE ISTO RESOLVE
===========================
As seis fontes de `radio.py` tinham assinaturas incompatíveis e nenhuma
devolvia nada — todas mutavam um `_Batch` compartilhado:

    _from_catalogue(b)
    _from_banked_neighbours(b)
    _from_banked_names(b, nomes, *, budget_s)
    _from_fanout(b, lang, *, interactive)
    o pool em cache            86 linhas INLINE dentro de `build_radio_batch`
    _refresh_station_pool(...)  7 parâmetros, sem `_Batch` nenhum

E o que cada uma toca do lote não estava em lugar nenhum que se pudesse ler:
só o fan-out escrevia `shareable` e `harvest_channels`; só catálogo e nomes
marcavam `prevetted`. Isso era convenção, não contrato — e uma convenção não
verificada é o que permite a próxima fonte esquecer metade.

A CONSEQUÊNCIA MEDIDA, e ela não é teórica
==========================================
Sob `no_spend=True` — o caminho do `/play` — o fan-out não roda, e como ele é
o único que preenche os dois campos, o lote saía assim:

    SHAREABLE (o que vira pool): 0 faixas
    HARVEST agendado:            0 canais

Ou seja: **a contribuição estava acoplada à busca paga**. Um caminho que
respondia de graça também parava de fazer o produto melhorar. O próprio
`radio.py` já registrava o sintoma num comentário ("hoje isto é um no-op") sem
poder consertá-lo, porque não havia onde outra fonte declarar que contribui.

`Yield` torna isso explícito: toda fonte PODE contribuir, e o que ela
contribuiu está no valor de retorno em vez de num efeito colateral.

⚠️ PODER CONTRIBUIR NÃO É DEVER CONTRIBUIR, e a distinção tem uma medição
atrás. `radio._from_catalogue` documenta que linhas do índice **não** podem ir
para o pool cross-user: uma versão anterior fez isso e deixou
`s1|elvis presley|us|` com 39 faixas de UM artista, que todo ouvinte seguinte
lia em vez de buscar de verdade. Então `channels` (colher é barato e sempre
bom) e `shareable` (o pool é compartilhado e sem TTL) são campos SEPARADOS de
propósito — uma fonte pode preencher um sem preencher o outro.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hearqa_ai.home.schemas import MediaEnvelope


@dataclass(slots=True)
class Yield:
    """O que uma fonte produziu, e o que ela oferece ao resto do produto.

    `tracks` é a resposta desta requisição. Os outros três são contribuição:
    o que a fonte descobriu de passagem e que faz a PRÓXIMA requisição ser
    melhor ou mais barata.
    """

    #: QUEM produziu isto. Um nome curto e estável (`"catalogo"`, `"indice"`,
    #: `"vizinhos"`, `"fanout"`), e não o nome da função — o nome da função
    #: muda numa refatoração e levaria junto o histórico do log.
    #:
    #: ⚠️ SEM ISTO, UMA FAIXA NA FILA NÃO SABE DE ONDE VEIO, e essa é a primeira
    #: pergunta de toda investigação: uma estação ruim porque a busca trouxe
    #: lixo e uma estação ruim porque o índice está pobre têm consertos opostos,
    #: e as duas chegam como "a fila está ruim".
    fonte: str = ""

    #: As faixas, na ordem em que a fonte as considera boas. Quem chama ainda
    #: julga, ordena e rotaciona — uma fonte propõe, nunca decide.
    tracks: list[MediaEnvelope] = field(default_factory=list)

    #: Ids que já foram julgados na ESCRITA e não precisam do modelo de novo.
    #: Uma linha do índice carrega o veredicto do juiz; uma faixa recém-buscada
    #: não. Sem isto o lote pagaria uma chamada de modelo por faixa que já
    #: tinha sido examinada quando foi gravada.
    prevetted: set[str] = field(default_factory=set)

    #: Faixas que podem entrar no pool CROSS-USER da estação.
    #:
    #: ⚠️ Deliberadamente separado de `tracks`: nem tudo que serve a este
    #: ouvinte serve a todos. Ver o aviso no cabeçalho — o pool não tem TTL,
    #: então uma linha ruim aqui é permanente para todo mundo.
    shareable: list[MediaEnvelope] = field(default_factory=list)

    #: `titulo do canal -> videoId`, para colher depois de servir.
    #:
    #: Colher é 100x mais barato que buscar (2 unidades por até 50 faixas,
    #: contra ~100 por ~25 resultados mistos) e sai de outro balde de cota —
    #: `playlistItems`/`videos` tem 10.000/dia enquanto `search.list` tem 100
    #: CHAMADAS. Por isso este campo não tem contraindicação: um canal a mais
    #: colhido é catálogo que a próxima requisição não precisa comprar.
    channels: dict[str, str] = field(default_factory=dict)

    def merge(self, outro: Yield) -> None:
        """Absorve outra colheita. As faixas ficam na ordem de chegada.

        A ORDEM IMPORTA e por isso não é `set` nem `sorted`: as fontes correm
        da mais barata para a mais cara, e quem chegou primeiro chegou porque
        custou menos. O ranqueador reordena depois por qualidade; aqui a ordem
        é a do custo.
        """
        # ⚠️ A FONTE NÃO SE FUNDE. Um `Yield` somado veio de várias, e mentir
        # "veio de X" é pior que não dizer nada — a procedência de cada faixa
        # vive no funil (`Funil.veio_de`), que é por FAIXA e não por lote.
        self.tracks.extend(outro.tracks)
        self.prevetted |= outro.prevetted
        self.shareable.extend(outro.shareable)
        self.channels.update(outro.channels)


__all__ = ["Yield"]
