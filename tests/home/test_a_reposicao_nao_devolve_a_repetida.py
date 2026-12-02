"""A reposição não devolve a gravação que o teto por canção acabou de cortar.

O DEFEITO, MEDIDO NA FILA SERVIDA
=================================
O teto existia (`_VERSOES_POR_MUSICA = 2`) e cortava certo. Mas quando o corte
deixava a fila curta — que é SEMPRE que ele corta — o bloco de reposição
devolvia as mesmas gravações, porque `sobra` era apenas ORDENADA por
`_quantas_ja` e nunca FILTRADA por ele. Ter 2 gravações da canção já dentro
punha a terceira no FIM da fila de reposição, não fora dela; e com a fila curta
o fim da fila é alcançado.

    classic rock   4 canções ocupando 11 das 21 vagas
    forró          3 canções ocupando  7 das 21 vagas

⚠️ O CONSERTO NÃO É PISO DE NADA. Ele usa o piso que já existe
(`policy.PISO_SERVIVEL`, a regra do fundador *"piso de 8 a 20 famosas sem
repetição"*): abaixo dele a fila ainda degrada, acima dele entrega curta em vez
de repetir. Nenhum número novo entra, e nenhuma contagem de ouvintes.

⚠️ E VALE NOS DOIS RETORNOS porque está DENTRO de `_uma_vaga_por_musica`, que é
o único lugar que os dois caminhos (`ordena_a_fila` e a chamada direta de
`radio.py`) compartilham — ver `test_o_teto_vale_nos_dois_retornos.py`, que
documenta a armadilha de pôr a regra no chamador.
"""

from __future__ import annotations

from collections import Counter

from hearqa_ai.home import ordenacao
from hearqa_ai.home.discovery import policy
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

#: As canções que servem de recheio: uma por artista, todas distintas. É isto
#: que põe a fila acima do piso sem introduzir repetição nenhuma.
_OUTRAS = [
    ("Dominguinhos", "eu so quero um xodo"),
    ("Clara Nunes", "feira de mangaio"),
    ("Elba Ramalho", "banho de cheiro"),
    ("Gilberto Gil", "esperando na janela"),
    ("Rastape", "colo de menina"),
    ("Geraldo Azevedo", "dia branco"),
    ("Flavio Jose", "so hoje"),
    ("Trio Nordestino", "forro no escuro"),
    ("Jackson do Pandeiro", "chiclete com banana"),
    ("Marinês", "peba na pimenta"),
]

#: As tabelas de fama dão ao dedupe o vocabulário para reconhecer a canção
#: dentro do título. Sem elas a função devolve o pool intocado — é o contrato
#: dela, e `test_as_formas_de_cena` já prende isso.
_TABELAS: dict[str, dict[str, int]] = {
    "falamansa": {"xote da alegria": 1, "xote dos milagres": 2},
    "luiz gonzaga": {"o xote das meninas": 6},
    "alceu valenca": {"anunciacao": 3, "o xote das meninas": 16},
}
for _i, (_nome, _cancao) in enumerate(_OUTRAS):
    _TABELAS[_nome.casefold().replace(" ", "")] = {_cancao: _i}


def _cancoes_distintas(quantas: int) -> list[MediaEnvelope]:
    """`quantas` gravações de canções DIFERENTES, uma por artista."""
    return [
        _env(f"u{i}", nome, cancao.title())
        for i, (nome, cancao) in enumerate(_OUTRAS[:quantas])
    ]


def _env(vid: str, artista: str, titulo: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo, subtitle=artista,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: Todas as canções que as tabelas conhecem, da mais longa para a mais curta —
#: "o xote das meninas" tem de ganhar de "xote", senão uma vaga conta duas vezes.
_CANCOES = sorted(
    {c for t in _TABELAS.values() for c in t}, key=len, reverse=True
)


def _quantas_vagas_por_cancao(fila: list[MediaEnvelope]) -> Counter[str]:
    """Quantas vagas cada CANÇÃO ocupa — a pergunta do fundador.

    Cada vaga conta UMA vez, pela canção mais específica que o título contém.
    """
    conta: Counter[str] = Counter()
    for env in fila:
        titulo = (env.title or "").casefold()
        achada = next((c for c in _CANCOES if c in titulo), None)
        if achada:
            conta[achada] += 1
    return conta


def _muitas_gravacoes_de_poucas_cancoes() -> list[MediaEnvelope]:
    """O pool real do forró: 3 canções em muitas embalagens diferentes.

    Cada gravação tem um ARTISTA diferente — é por isso que o teto por artista
    não as vê, e o §4.16 registrou: *"nove gravações de duas canções têm nove
    artistas diferentes"*.
    """
    pool: list[MediaEnvelope] = []
    for i, (artista, titulo) in enumerate(
        [
            ("Falamansa", "Falamansa - Xote da Alegria (Clipe Oficial)"),
            ("Luiz Poderoso Chefao", "FalaMansa - Xote da Alegria VERSAO"),
            ("IZA & Falamansa", "Xote Da Alegria ao vivo"),
            ("Solange Almeida", "Xote da Alegria cover"),
            ("Diego e Arnaldo", "Xote da Alegria medley"),
            ("Luiz Gonzaga", "O Xote das Meninas"),
            ("Luiz Gonzaga", "MTG O Xote das Meninas"),
            ("Alceu Valenca", "O Xote das Meninas"),
            ("Luan Estilizado", "O Xote das Meninas Clipe Oficial"),
            ("Marina Elali", "O Xote Das Meninas part Ivete"),
            ("Falamansa", "Xote dos Milagres DVD Universos"),
            ("Solange Almeida", "Xote Dos Milagres ao vivo"),
            ("Diego e Arnaldo", "Xote dos Milagres sertanejo"),
        ]
    ):
        pool.append(_env(f"v{i}", artista, titulo))
    return pool


class TestAcimaDoPisoAFilaSaiCurtaEmVezDeRepetir:
    def test_nenhuma_cancao_passa_do_teto_quando_ha_piso(self):
        """O caso real: pool fundo em gravações, raso em canções."""
        pool = _muitas_gravacoes_de_poucas_cancoes()
        # Enche com gravações distintas até passar do piso, senão a degradação
        # legítima roda e o teto cede de propósito.
        pool += _cancoes_distintas(policy.PISO_SERVIVEL)

        fila = ordenacao._uma_vaga_por_musica(pool, _TABELAS, 20)
        conta = _quantas_vagas_por_cancao(fila)

        estouram = {c: n for c, n in conta.items()
                    if n > ordenacao._VERSOES_POR_MUSICA}
        assert not estouram, (
            f"acima do piso nenhuma canção repete além do teto, e estas "
            f"repetiram: {estouram} — a reposição devolveu o que o teto cortou"
        )

    def test_a_fila_fica_mais_curta_que_o_limite_e_isso_e_o_certo(self):
        """Fila curta é a ENTREGA aqui, não uma falha — é a regra nova."""
        pool = _muitas_gravacoes_de_poucas_cancoes()
        pool += _cancoes_distintas(policy.PISO_SERVIVEL)

        fila = ordenacao._uma_vaga_por_musica(pool, _TABELAS, 20)

        assert len(fila) < 20, (
            "este pool não tem 20 canções distintas; encher as 20 só é "
            "possível repetindo, que é exatamente o que o conserto recusa"
        )
        assert len(fila) >= policy.PISO_SERVIVEL


class TestAbaixoDoPisoADegradacaoAindaRoda:
    """O piso protege contra o oposto: uma fila de 2 é pior que uma repetida."""

    def test_pool_pobre_ainda_completa_repetindo(self):
        """Com 3 canções e nada mais, repetir é melhor que entregar 3."""
        pool = _muitas_gravacoes_de_poucas_cancoes()

        fila = ordenacao._uma_vaga_por_musica(pool, _TABELAS, 20)

        assert len(fila) > ordenacao._VERSOES_POR_MUSICA * 3, (
            "abaixo do piso a fila ainda degrada — sem isso um pool de 3 "
            "canções entregaria 6 faixas, e o fundador recusou fila curta "
            "quando ela é curta DEMAIS"
        )


class TestOContratoQueOutrosTestesJaPrendem:
    def test_nunca_devolve_vazio(self):
        pool = _muitas_gravacoes_de_poucas_cancoes()
        assert ordenacao._uma_vaga_por_musica(pool, _TABELAS, 20)

    def test_sem_tabela_devolve_o_pool_intocado(self):
        """Sem vocabulário a função abstém — não corta no escuro."""
        pool = _muitas_gravacoes_de_poucas_cancoes()
        assert ordenacao._uma_vaga_por_musica(pool, {}, 20) == pool

    def test_o_laco_e_a_reposicao_perguntam_a_mesma_coisa(self):
        """A IRMÃ: enquanto cada um tinha a sua resposta para "que canção é
        esta?", o laço reconhecia a canção pelo vocabulário do pool e a
        reposição não — e a gravação cortada voltava. Três reversões deste
        arquivo vieram de duas respostas para a mesma pergunta."""
        import ast
        import inspect
        import textwrap

        arv = ast.parse(
            textwrap.dedent(
                inspect.getsource(ordenacao._uma_vaga_por_musica)
            )
        )
        def _chama_musica_do_titulo(no: ast.AST) -> bool:
            return any(
                isinstance(x, ast.Call)
                and isinstance(x.func, ast.Name)
                and x.func.id == "_musica_do_titulo"
                for x in ast.walk(no)
            )

        # As funções internas que decidem a canção, pelo nome delas.
        internas = [
            n.name
            for n in ast.walk(arv)
            if isinstance(n, ast.FunctionDef)
            and n.name != "_uma_vaga_por_musica"
            and _chama_musica_do_titulo(n)
        ]

        assert internas == ["_cancao_de"], (
            f"a pergunta 'que canção é esta?' é respondida em {internas} — "
            "tem de haver UMA função só, senão as respostas divergem como já "
            "divergiram"
        )

    def test_o_filtro_da_reposicao_le_o_piso(self):
        """A catraca: sem ler o piso, ou a fila repete (o defeito antigo) ou
        um pool pobre entrega 6 faixas (o defeito oposto)."""
        import ast
        import inspect
        import textwrap

        arv = ast.parse(
            textwrap.dedent(inspect.getsource(ordenacao._uma_vaga_por_musica))
        )
        # O bloco de reposição é o `if len(mantidos) < limit:` — o único `If`
        # da função que compara com `limit`.
        bloco = next(
            n for n in ast.walk(arv)
            if isinstance(n, ast.If)
            and any(
                isinstance(x, ast.Name) and x.id == "limit"
                for x in ast.walk(n.test)
            )
        )
        campos = {
            n.attr for n in ast.walk(bloco) if isinstance(n, ast.Attribute)
        }

        assert "PISO_SERVIVEL" in campos, (
            "a reposição decide sem olhar o piso: ou ela repete acima dele, "
            "ou ela deixa a fila curta demais abaixo dele"
        )
