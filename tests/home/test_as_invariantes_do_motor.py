"""As invariantes 1-7 do `CLAUDE.md`, presas por teste em vez de prosa.

POR QUE ISTE ARQUIVO EXISTE
===========================
O `CLAUDE.md` do motor declara oito invariantes e escreve, no topo:

    "Toda invariante aqui tem um teste que a prende. Uma que não tivesse seria
     prosa, e prosa não roda sozinha — foi assim que quatro regras escritas na
     skill foram violadas mesmo depois de lidas."

Medido em 2026-11-01: **sete das oito estavam DESPROTEGIDAS.** Os testes que as
prendiam foram apagados pelo commit `03f4d632` ("refaz a suite": 52.108 linhas
de teste removidas, 3.394 acrescentadas), e o documento seguiu prometendo que
as regras estavam cobertas.

⚠️ CADA TESTE AQUI PRENDE O MECANISMO, NUNCA A FRASE. A invariante é uma regra
de produto; o teste chama a função pura que a implementa e afirma o
comportamento. Um teste que procurasse a frase no documento seria exatamente a
prosa que o problema é.

⚠️ E NENHUM CITA LISTA DE NOMES. A invariante 1 proíbe isso por escrito — *"não
existe lista de músicas famosas neste código, e não pode existir"*. Onde um
nome aparece, ele é PROVENIÊNCIA de um número medido, que é o único uso
permitido.

⚠️ CUSTO ZERO DE COTA: todas as funções exercitadas são puras.
"""

from __future__ import annotations

import ast
import inspect
import pathlib

import pytest

from hearqa_ai.shared import track_quality as tq

_SRC = pathlib.Path(__file__).resolve().parents[2] / "src/hearqa_ai"


class TestInvariante1ObjetivoEMusicaFamosaNuncaArtista:
    """*"artista nesse app não vale nada, a gente pesquisa música famosa"*

    São DUAS perguntas e nenhuma fonte responde as duas:

        esta música é reconhecida?        o juiz, por MÚSICA
        é hit ou cauda DESTE artista?     o rank no catálogo
    """

    def test_o_rank_ordena_hit_acima_de_cauda(self) -> None:
        """A pergunta que o juiz NÃO responde: qual das faixas é A dele.

        Medido e registrado no `CLAUDE.md`: o juiz aprova QUALQUER faixa de
        artista conhecido — seis pares hit/cauda do mesmo artista, aprovou os
        doze. Por isso o rank existe.
        """
        assert tq.fame_score(0) > tq.fame_score(5) > tq.fame_score(25), (
            "o rank parou de ordenar hit acima de cauda — a única pergunta "
            "que distingue o maior sucesso de um desconhecido do de Bob Marley"
        )

    def test_NAO_EXISTE_lista_de_musicas_famosas_no_codigo(self) -> None:
        """⚠️ A CATRACA ANTI-OVERFIT da invariante 1, por AST.

        *"O app atende qualquer pedido do mundo; qualquer enumeração é overfit
        com prazo de validade."* Uma lista de títulos num módulo de decisão é
        a forma exata do defeito.

        Procura coleção literal GRANDE de strings nos módulos que decidem fama
        — uma lista de 20 títulos não passa por acidente.
        """
        suspeitos: list[str] = []
        for nome in ("shared/track_quality.py", "home/discovery/fame.py"):
            arv = ast.parse((_SRC / nome).read_text(encoding="utf-8"))
            for no in ast.walk(arv):
                if not isinstance(no, (ast.List, ast.Set, ast.Tuple)):
                    continue
                textos = [
                    e.value for e in no.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                ]
                # ⚠️ > 12 e com ESPAÇO: nomes de música têm espaço; uma lista
                # de chaves de configuração ou de siglas não.
                if len(textos) > 12 and sum(" " in t for t in textos) > 6:
                    suspeitos.append(f"{nome}:{no.lineno} ({len(textos)} itens)")
        assert not suspeitos, (
            f"coleção literal de títulos num módulo de decisão: {suspeitos}. "
            "A invariante 1 proíbe: o app atende qualquer pedido do mundo, e "
            "toda enumeração é overfit com prazo de validade."
        )


class TestInvariante2NenhumPisoAbsoluto:
    """*Rejeitado QUATRO vezes.* O Last.fm é anglófono e varia 230.000x entre
    músicas todas canônicas:

        Billie Jean  3.451.087      Evidências   1.709
        Asa Branca     109.162      Funiculì        15

    Qualquer piso vira filtro de idioma.
    """

    @pytest.mark.parametrize("ouvintes", [15, 1_709, 29_620, 109_162, 3_451_087])
    def test_nenhuma_audiencia_real_e_EXCLUIDA(self, ouvintes: int) -> None:
        """⚠️ A INVARIANTE É "NENHUM PISO QUE EXCLUI", não "nota acima de zero".

        Minha primeira versão exigia `> 0.0` e ficou vermelha em 15 ouvintes —
        e o CÓDIGO estava certo. `fama_da_musica` é uma curva LOGARÍTMICA, e o
        fundo dela é 0.0: uma faixa de 235 ouvintes pontua 0.0 por ser o fundo
        da escala, não por ter sido barrada.

        A diferença é o que a invariante proíbe: um PISO devolveria `None` ou
        descartaria a faixa — ela sai do pool. Uma nota baixa a mantém, e o
        `band_of` ainda a põe numa banda. Então o teste certo é: a faixa
        continua PONTUÁVEL e a escala é monotônica.
        """
        nota = tq.fama_da_musica(ouvintes)
        assert nota is not None, (
            f"{ouvintes} ouvintes virou abstenção — uma audiência MEDIDA não "
            "pode ser lida como 'não sei', que é o que um piso faria"
        )
        assert 0.0 <= nota <= 1.0, f"{ouvintes} saiu da escala: {nota}"

    def test_a_escala_e_MONOTONICA_e_nao_um_degrau(self) -> None:
        """Mais ouvintes nunca pontua menos; e a curva não tem salto que
        funcione como piso disfarçado."""
        valores = [tq.fama_da_musica(n) for n in (15, 1_709, 29_620, 109_162)]
        assert valores == sorted(valores), f"a escala inverteu: {valores}"

    def test_os_dois_50_000_NAO_leem_a_faixa_ranqueada(self) -> None:
        """⚠️ DOIS NÚMEROS DE 50.000 EXISTEM E NENHUM É PISO DE FAMA.

        `_LOCAL_TAG_MIN_LISTENERS` lê o artista LÍDER de uma tag localizada,
        para saber se a CENA existe; `_ATTRIBUTION_MIN_LISTENERS` lê o topo de
        uma ATRIBUIÇÃO. A distinção é o OBJETO que cada um mede — e o
        `CLAUDE.md` diz "o teste fica vermelho se um dia ler".

        Por AST: nenhum dos dois pode aparecer no módulo que pontua a FAIXA.
        """
        fonte = (_SRC / "shared/track_quality.py").read_text(encoding="utf-8")
        for nome in ("_LOCAL_TAG_MIN_LISTENERS", "_ATTRIBUTION_MIN_LISTENERS"):
            assert nome not in fonte, (
                f"{nome} entrou em `track_quality`, que pontua a FAIXA — os "
                "dois 50.000 medem a CENA e a ATRIBUIÇÃO, nunca a faixa"
            )


class TestInvariante3AbstencaoNaoEReprovacao:
    """*"Não sei" fica no MEIO, nunca no fundo.*

        rank ausente (None)        -> neutro: o Last.fm não cataloga o ARTISTA
        rank MISSING_FROM_TABLE    -> cauda: o artista TEM tabela e a música
                                      não está nela
    """

    def test_ausente_pontua_mais_que_medido_negativo(self) -> None:
        assert tq.fame_score(None) > tq.fame_score(tq.MISSING_FROM_TABLE), (
            "a abstenção caiu para o fundo — colapsar 'não sei' com 'sei que "
            "não está' apaga o catálogo que o provedor não cataloga"
        )

    def test_a_abstencao_fica_no_MEIO_e_nao_no_topo(self) -> None:
        """Nem fundo nem topo: `None` não pode valer mais que um hit medido."""
        assert tq.fame_score(0) > tq.fame_score(None), (
            "a abstenção passou o HIT — 'não sei' virou melhor que 'é o "
            "maior sucesso dele'"
        )

    def test_conhecer_NAO_pode_ser_pior_que_desconhecer(self) -> None:
        """⚠️ O DEFEITO MEDIDO, com a proveniência: as duas faixas do C418 que
        o Last.fm ranqueia estão em 25º e 26º e pontuavam 0.0 contra 0.15 das
        sem rank — *conhecer* tornava a faixa pior que *desconhecer*.
        """
        assert tq.fame_score(25) > tq.fame_score(tq.MISSING_FROM_TABLE), (
            "uma faixa RANQUEADA no fundo da tabela pontuou igual ou menos "
            "que uma AUSENTE da tabela — conhecer virou penalidade"
        )

    def test_audiencia_ausente_e_neutra_e_zero_medido_desce(self) -> None:
        """O mesmo princípio no outro sinal: `None` é abstenção, `0` é
        evidência."""
        assert tq.fama_da_musica(None) > tq.fama_da_musica(0), (
            "audiência ausente pontuou igual ou menos que ZERO medido — são "
            "respostas diferentes e precisam pontuar diferente"
        )


class TestInvariante4RebaixarNuncaApagar:
    """*Um degrau novo é ganho ou inerte, jamais prejuízo.*

    ⚠️ **O ESTADO AUSENTE NUNCA PODE PONTUAR MENOS QUE O PIOR ESTADO
    CONHECIDO** — é a forma exata do defeito, e reaparece a cada sinal novo.
    """

    def test_o_veredito_REBAIXA_e_nao_remove(self) -> None:
        """`combine(is_the_record=False)` tem de pontuar MENOS, nunca zerar a
        existência da faixa."""
        bom = tq.combine(position=0.9, fame=0.9, is_the_record=True)
        ruim = tq.combine(position=0.9, fame=0.9, is_the_record=False)
        assert ruim < bom, "o veredito deixou de rebaixar"
        assert ruim > 0.0, (
            "o veredito ZEROU a faixa — rebaixar virou apagar, e numa cena "
            "magra o único upload de uma música desaparece"
        )

    def test_pool_todo_igual_fica_INERTE(self) -> None:
        """*"Onde o pool inteiro tem o mesmo valor, nada muda — rebaixar todos
        é o mesmo que não rebaixar ninguém."* É a razão de o descarte do lote
        100%-reprovado morar no chamador, não aqui."""
        iguais = [tq.combine(position=0.5, fame=0.5, is_the_record=False)
                  for _ in range(5)]
        assert len(set(iguais)) == 1, (
            "o mesmo estado deu notas diferentes — o degrau deixou de ser "
            "determinístico e a fila passa a variar sem razão"
        )


class TestInvariante5NaoExisteFaltaDeCatalogo:
    """*"não existe falta de catálogo nesse app, o que não tem no banco é
    buscado por colheita do YouTube"*

    O catálogo cresce no caminho da busca do usuário. Pool raso com índice
    cheio é defeito de APROVEITAMENTO, nunca de descoberta.
    """

    def test_sempre_ha_descoberta_exceto_sem_cota(self) -> None:
        """`MIN_DISCOVERY` é a regra tornada literal. Sem ela, um pool que
        enche o lote encerra a requisição e o banco nunca cresce."""
        from hearqa_ai.home.discovery import plan

        assert plan.MIN_DISCOVERY >= 1, (
            "`MIN_DISCOVERY` caiu para zero — uma requisição passa a poder "
            "não fazer descoberta nenhuma, e o catálogo CONGELA"
        )

    def test_banco_cheio_ainda_colhe(self) -> None:
        """A exceção é a cota esgotada, não o banco cheio."""
        from hearqa_ai.home.discovery import plan

        p = plan.plan_for(limit=20, hits=500, searches_left=100,
                          alvos_do_pedido=100)
        assert p.harvests >= plan.MIN_DISCOVERY, (
            "com o banco cobrindo tudo, o plano parou de colher — "
            "'o banco nunca é suficiente' deixou de valer"
        )

    def test_sem_cota_a_colheita_CONTINUA(self) -> None:
        """Dois baldes independentes: o dia em que a busca acaba é o MELHOR
        para colher, porque não há competição."""
        from hearqa_ai.home.discovery import plan

        p = plan.plan_for(limit=20, hits=5, searches_left=0)
        assert p.searches == 0 and p.harvests > 0


class TestInvariante6ColheitaNuncaTemAgendador:
    """*"Nunca proponha colheita manual, cron de colheita nem
    pré-aquecimento. É overfit: escolher o que encher é escolher a dedo, e o
    mundo tem milhões de pedidos possíveis."*
    """

    def test_nenhum_agendador_de_colheita_no_codigo(self) -> None:
        """⚠️ POR AST E NO CÓDIGO, não nos comentários — a palavra "cron"
        aparece em prosa explicando a proibição.

        Procura decorador de agendamento ou laço de sono nos módulos de
        colheita.
        """
        proibidos: list[str] = []
        for nome in ("home/discovery/harvest.py",
                     "home/discovery/harvest_sweep.py"):
            caminho = _SRC / nome
            if not caminho.is_file():
                continue
            arv = ast.parse(caminho.read_text(encoding="utf-8"))
            for no in ast.walk(arv):
                if isinstance(no, ast.Call):
                    alvo = ast.unparse(no.func)
                    if alvo.endswith(("sleep", "schedule", "every")):
                        proibidos.append(f"{nome}:{no.lineno} {alvo}")
        assert not proibidos, (
            f"agendamento na colheita: {proibidos}. A invariante 6 proíbe — "
            "toda busca de usuário já colhe, e escolher o que encher é "
            "escolher a dedo."
        )

    def test_o_endpoint_de_colheita_e_MANUAL_e_protegido(self) -> None:
        """`/internal/harvest-shallow` existe como ferramenta manual, e exige
        token de serviço — se ficar aberto, vira agendador de quem quiser."""
        fonte = (_SRC / "home/router.py").read_text(encoding="utf-8")
        i = fonte.find("/internal/harvest-shallow")
        assert i > 0, "o endpoint manual de colheita desapareceu"
        linha = fonte[fonte.rfind("\n", 0, i):fonte.find("\n", i)]
        assert "require_service_token" in linha, (
            "`/internal/harvest-shallow` perdeu a exigência de token — "
            "qualquer um pode agendar colheita contra o produto"
        )


class TestInvariante7ATagNaoEOCanoneDaCena:
    """*`lastfm.tag_top_artists` devolve quem o provedor ASSOCIA à tag, sem
    filtro de gênero: a tag `sertanejo` lista Pabllo Vittar.*

    `scorecard.canon_coverage` recebe essa lista — o nome promete cânone, o
    dado entrega tag.
    """

    def test_o_canone_mede_contra_a_lista_RECEBIDA_e_nao_uma_interna(
        self,
    ) -> None:
        """⚠️ A CATRACA: se `canon_coverage` tivesse lista própria, ela seria
        overfit — e o chamador não poderia corrigi-la. Ela tem de depender
        inteiramente do argumento.
        """
        from hearqa_ai.home.discovery import scorecard as sc

        # ⚠️ IGNORA A DOCSTRING, e a primeira versão não ignorava: ela
        # acusou o próprio docstring da função — que CITA nomes de propósito,
        # como proveniência da medição ("faltavam Luiz Gonzaga, Dominguinhos").
        # Um teste que não distingue prosa de dado mede a prosa.
        arv = ast.parse(inspect.getsource(sc.canon_coverage))
        docs = {
            id(n.body[0].value)
            for n in ast.walk(arv)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))
            and n.body
            and isinstance(n.body[0], ast.Expr)
            and isinstance(n.body[0].value, ast.Constant)
        }
        literais = [
            n.value for n in ast.walk(arv)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs
            and " " in n.value and len(n.value) > 6
        ]
        assert not literais, (
            f"`canon_coverage` carrega nomes literais: {literais[:5]} — o "
            "cânone tem de vir do argumento, senão é lista interna com prazo "
            "de validade"
        )

    def test_abstem_quando_a_tag_nao_tem_autoridade(self) -> None:
        """*"`genero ——` significa que a tag não tem autoridade, não que a
        estação está ruim"* — `qawwali` marca 5% estando correto. Sem lista,
        a resposta é abstenção, nunca zero.
        """
        from hearqa_ai.home.discovery import scorecard as sc

        m = sc.canon_coverage([], [])
        assert m.valor is None, (
            f"sem lista de cânone a métrica devolveu {m.valor} em vez de "
            "abstenção — zero leria como 'a estação não tem cânone nenhum'"
        )
