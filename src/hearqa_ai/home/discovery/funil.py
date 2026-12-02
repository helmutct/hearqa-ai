"""O FUNIL: onde cada faixa se perdeu, e por quê.

O PROBLEMA QUE ISTO RESOLVE
===========================
O caminho de busca tem 9.116 linhas e **126 pontos onde uma faixa pode ser
descartada**. Os 58 eventos de log que ele emite são todos CONTADORES POR
ESTÁGIO: o evento terminal em produção diz

    radio_batch_built  pool=0  returned=0

— que a fila veio vazia, nunca **por quê**. Diagnosticar uma estação ruim
exigia escrever um script descartável por pergunta; numa única sessão foram
oito perguntas e ~20 scripts:

    quantos canonicos da tag estao no INDICE? no POOL?
    quantas faixas o pool tem por artista?
    que fracao do pool o ranqueador consegue julgar?
    quanto cada filtro do `save` descarta?
    quantas vagas do rodizio sao credito duplicado?

Todas são consultas fixas sobre o mesmo pipeline. Nenhuma tinha ferramenta.

O QUE O FUNIL É, E O QUE ELE NÃO É
==================================
Ele **não decide nada**. Acumula durante a requisição e sai como UM evento no
fim — a mesma forma de `shared/telemetry.AICallTelemetry`, que emite
`ai_call_complete` no `__aexit__`.

⚠️ **E ELE NÃO PODE MUDAR O QUE O OUVINTE RECEBE.** Um instrumento que altera o
que mede é pior que nenhum: toda anotação é aditiva, nenhum degrau filtra, e um
funil ausente (`None`) tem de deixar todo chamador funcionar igual. É por isso
que a API é tolerante a `None` em vez de exigir um objeto.

POR QUE L0, E POR QUE NÃO IMPORTA NADA DO PIPELINE
==================================================
`station_pool` (L0) e `radio` (L2) precisam ANOTAR no mesmo funil. Uma peça
lida pelos dois tem de ser da camada mais baixa — a mesma razão que pôs
`policy.py` em L0 (ver `docs/decisoes-medidas.md` §9). Como ele não
importa nada, isso é grátis.

O CUSTO, MEDIDO
===============
234 montagens de estação por semana em produção. Um rastro de ~6 KB por
montagem custa **1,4 MB/semana** — rastrear 100% cabe folgado, e por isso a
amostragem nasce com padrão 1.0 em vez de um número escolhido por medo.

⚠️ OS TETOS FICAM AQUI DENTRO, não no chamador. Um laço descontrolado no
pipeline não pode gerar uma linha de log de 2 MB, e o chamador não é quem sabe
disso. Estourar um teto INCREMENTA UM CONTADOR em vez de crescer.

⚠️ E `motivos` É SEMPRE UM AGREGADO COMPLETO, separado de qualquer lista
detalhada. Truncar o detalhe nunca pode corromper a contagem — é a mesma
disciplina do `Metrica` (`scorecard.py`): declare o denominador, nunca deixe a
amostra se passar pelo total.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

#: Quantos motivos distintos um degrau guarda. Um motivo é uma STRING CURTA
#: escolhida pelo código (`"duplicata"`, `"teto_artista"`), então a cardinalidade
#: é do tamanho do vocabulário do módulo — dezenas, não milhares. O teto existe
#: para o caso em que alguém use um valor do DADO como motivo, que é o erro que
#: faz um agregado explodir.
_MAX_MOTIVOS = 40

#: Quantos ids de faixa guardam procedência. Um lote serve 20 e o pool tem até
#: 200; guardar o pool inteiro é ~200 pares curtos, que é o que cabe num evento
#: de alguns KB.
_MAX_ORIGEM = 250

#: Quantos exemplos um motivo guarda. O AGREGADO é completo; isto é só a
#: amostra que deixa alguém ver O QUE foi descartado sem ter de reproduzir.
_MAX_EXEMPLOS = 5

#: Quantas faixas um degrau rastreia por id (`admitida` ou o motivo do corte).
#: Um pool tem até 200 e um lote serve 20; 250 cobre os dois com folga. Acima
#: disso o degrau conta em `truncado["faixas"]` em vez de crescer.
#:
#: ⚠️ ISTO FICA NA MEMÓRIA E NUNCA VIRA LINHA DE LOG — `evento()` não o
#: serializa. O rastro por faixa é lido pela ferramenta (`scripts/rastro.py`),
#: que injeta o `Funil` e o lê de volta no mesmo processo. Em produção o funil
#: é `None` e nada disto existe.
_MAX_FAIXAS = 250


@dataclass
class Degrau:
    """Um estágio do pipeline: o que entrou, o que saiu, e por que a diferença.

    `entraram`/`sairam` são CONTAGENS e `motivos` explica a queda. Os três
    juntos são o que permite ler um funil sem abrir o código: um degrau que
    perde 38 faixas sem motivo declarado é um degrau que ninguém instrumentou,
    e isso fica VISÍVEL em vez de silencioso.
    """

    nome: str
    entraram: int = 0
    sairam: int = 0
    ms: int = 0
    motivos: dict[str, int] = field(default_factory=dict)
    exemplos: dict[str, list[str]] = field(default_factory=dict)
    #: Métricas de qualidade DESTE estágio (`canone`, `genero`, …). O mesmo
    #: `scorecard` roda sobre qualquer lista de envelopes, então medir o POOL e
    #: a FILA com a régua idêntica é o que separa "o material nunca existiu" de
    #: "existia e a seleção o perdeu".
    metricas: dict[str, Any] = field(default_factory=dict)

    #: Quantas faixas este degrau REPÔS, e de onde.
    #:
    #: ⚠️ O SIMÉTRICO DA PERDA, e sem ele o funil conta metade da história. O
    #: fundador: *"quando algo é removido por não estar dentro da qualidade
    #: esperada, o app precisa adicionar conteúdo bom pra cadeia não se
    #: quebrar"*. Um degrau que tira 12 e repõe 12 é saudável; um que tira 12 e
    #: repõe 3 é o defeito — e os dois hoje apareciam idênticos, porque só a
    #: remoção era contada.
    repostos: dict[str, int] = field(default_factory=dict)

    #: id da faixa -> `"admitida"` ou o motivo pelo qual ESTE degrau a cortou
    #: (ou `"renomeada: X"`). É o que faz uma música errada na fila dizer em
    #: qual caixa entrou — o `motivos` acima conta, isto nomeia.
    faixas: dict[str, str] = field(default_factory=dict)
    #: Em qual rodada do cliente este degrau correu (0 = /play, 1 = /radio,
    #: 2.. = refis). O mesmo degrau corre várias vezes numa visita.
    rodada: int = 0

    @property
    def perdeu(self) -> int:
        return max(0, self.entraram - self.sairam)

    @property
    def repos(self) -> int:
        """Total reposto, somando todas as origens."""
        return sum(self.repostos.values())


@dataclass
class Funil:
    """O rastro de UMA requisição, do pedido à fila servida.

    Uso típico, e ele é deliberadamente chato:

        with funil.degrau("pool", entraram=len(candidatos)) as d:
            ...
            d.sairam = len(sobrou)
            d.motivo("duplicata", 12, exemplo="Cartola / O Sol Nascera")
    """

    pedido: str = ""
    degraus: list[Degrau] = field(default_factory=list)
    #: id da faixa -> nome da FONTE que a trouxe. Sem isto, uma faixa na fila
    #: não sabe se veio do catálogo, dos vizinhos, do índice ou do fan-out — e
    #: essa é a primeira pergunta de toda investigação.
    origem: dict[str, str] = field(default_factory=dict)
    #: O que foi descartado por exceder um teto. Um funil truncado que não diz
    #: que truncou é um funil que mente.
    truncado: dict[str, int] = field(default_factory=dict)
    #: A rodada do cliente em curso; `passo` carimba cada degrau com ela.
    rodada: int = 0

    def degrau(
        self, nome: str, *, entraram: int = 0
    ) -> _DegrauEmCurso:
        """Abre um degrau. Mede o tempo sozinho; o corpo declara `sairam`."""
        d = Degrau(nome=nome, entraram=entraram, sairam=entraram)
        self.degraus.append(d)
        return _DegrauEmCurso(d, self)

    def anota(self, degrau: str, **metricas: Any) -> None:
        """Métricas de qualidade num degrau, criando-o se ainda não existe.

        Serve ao caso em que o estágio não é um bloco de código (o POOL já
        existia antes desta requisição) e mesmo assim precisa ser medido com a
        mesma régua dos outros.
        """
        for d in self.degraus:
            if d.nome == degrau:
                d.metricas.update(metricas)
                return
        self.degraus.append(Degrau(nome=degrau, metricas=dict(metricas)))

    def veio_de(self, track_id: str, fonte: str) -> None:
        """Registra a procedência de uma faixa. Silencioso ao estourar o teto."""
        if not track_id or not fonte:
            return
        if track_id in self.origem:
            return
        if len(self.origem) >= _MAX_ORIGEM:
            self.truncado["origem"] = self.truncado.get("origem", 0) + 1
            return
        self.origem[track_id] = fonte

    def evento(self) -> dict[str, Any]:
        """O dict que vai para o log — UM por requisição.

        ⚠️ NÃO É UM EVENTO POR FAIXA. Isso multiplicaria o volume por ~20 **e**
        intercalaria linhas de requisições diferentes no CloudWatch, destruindo
        justamente a linhagem que se quer construir.
        """
        return {
            "pedido": self.pedido[:60],
            "degraus": [
                {
                    "nome": d.nome,
                    "entraram": d.entraram,
                    "sairam": d.sairam,
                    "perdeu": d.perdeu,
                    "ms": d.ms,
                    **({"motivos": d.motivos} if d.motivos else {}),
                    **({"repostos": d.repostos} if d.repostos else {}),
                    **({"exemplos": d.exemplos} if d.exemplos else {}),
                    **({"metricas": d.metricas} if d.metricas else {}),
                }
                for d in self.degraus
            ],
            **({"origem": _resume(self.origem)} if self.origem else {}),
            **({"truncado": self.truncado} if self.truncado else {}),
        }


def _resume(origem: dict[str, str]) -> dict[str, int]:
    """Quantas faixas cada fonte trouxe.

    O mapa id->fonte é o dado bruto; o que se LÊ é a contagem por fonte. Guardar
    os dois seria o mesmo fato duas vezes, e a contagem é a que responde
    "de onde veio esta fila".
    """
    fora: dict[str, int] = {}
    for fonte in origem.values():
        fora[fonte] = fora.get(fonte, 0) + 1
    return fora


class _DegrauEmCurso:
    """O degrau enquanto o bloco roda. Mede o tempo e aceita motivos.

    Existe como classe em vez de closure porque o corpo do `with` precisa
    ESCREVER `sairam` — e um `contextmanager` que devolve o dataclass cru
    deixaria o chamador mexer em `entraram` e `ms`, que são do funil.
    """

    def __init__(self, degrau: Degrau, funil: Funil) -> None:
        self._d = degrau
        self._funil = funil
        self._inicio = 0.0

    def __enter__(self) -> _DegrauEmCurso:
        self._inicio = time.perf_counter()
        return self

    def __exit__(self, *exc: object) -> None:
        del exc  # o funil nunca engole excecao; so mede o tempo decorrido
        self._d.ms = int((time.perf_counter() - self._inicio) * 1000)

    @property
    def sairam(self) -> int:
        return self._d.sairam

    @sairam.setter
    def sairam(self, n: int) -> None:
        self._d.sairam = n

    def repos(self, origem: str, quantos: int = 1) -> None:
        """Conta o que este degrau RECUPEROU, e de qual fonte.

        A recuperação é o que mantém as 20 vagas cheias quando um filtro tira
        material — `_completa_do_indice` e `_completa_repetindo` existem para
        isso. Contá-la é o que separa "tirou e repôs" de "tirou e ficou curta".
        """
        if not origem or quantos <= 0:
            return
        self._d.repostos[origem] = self._d.repostos.get(origem, 0) + quantos

    def motivo(self, nome: str, quantos: int = 1, *, exemplo: str = "") -> None:
        """Conta uma razão de descarte. O agregado é SEMPRE completo."""
        if not nome or quantos <= 0:
            return
        if nome not in self._d.motivos and len(self._d.motivos) >= _MAX_MOTIVOS:
            self._funil.truncado["motivos"] = (
                self._funil.truncado.get("motivos", 0) + quantos
            )
            return
        self._d.motivos[nome] = self._d.motivos.get(nome, 0) + quantos
        if exemplo:
            amostra = self._d.exemplos.setdefault(nome, [])
            if len(amostra) < _MAX_EXEMPLOS:
                amostra.append(exemplo[:70])


def _id_de(faixa: Any) -> str:
    """O id de um envelope ou de um dict de candidato; vazio se não houver."""
    if isinstance(faixa, dict):
        return str(faixa.get("id") or faixa.get("video_id") or faixa.get("videoId") or "")
    return str(getattr(faixa, "id", "") or "")


def _rotulo(faixa: Any) -> str:
    """`Artista / Título`, para o exemplo que acompanha um motivo."""
    if isinstance(faixa, dict):
        artista, titulo = faixa.get("subtitle") or faixa.get("artist") or "", faixa.get("title") or ""
    else:
        artista, titulo = getattr(faixa, "subtitle", "") or "", getattr(faixa, "title", "") or ""
    return f"{artista} / {titulo}".strip(" /")


def _anota_faixa(funil: Funil, d: Degrau, track_id: str, estado: str) -> None:
    if not track_id:
        return
    if track_id not in d.faixas and len(d.faixas) >= _MAX_FAIXAS:
        funil.truncado["faixas"] = funil.truncado.get("faixas", 0) + 1
        return
    d.faixas[track_id] = estado


def passo(
    funil: Funil | None,
    caixa: str,
    antes: Any,
    depois: Any,
    *,
    motivo: str = "",
    renomeadas: dict[str, str] | None = None,
    reposto: tuple[str, int] | None = None,
    estados: dict[str, str] | None = None,
) -> None:
    """Registra uma CAIXA do mapa: o que entrou, o que saiu, e cada faixa por id.

    `caixa` é o id de `docs/mapa/caixas.csv` (`"Y3"`, `"O2"`, `"F1b"`); o teste
    do mapa confere que todo id aqui existe lá, e vice-versa. `antes`/`depois`
    são as listas JÁ COMPUTADAS pelo código em volta — esta função só as lê.

    ⚠️ INERTE POR CONSTRUÇÃO: devolve na primeira linha quando `funil` é
    `None` (produção), nunca levanta, nunca altera uma lista. Uma linha por
    caixa, sem `with` e sem reindentar o bloco medido — é o que mantém o diff
    legível e os testes por AST intactos.

    As faixas em `antes` que não estão em `depois` ganham `motivo`; as que
    ficaram ganham `"admitida"`. `renomeadas` marca `{id: "canal → artista"}`.
    `reposto=("indice", n)` conta o que a caixa RECUPEROU, como `repos()`.
    """
    if funil is None:
        return
    try:
        lista_antes = list(antes or [])
        lista_depois = list(depois or [])
        d = Degrau(
            nome=caixa, entraram=len(lista_antes), sairam=len(lista_depois),
            rodada=funil.rodada,
        )
        funil.degraus.append(d)
        ficaram = {_id_de(e) for e in lista_depois}
        cortadas = []
        for e in lista_antes:
            i = _id_de(e)
            if i in ficaram:
                _anota_faixa(funil, d, i, "admitida")
            else:
                _anota_faixa(funil, d, i, motivo or "cortada")
                cortadas.append(e)
        if cortadas:
            _DegrauEmCurso(d, funil).motivo(
                motivo or "cortada", len(cortadas), exemplo=_rotulo(cortadas[0]),
            )
        for i, novo in (renomeadas or {}).items():
            _anota_faixa(funil, d, i, f"renomeada: {novo}")
        # `estados` é para a caixa que não corta nem renomeia, só LÊ algo de
        # cada faixa (B4: o veredito de fama) — o rastro mostra `B4(famosa)`.
        for i, estado in (estados or {}).items():
            _anota_faixa(funil, d, i, estado)
        if reposto:
            _DegrauEmCurso(d, funil).repos(reposto[0], reposto[1])
    except Exception:  # um instrumento nunca derruba o que mede
        return


def passo_de_uma(funil: Funil | None, caixa: str, faixa: Any, motivo: str = "") -> None:
    """A versão por faixa de `passo`, para o ponto onde o código decide UMA de
    cada vez (`_Batch.admit`). Acumula no degrau desta caixa e desta rodada;
    `motivo` vazio significa admitida."""
    if funil is None:
        return
    try:
        d = next(
            (x for x in reversed(funil.degraus)
             if x.nome == caixa and x.rodada == funil.rodada),
            None,
        )
        if d is None:
            d = Degrau(nome=caixa, rodada=funil.rodada)
            funil.degraus.append(d)
        d.entraram += 1
        i = _id_de(faixa)
        if motivo:
            _anota_faixa(funil, d, i, motivo)
            _DegrauEmCurso(d, funil).motivo(motivo, 1, exemplo=_rotulo(faixa))
        else:
            d.sairam += 1
            _anota_faixa(funil, d, i, "admitida")
    except Exception:  # idem: nunca derruba o que mede
        return


__all__ = ["Degrau", "Funil", "passo", "passo_de_uma"]
