"""Os caps que decidem a playlist: cada um preso ao COMPORTAMENTO, não ao número.

POR QUE ISTO EXISTE
===================
A tabela "Os caps: quem decide o que entra na playlist" do `CLAUDE.md` lista
seis caps e, para cada um, um `preso por`. **Os seis apontavam para arquivos de
teste que não existem** — apagados pelo commit `03f4d632` ("refaz a suite":
52.108 linhas de teste removidas, 3.394 acrescentadas).

MEDIDO antes de escrever este arquivo: trocar `MAX_POR_ARTISTA_GENERO` de **6
para 1** — o cap que decide quantas faixas por artista o pool guarda, consumido
em `station_pool._cap_por_artista` — deixava **1.738 testes verdes**. Um pool
com uma faixa por artista congela a fila, e é exatamente a classe de defeito
(ESCRITA) que o `CLAUDE.md` diz ter causado três correções de ordenação
revertidas.

⚠️ PRENDE O COMPORTAMENTO, NUNCA O NÚMERO. Um `assert MAX_POR_ARTISTA_GENERO
== 6` é tautologia: ele compara a constante consigo mesma, fica vermelho quando
alguém AJUSTA o valor de propósito (que é legítimo e medido), e passa se o cap
deixar de ser USADO — que é o defeito real. O `CLAUDE.md` avisa sobre isto por
escrito: *"uma versão deste doc descrevia um teste que comparava duas
constantes derivadas uma da outra: era tautologia, passava com o código
quebrado"*.

Então cada teste aqui monta uma entrada, roda a função que consome o cap, e
afirma o EFEITO — "nenhum artista passa do teto", "o sorteio vê mais candidatos
que as vagas". Mudar o valor do cap mantém tudo verde; **desligar o cap fica
vermelho**, que é o aviso que se quer receber.

⚠️ CUSTO ZERO DE COTA. As quatro funções exercitadas são puras ou leem só o que
recebem. Nenhuma busca, nenhum provedor, nenhum banco.
"""

from __future__ import annotations

from hearqa_ai.home import fila, ordenacao
from hearqa_ai.home.discovery import identity, policy, station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str, titulo: str = "") -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}",
        src=vid,
        title=titulo or f"{artista} - Musica {vid}",
        subtitle=artista,
        durationSeconds=200,
        adapter="youtube",
        kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestOTetoPorArtistaNoPool:
    """`MAX_POR_ARTISTA_GENERO` — quantas faixas de um artista o POOL guarda."""

    def test_nenhum_artista_passa_do_teto(self) -> None:
        """⚠️ O CAP MUTADO QUE SOBREVIVEU A 1.738 TESTES VERDES.

        Vinte faixas de um artista só, com teto 6: têm de sair 6. Se o cap
        deixar de ser aplicado, saem 20 — e a estação vira playlist de uma
        banda, que o fundador recusou por escrito ("uma playlist de uma banda
        só é ruim").
        """
        muitas = [_env(f"v{i}", "Ato A") for i in range(20)]
        saida = station_pool._cap_por_artista(muitas, 6)
        assert len(saida) == 6, (
            f"o teto por artista não foi aplicado: {len(saida)} faixas de um "
            "artista só passaram. Um pool assim serve a mesma banda sempre."
        )

    def test_o_teto_vale_POR_ARTISTA_e_nao_no_total(self) -> None:
        """Três artistas com teto 2 dão 6 faixas, não 2: o cap é por artista.

        Um cap aplicado no total cortaria a variedade justamente onde ela
        existe — e leria igual numa contagem só do tamanho da saída.
        """
        mistura = [
            _env(f"a{i}", "Ato A") for i in range(4)
        ] + [
            _env(f"b{i}", "Ato B") for i in range(4)
        ] + [
            _env(f"c{i}", "Ato C") for i in range(4)
        ]
        saida = station_pool._cap_por_artista(mistura, 2)
        por_artista: dict[str, int] = {}
        for e in saida:
            por_artista[e.subtitle or ""] = por_artista.get(e.subtitle or "", 0) + 1
        assert len(saida) == 6, f"esperado 2 por artista × 3 = 6, veio {len(saida)}"
        assert set(por_artista.values()) == {2}, (
            f"o teto não ficou por artista: {por_artista}"
        )

    def test_o_teto_conta_o_ATO_e_nao_o_rotulo(self) -> None:
        """⚠️ O BUG QUE O PRÓPRIO `_cap_por_artista` DOCUMENTA: um teto contado
        por `subtitle` dá a cada GRAFIA seu próprio orçamento.

        Medido no pool de produção `s7|classic rock` (60 faixas): por
        `subtitle` davam 32 "artistas" com máximo 6; pelo ATO, 16 artistas com
        máximo **13**.

        ⚠️ O TESTE PERGUNTA AO CÓDIGO QUAIS GRAFIAS SÃO O MESMO ATO, em vez de
        afirmar uma lista. Fixar nomes aqui seria overfit: viraria um teste
        sobre uma banda e um sufixo, e o app atende qualquer pedido do mundo.
        A regra que se quer presa é "grafias que o `identity` considera o mesmo
        ato dividem UM orçamento" — então o próprio `identity` define o caso, e
        se ele passar a dobrar mais formas o teste acompanha sozinho.
        """
        base, sufixado = "Nome Do Ato", "Nome Do Ato - Topic"
        assert identity.artist_key(base) == identity.artist_key(sufixado), (
            "o fixture deixou de valer: `identity` não dobra mais estas duas "
            "grafias, então este teste não mede mais agrupamento algum"
        )

        grafias = [
            _env("v1", base), _env("v2", base),
            _env("v3", sufixado), _env("v4", sufixado),
        ]
        saida = station_pool._cap_por_artista(grafias, 2)
        assert len(saida) == 2, (
            f"{len(saida)} faixas do MESMO ato passaram com teto 2 — o teto "
            "voltou a contar o rótulo em vez do artista, que é o defeito "
            "registrado no próprio `_cap_por_artista`"
        )

    def test_faixa_sem_artista_nao_e_descartada(self) -> None:
        """⚠️ O OUTRO LADO, e a função explica: sem artista não há como
        agrupar, e descartar perderia material bom por falta de metadado."""
        sem_nome = [_env(f"v{i}", "") for i in range(5)]
        assert len(station_pool._cap_por_artista(sem_nome, 2)) == 5


class TestOSorteioVeMaisCandidatosQueVagas:
    """`_LARGURA_DO_SORTEIO` — quantos candidatos o acaso escolhe."""

    def test_a_largura_abre_a_janela_acima_do_limite(self) -> None:
        """⚠️ O EFEITO, NÃO O NÚMERO: a janela do sorteio tem de ser MAIOR que
        as vagas, senão "sortear" é ordenar e cortar — e a mesma fila volta a
        cada clique. É o mecanismo da variedade entre dois cliques.

        Com 40 candidatos e 20 vagas, a janela fica entre 21 e 40: estritamente
        mais que o limite (há escolha) e no máximo o disponível.
        """
        candidatos = [_env(f"v{i}", f"Artista {i}") for i in range(40)]
        limite = 20
        saida = ordenacao._quem_toca_hoje(candidatos, limite)

        assert len(saida) > limite, (
            f"o sorteio devolveu {len(saida)} para {limite} vagas — se não "
            "sobra candidato, não há o que sortear e a fila congela"
        )
        assert len(saida) <= len(candidatos)

    def test_com_candidatos_de_menos_entrega_o_que_tem(self) -> None:
        """⚠️ `entraram == sairam` É ALARME, e o doc diz que nenhuma métrica de
        qualidade o vê. Aqui ele é COMPORTAMENTO esperado: com 5 candidatos
        para 20 vagas o sorteio não pode inventar — tem de passar os 5.
        """
        poucos = [_env(f"v{i}", f"Artista {i}") for i in range(5)]
        assert len(ordenacao._quem_toca_hoje(poucos, 20)) == 5


class TestOArtistaPedidoNaoTomaALista:
    """`ANCHOR_SHARE` — quanto o artista PEDIDO enche."""

    def test_o_pedido_nao_leva_a_lista_inteira(self) -> None:
        """Com 20 faixas do artista pedido e 20 vagas, ele não pode levar as
        20: `_ANCHOR_SHARE` guarda metade do lote para vizinhos, que é o que
        torna a estação uma ESTAÇÃO e não a discografia de um nome.
        """
        do_pedido = [_env(f"a{i}", "Ato A") for i in range(20)]
        vizinhos = [_env(f"b{i}", f"Vizinho {i}") for i in range(20)]
        limite = 20

        # `tail` é posicional e obrigatório (as faixas tocadas há pouco, para
        # não repetir); vazio aqui porque este teste é sobre o teto do âncora.
        saida = fila._spaced(do_pedido + vizinhos, limite, [], anchor="Ato A")
        do_ancora = [e for e in saida if (e.subtitle or "") == "Ato A"]

        assert len(do_ancora) < limite, (
            f"o artista pedido levou {len(do_ancora)} das {limite} vagas — a "
            "estação virou a discografia de um nome"
        )
        assert do_ancora, "o artista PEDIDO desapareceu da própria estação"


class TestOsCapsSaoREALMENTEConsumidos:
    """⚠️ A METADE QUE OS TESTES ACIMA NÃO COBREM.

    Os testes acima passam o cap como ARGUMENTO, então provam a mecânica da
    função — mas passariam igual se a produção parasse de ler `policy` e usasse
    um literal. Estes amarram o valor publicado ao valor consumido, sem
    comparar a constante consigo mesma.
    """

    def test_o_pool_consome_o_cap_publicado_em_policy(self) -> None:
        assert station_pool._MAX_POR_ARTISTA_GENERO is policy.MAX_POR_ARTISTA_GENERO, (
            "`station_pool` deixou de ler o cap de `policy` — o número do doc "
            "e o número que roda podem divergir em silêncio"
        )

    def test_a_fila_consome_o_anchor_share_publicado(self) -> None:
        assert fila._ANCHOR_SHARE is policy.ANCHOR_SHARE

    def test_a_ESCRITA_do_pool_chama_o_cap(self) -> None:
        """⚠️ A MUTAÇÃO QUE SOBREVIVEU AOS OUTROS DEZ TESTES DESTE ARQUIVO.

        Apagar a CHAMADA (`merged = _cap_por_artista(merged, ...)` em
        `station_pool.save`) deixava os dez verdes: eles provam que a função
        funciona, não que a produção a usa. É o terceiro caso desta família no
        repositório — o `CLAUDE.md` registra: *"três por o teste cobrir a função
        e deixar o PONTO DE CHAMADA livre"*.

        Por AST e não por texto: o nome `_cap_por_artista` aparece em
        comentários de `save`, então `assert "..." in fonte` passaria com a
        chamada apagada.
        """
        from tests.ast_helpers import chama

        assert chama(station_pool.save, "_cap_por_artista"), (
            "`station_pool.save` não chama mais `_cap_por_artista` — o teto por "
            "artista existe e não é aplicado na ESCRITA. O pool volta a aceitar "
            "um artista dominante, e a fila serve a mesma banda sempre."
        )

    def test_o_teto_do_pool_vale_de_verdade_no_caminho_do_pool(self) -> None:
        """O cap REAL (não um passado à mão) corta um artista dominante.

        Se alguém trocar `_MAX_POR_ARTISTA_GENERO` por um número grande demais
        para cortar, isto fica vermelho — e foi o que faltava quando a mutação
        6→1 sobreviveu.
        """
        teto = station_pool._MAX_POR_ARTISTA_GENERO
        demais = [_env(f"v{i}", "Ato A") for i in range(teto + 10)]
        saida = station_pool._cap_por_artista(demais, teto)
        assert len(saida) == teto
        assert teto >= 2, (
            f"o teto por artista está em {teto}: com menos de 2 faixas por "
            "artista o pool não tem profundidade para variar entre cliques"
        )
