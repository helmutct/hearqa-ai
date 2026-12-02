"""Quanto deste pedido o banco já cobre, e o que falta.

A SUBTRAÇÃO QUE O `Target` TORNOU POSSÍVEL
==========================================
Enquanto a língua entre as duas pontas era uma string de busca, "quanto eu já
tenho deste pedido?" não tinha resposta — um cache ou tem a query gravada ou
não tem, e "não tem" não diz nada sobre o que falta.

Com alvos nomeados a pergunta vira aritmética: pede-se ao banco os alvos, ele
responde quais resolve, e o resto é o GAP. É esse número que a fórmula de
descoberta precisa e que hoje não existe em lugar nenhum.

Custo: um `BatchGet` por lote de 100 alvos, em paralelo. Zero unidades do
YouTube, milissegundos.

⚠️ `ratio` E `artists_covered` SÃO NÚMEROS DIFERENTES, e a distinção decide
================================================================================
Medido em `classic rock`: 13 artistas na primeira escuta, 5 na segunda. A causa
é que 8 dos 13 têm UMA ou duas músicas indexadas — a primeira escuta gasta a
única faixa de cada um.

Uma cobertura de 40% concentrada em 3 artistas fundos e uma de 40% espalhada em
20 rasos são a mesma fração e experiências opostas. Por isso os dois campos
existem: `ratio` diz quanto do pedido está no banco, `artists_covered` diz
quantos artistas DISTINTOS ele alcança, e é o segundo que prevê se a segunda
escuta ainda vai ser boa.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from hearqa_ai.home.discovery import song_store
from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantos alvos por `BatchGet`. É o teto do próprio `song_store.get_many`,
#: que corta silenciosamente acima disso — pedir mais numa chamada só perderia
#: o excedente sem avisar.
_POR_LOTE = 100


#: Os alvos cujo `rank` É a posição no catálogo do PRÓPRIO artista. Só neles a
#: comparação com `HITS_ATE` quer dizer "é um hit deste artista".
_RANK_E_DO_ARTISTA = ("tag",)


def _e_famoso(alvo: Target | None, ate: int) -> bool:
    """Este alvo é um HIT, pela escala que o `rank` dele realmente usa?

    ⚠️ DUAS ESCALAS NO MESMO CAMPO, E A CONDIÇÃO LIA AS DUAS COMO UMA. O
    `target.py` documenta `rank` como *"Posição na tabela do PRÓPRIO artista"*
    e avisa: *"Comparar `rank` entre artistas é um piso absoluto disfarçado"*.
    Mas `targets_da_cena` constrói `Target(..., rank=i, source="cena")` com `i`
    enumerando a lista DA CENA, e o próprio arquivo escreve o conflito: *"`rank`
    É A POSIÇÃO NA CENA, e não no artista. (...) quem lê `Target.rank` precisa
    saber de onde ele veio — é para isso que `source` existe"*.
    **A condição não lia `source`.**

    O que isso custava, medido nas cenas deste banco — alvos da cena que o
    banco não tem, contra o que a conta declarava faltar:

        forró          94 faltam -> a conta dizia  5   (89 descartados)
        classic rock   93 faltam -> a conta dizia  7   (86 descartados)
        fado          100 faltam -> a conta dizia 10   (90 descartados)
        maracatu       82 faltam -> a conta dizia  8   (74 descartados)
        reggae         93 faltam -> a conta dizia  8   (85 descartados)

    E a conta é o PISO de quantas buscas o plano compra, então a cena que mais
    precisa de busca é a que menos pedia.

    ⚠️ ISTO NÃO É RÉGUA — É O CONTRÁRIO. O conserto **remove** uma comparação
    de posições entre escalas diferentes, que é exatamente o piso absoluto
    disfarçado que `target.py` proíbe. Um alvo da cena que falta no banco conta
    como trabalho a fazer, sem nenhum número novo.

    ⚠️ E §4.20 MEDIU QUE ISTO NÃO MUDA O PLANO HOJE: `MAX_SEARCHES = 4` domina
    em 24 de 24 cenários. O que muda é o único caso que decide — zero contra
    não-zero: quando uma cena tiver os 10 primeiros guardados e faltar o resto,
    a conta dava **0** e `plan_for` declarava `index_rich`, desligando a busca
    com 90 músicas da cena ausentes.
    """
    if alvo is None:
        return False
    if alvo.source not in _RANK_E_DO_ARTISTA:
        # A posição não é no catálogo do artista: não há o que comparar com
        # `ate`, e o alvo vale pelo que é — um hit da cena que o pedido quer.
        return True
    return alvo.rank is not None and alvo.rank < ate


@dataclass(frozen=True, slots=True)
class Coverage:
    """O que o banco responde deste pedido, e o que falta."""

    #: Alvos que o índice já resolve, na ordem de fama em que foram pedidos.
    hits: list[Target] = field(default_factory=list)

    #: Alvos que faltam, também em ordem de fama. É a lista de trabalho da
    #: descoberta: cada um tem artista e título, então a busca sabe o que
    #: procurar em vez de tentar a sorte com o nome do gênero.
    missing: list[Target] = field(default_factory=list)

    @property
    def asked(self) -> int:
        return len(self.hits) + len(self.missing)

    #: Até que posição na tabela do artista um alvo conta como "os famosos".
    #:
    #: ⚠️ RELATIVO AO ARTISTA, e é por isso que é uma POSIÇÃO e não um número
    #: de ouvintes. Medido, não existe piso absoluto que sirva:
    #:
    #:     o #30 do Queen              576.476 ouvintes   (famoso)
    #:     o #30 de Amália Rodrigues     4.131 ouvintes   (fundo)
    #:
    #: Um piso de ouvintes apagaria Amália, Nusrat e 氷川きよし — cenas inteiras.
    #: A posição pergunta "está entre os hits DELE?", que é a mesma pergunta em
    #: qualquer mercado.
    #:
    #: DEZ porque é onde a curva de audiência já caiu para a cauda na maioria
    #: dos artistas: medido, a média é de 3,5 músicas acima de 500 mil ouvintes
    #: e 8 acima de 100 mil. Dez é folgado sobre isso e ainda deixa a cauda
    #: fora.
    HITS_ATE = 10

    @property
    def hits_famosos(self) -> int:
        """Quantos dos FAMOSOS deste pedido o banco tem.

        ⚠️ É ESTA A PERGUNTA QUE O PLANO PRECISA, e `ratio` não responde. Um
        banco com 200 faixas fundas e ZERO hits tem cobertura alta pela
        contagem e é inútil para o ouvinte — foi assim que `plan_for` declarava
        `index_rich` sobre um pool que não tinha nenhuma música conhecida.
        """
        return sum(1 for a in self.hits if _e_famoso(a, self.HITS_ATE))

    @property
    def faltam_famosos(self) -> int:
        """Quantos famosos deste pedido o banco NÃO tem — o trabalho real."""
        return sum(1 for a in self.missing if _e_famoso(a, self.HITS_ATE))

    @property
    def ratio(self) -> float:
        """Fração do pedido que o banco cobre. 0.0 quando não se perguntou
        nada — e não 1.0, que leria como "cobertura total"."""
        return len(self.hits) / self.asked if self.asked else 0.0

    @property
    def artists_covered(self) -> int:
        """Artistas DISTINTOS entre os hits. Ver o aviso no cabeçalho."""
        return len({t.key.artist_key for t in self.hits})


async def measure(targets: list[Target]) -> Coverage:
    """Pergunta ao banco quais destes alvos ele já tem.

    NUNCA LEVANTA: uma falha de armazenamento devolve "não tenho nada", que
    degrada para descobrir tudo — lento e correto, em vez de rápido e quebrado.
    """
    alvos = [t for t in targets if t]
    if not alvos:
        return Coverage()

    lotes = [alvos[i : i + _POR_LOTE] for i in range(0, len(alvos), _POR_LOTE)]

    async def _lote(parte: list[Target]) -> dict:
        try:
            return await song_store.get_many([t.key for t in parte])
        except Exception:
            return {}

    resultados = await asyncio.gather(*(_lote(p) for p in lotes))
    achados: dict[str, list] = {}
    for r in resultados:
        achados.update(r)

    hits = [t for t in alvos if achados.get(t.key.sk)]
    missing = [t for t in alvos if not achados.get(t.key.sk)]

    cov = Coverage(hits=hits, missing=missing)
    log.info(
        "coverage_measured",
        asked=cov.asked,
        hits=len(cov.hits),
        ratio=round(cov.ratio, 3),
        artists_covered=cov.artists_covered,
    )
    return cov


__all__ = ["Coverage", "measure"]
