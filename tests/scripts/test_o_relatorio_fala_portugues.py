"""O relatório do fundador: nome de caixa em português, nenhum id, nenhuma nota.

⚠️ ESTE TESTE EXISTE PORQUE EU ERREI CINCO VEZES SEGUIDAS. As cinco versões
escritas à mão foram recusadas pelo fundador, e cada recusa nomeou o mesmo
defeito: *"eu não sei o que é LB, você vai ficar usando palavra esquisita?"*,
*"o template é péssimo, não me tranquiliza em nada"*. O conserto não foi
escrever melhor — foi parar de escrever: o relatório passou a ser MONTADO do
`caixas.csv` e do funil. Este teste é o que impede a prosa de voltar.

O que ele prende, e cada um é um erro que aconteceu:

    nenhum id de caixa no texto        eu disse "LB", "F1b", "O2" ao fundador
    nenhum ✅ ❌ ⚠️, nenhuma "nota"     eu pus "⚠️ 13/20", que é régua
    fração com denominador E nomes     eu escrevi "canone 0.33", que é rumor
    o nome vem do CSV, verbatim        eu inventava rótulo ("etapa 11ª")
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RAIZ / "src"))

from tests.ast_helpers import envelope  # noqa: E402


def _modulo(nome: str):
    """Carrega um script de `scripts/` — não é pacote, então por caminho."""
    caminho = _RAIZ / "scripts" / f"{nome}.py"
    spec = importlib.util.spec_from_file_location(nome, caminho)
    assert spec and spec.loader, caminho
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


rel = _modulo("relatorio")


def _funil(degraus: list[tuple[str, int, dict[str, str]]], **kw):
    """Um `Funil` montado à mão — sem `passo`, sem pipeline, sem rede."""
    from hearqa_ai.home.discovery.funil import Degrau, Funil

    f = Funil(pedido="forró", **kw)
    for nome, rodada, faixas in degraus:
        d = Degrau(nome=nome, rodada=rodada, faixas=dict(faixas))
        d.entraram = len(faixas)
        d.sairam = sum(1 for v in faixas.values() if v == "admitida")
        f.degraus.append(d)
    return f


@pytest.fixture
def cena():
    """Uma corrida servida do banco: 3 faixas, 2 famosas, 2 iguais."""
    a = envelope("Xote da Alegria (DVD)", "Falamansa", vid="v1")
    b = envelope("Xote da Alegria", "Falamansa - Topic", vid="v2")
    c = envelope("Asa Branca", "Luiz Gonzaga", vid="v3")
    fila = [a, b, c]
    funil = _funil([
        ("R", 0, {e.id: "admitida" for e in fila}),
        ("F1c", 0, {a.id: "admitida", b.id: "reprovada"}),
        ("B4", 0, {a.id: "famosa", b.id: "sem veredito", c.id: "famosa"}),
        ("O2", 0, {e.id: "admitida" for e in fila}),
    ])
    return funil, fila


@pytest.fixture
def texto(cena):
    funil, fila = cena
    return rel.relatorio(
        funil, fila, semente="forró", cota_gastou=1, cota_restam=93,
    )


class TestNenhumIdDeCaixaVazaParaOFundador:
    def test_o_texto_nao_tem_id_solto(self, texto: str) -> None:
        achados = rel.regex_dos_ids().findall(texto)
        assert not achados, (
            f"o relatório do fundador tem id de caixa: {sorted(set(achados))}. "
            "O id é o endereço que a IA usa para abrir a linha do CSV; o que "
            "se lê é a coluna `nome`."
        )

    def test_a_regex_dos_ids_PEGA_um_id_de_verdade(self) -> None:
        """⚠️ A asserção acima vale ZERO se a regex não casar nada. Quatro ids
        reais, nas formas em que eu de fato os escrevi ao fundador."""
        r = rel.regex_dos_ids()
        for amostra in ("a etapa LB decide", "passou por F1b e O2", "caixa B4"):
            assert r.search(amostra), f"a regex não achou id em {amostra!r}"

    def test_os_ids_de_uma_letra_NAO_disparam_em_portugues(self) -> None:
        """`A`, `R` e `Z` são ids. Sem a âncora "caixa", eles disparariam em
        "R$ 100", no artigo "a" e em qualquer sigla — e um lint que grita
        sempre é um lint que se desliga."""
        r = rel.regex_dos_ids()
        for limpo in ("custou R$ 100", "a fila saiu curta", "de A a Z sem erro"):
            assert not r.search(limpo), f"falso positivo em {limpo!r}"


class TestONomeVemDoMapa:
    def test_cada_caixa_que_rodou_aparece_com_o_nome_do_csv(self, texto: str) -> None:
        mapa = rel.le_caixas()
        for cid in ("R", "F1c", "B4", "O2"):
            # O começo do nome, não o nome inteiro: `_corta` trunca na palavra
            # para caber na coluna. O que se prende é a PROCEDÊNCIA (o texto
            # vem do CSV), não o recorte.
            inicio = rel._corta(mapa[cid]["nome"], 40).rstrip("…")
            assert inicio in texto, (
                f"a caixa {cid} rodou e o nome do CSV ({inicio!r}) não está no "
                "relatório — alguém voltou a compor o rótulo à mão"
            )

    def test_as_caixas_que_nao_rodaram_sao_declaradas(self, texto: str) -> None:
        """Metade do diagnóstico: uma fila servida do banco não passa pelas
        caixas que julgam, então o que está nela foi decidido ao salvar."""
        mapa = rel.le_caixas()
        assert "NÃO RODARAM" in texto
        inicio = rel._corta(mapa["LB"]["nome"], 40).rstrip("…")
        assert inicio in texto, (
            "a caixa que decide o artista não rodou e o relatório não disse"
        )
        assert "no dia em que foi salvo" in texto, (
            "o relatório não explica que a fila foi decidida ao salvar — é "
            "metade do diagnóstico"
        )


class TestNaoHaNota:
    @pytest.mark.parametrize("simbolo", ["✅", "❌", "⚠️", "🔴", "🟢"])
    def test_sem_simbolo_de_veredito(self, texto: str, simbolo: str) -> None:
        assert simbolo not in texto, (
            f"{simbolo} é veredito, e o rastro não julga — ele localiza. "
            '"13 das 20 e os títulos das outras 7" é fato; "⚠️ 13/20" é nota.'
        )

    @pytest.mark.parametrize("palavra", ["nota ", "score", "baseline", "piso de"])
    def test_sem_vocabulario_de_regua(self, texto: str, palavra: str) -> None:
        assert palavra not in texto.lower(), f"{palavra!r} é régua"

    def test_a_fracao_vem_com_denominador_E_nomes(self, texto: str) -> None:
        """⚠️ A ASSERÇÃO OLHA A LINHA SEGUINTE, não "está no texto".

        A primeira versão deste teste procurava o título em todo o corpo
        depois do grupo — e passava com a lista de títulos apagada, porque
        "AS 3 QUE TOCARAM" lá embaixo sempre tem os nomes. Um teste que passa
        com o defeito posto é o defeito que este arquivo existe para pegar.
        """
        assert "2 das 3" in texto, "a fração perdeu o denominador"
        linhas = texto.splitlines()
        rotulo = rel._EM_PORTUGUES[rel._SEM]
        i = next((n for n, ln in enumerate(linhas) if rotulo in ln), -1)
        assert i >= 0, "o grupo das não-decididas não foi declarado"
        seguinte = linhas[i + 1] if i + 1 < len(linhas) else ""
        assert "Falamansa" in seguinte, (
            "a contagem do grupo não é seguida dos TÍTULOS — é exatamente o "
            f'"canone 0.33" que o fundador recusou. Linha seguinte: {seguinte!r}'
        )


class TestAsPerguntasDoFundador:
    def test_a_repeticao_lista_os_artistas(self, texto: str) -> None:
        assert "Xote da Alegria" in texto
        assert "×2" in texto, "o grupo repetido não diz quantas vezes"

    def test_a_repeticao_de_GRAVACAO_usa_a_chave_do_banco(self, texto: str) -> None:
        """⚠️ ESTE TESTE MUDOU DE PERGUNTA, e o motivo é o conserto.

        Antes ele exigia a frase "dobra mais que isto" — a declaração de que
        o relatório SUB-contava repetição. Essa limitação acabou: a pergunta
        "a mesma canção?" passou a ser do modelo (ver
        `TestAMesmaCancaoEmGravacoesDiferentes`), e a chave do banco ficou
        com a pergunta que ela responde bem: a mesma GRAVAÇÃO duas vezes.
        """
        assert "a mesma gravação:" in texto

    def test_a_faixa_sem_ficha_lida_nao_vira_sem_veredito(self) -> None:
        """⚠️ A DISTINÇÃO QUE EU IA PERDER: uma faixa que entrou pela caixa que
        COMPLETA a fila nunca passou pela leitura da ficha. Chamá-la de "sem
        veredito" atribui ao banco uma resposta que ele não deu."""
        e = envelope("Forró Pesado", "Trio Nordestino", vid="v9")
        funil = _funil([("B5", 1, {})])
        texto = rel.relatorio(
            funil, [e], semente="forró", cota_gastou=0, cota_restam=99,
        )
        assert rel._EM_PORTUGUES[rel._NAO_LIDA] in texto
        assert rel._EM_PORTUGUES[rel._SEM] not in texto, (
            "chamou de 'nunca decidiu' uma faixa que nem foi perguntada"
        )

    def test_as_servidas_sao_listadas_com_titulo(self, texto: str) -> None:
        assert "AS 3 QUE TOCARAM" in texto
        for titulo in ("Asa Branca", "Xote da Alegria"):
            assert titulo in texto


class TestATerceiraPergunta:
    """"Sem cover nem karaokê?" vem do funil, como as outras duas."""

    def test_as_marcadas_sao_nomeadas(self) -> None:
        a = envelope("Asa Branca (cover)", "Banda Tributo", vid="c1")
        b = envelope("Asa Branca", "Luiz Gonzaga", vid="c2")
        funil = _funil([
            ("N5", 0, {a.id: "nao_canta", b.id: "admitida"}),
            ("Z", 0, {e.id: "admitida" for e in (a, b)}),
        ])
        texto = rel.relatorio(funil, [a, b], semente="forró", cota_gastou=0, cota_restam=99)
        assert "cover e karaokê:" in texto
        assert "1 marcadas" in texto
        assert "Banda Tributo" in texto, "marcou e não disse QUAL — é fração sem nome"

    def test_quando_a_etapa_nao_roda_o_relatorio_diz(self) -> None:
        """Silêncio leria como "não há cover", que é uma afirmação que o
        relatório não pode fazer — a etapa simplesmente não correu."""
        e = envelope("Asa Branca", "Luiz Gonzaga", vid="c3")
        texto = rel.relatorio(_funil([("R", 0, {e.id: "admitida"})]), [e],
                              semente="forró", cota_gastou=0, cota_restam=99)
        assert "não rodou nesta visita" in texto

    def test_e_do_genero_e_declarada_como_AUSENTE(self) -> None:
        """⚠️ A pergunta que o fundador fez e que a ferramenta NÃO responde.
        Omitir em silêncio deixaria o relatório parecer completo; dizer que
        falta é o que mantém o julgamento com quem lê os títulos."""
        e = envelope("Asa Branca", "Luiz Gonzaga", vid="c4")
        texto = rel.relatorio(_funil([("B4", 0, {e.id: "famosa"})]), [e],
                              semente="forró", cota_gastou=0, cota_restam=99)
        assert "é do gênero?" in texto and "julga o ARTISTA" in texto


class TestAMesmaCancaoEmGravacoesDiferentes:
    """⚠️ A MENTIRA QUE ESTE BLOCO CONSERTA.

    Numa estação de `forró` o relatório imprimiu "nenhuma música servida duas
    vezes" enquanto 16 das 21 vagas eram DUAS canções, cada uma em oito
    gravações. O fundador leu os títulos e viu; a ferramenta não.

    A causa: a chave do banco inclui o ARTISTA (ela serve para ler o veredito
    de fama daquela gravação), e gravações diferentes têm artistas diferentes.

    ⚠️ E QUEM DECIDE É O MODELO, não uma regra de texto. Medido em sete casos
    difíceis: a regra acertou 3 (juntou "A Volta da Asa Branca" com "Asa
    Branca" e juntou um medley); o modelo acertou 7.
    """

    def test_as_duas_perguntas_sao_SEPARADAS(self, texto: str) -> None:
        assert "2. TEM MÚSICA REPETIDA?" in texto, "falta o bloco da duplicação"
        assert "a mesma gravação:" in texto, (
            "as duas perguntas vivem no bloco 2, mas seguem DISTINTAS: "
            "a mesma canção em gravações diferentes × a mesma gravação. "
            "Juntá-las numa só foi o que fez o relatório mentir."
        )

    def test_sem_resposta_do_modelo_diz_NAO_PERGUNTADO(self, cena) -> None:
        """⚠️ O SILÊNCIO NÃO PODE LER COMO "não há" — foi exatamente essa
        confusão que entregou um relatório falso ao fundador."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=None,
        )
        assert "não perguntado" in texto
        assert "nenhuma canção aparece" not in texto

    def test_com_grupos_lista_os_ARTISTAS(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[("xote da alegria", fila[:2])],
        )
        assert "×2" in texto
        assert "Falamansa" in texto, "o grupo tem contagem e não tem os nomes"

    def test_o_grupo_vazio_diz_que_o_modelo_NAO_achou(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[],
        )
        assert "o modelo não achou" in texto

    def test_o_nucleo_tira_o_artista_do_titulo(self) -> None:
        """O agrupamento de candidatos é texto; a DECISÃO é do modelo."""
        assert rel._nucleo_do_titulo("Falamansa - Xote da Alegria", "Falamansa") == (
            "xote da alegria"
        )


class TestOModeloNomeiaOQueFalta:
    """A pergunta do CONJUNTO — e a FONTE dela, que o fundador corrigiu.

    ⚠️ A VERSÃO ANTERIOR USAVA A TAG DO LAST.FM e foi recusada:

        "como voce sabe o que falta? (...) saber o que falta não é restringir
         demais? a estrategia de fama pelo llm não é suficiente?"

    Duas coisas erradas, e ele nomeou as duas: a tag `forro` lista Lady Gaga,
    então não sabe de fama; e uma lista fixa de músicas é régua, que não existe
    para qawwali nem para o próximo pedido do mundo. Quem responde agora é
    `musicas_do_modelo.musicas_nomeadas` — o dono da pergunta, que já estava no
    código com um único chamador e nunca era usado para diagnosticar.
    """

    def test_nomeia_o_que_FALTA_pelo_MODELO(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            nomeadas=[("Luiz Gonzaga", "Asa Branca"),
                      ("Dominguinhos", "Eu Só Quero Um Xodó")],
        )
        assert "Asa Branca" in texto
        assert "não há lista" in texto, (
            "a seção precisa declarar que a resposta é do modelo, por pedido"
        )

    def test_a_fonte_NUNCA_e_a_tag_do_lastfm(self, cena) -> None:
        """⚠️ A asserção que impede a fonte recusada de voltar."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            nomeadas=[("Luiz Gonzaga", "Asa Branca")],
        )
        assert "TAG do Last.fm" not in texto
        assert "a cena lista" not in texto, (
            "voltou a comparar com a lista da tag — a fonte que o fundador recusou"
        )

    def test_declara_quando_NAO_perguntou(self, cena) -> None:
        """"Não perguntei" nunca se imprime como "não falta nada"."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            nomeadas=None,
        )
        assert "não perguntado nesta corrida" in texto

    def test_sem_nada_faltando_diz_que_a_fila_tem_todas(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            nomeadas=[("Falamansa", "Xote da Alegria")],
        )
        assert "a fila tem todas" in texto


class TestAsQuatroPerguntasDoFundador:
    """Os quatro blocos, numerados, nas palavras dele (2026-11-21 11:25):

        "o que me interessa é só musica famosa? sem duplicacao? e em que ponto
         do processo deu o erro e se alterar ele traz impacto bom ou ruim em
         outras buscas, e se a correcao nao é overfitting."

    Antes disto as respostas estavam em TRÊS comandos e ele tinha de juntá-las
    de cabeça. Daí: "nao entendi nada, analize pifia, o modo como voce retornou
    o texto pra mim nao significa nada."
    """

    def test_os_quatro_blocos_aparecem_numerados(self, texto: str) -> None:
        for bloco in ("1. SÃO TODAS MÚSICAS FAMOSAS?", "2. TEM MÚSICA REPETIDA?",
                      "3. ONDE O APP DECIDIU ISSO"):
            assert bloco in texto, f"falta o bloco {bloco!r}"

    def test_na_ordem_em_que_ele_perguntou(self, texto: str) -> None:
        pos = [texto.index(b) for b in ("1. SÃO TODAS", "2. TEM MÚSICA REPETIDA",
                                        "3. ONDE O APP")]
        assert pos == sorted(pos), "os blocos saíram fora da ordem das perguntas"

    def test_o_bloco_3_localiza_pelo_NOME_da_caixa_e_copia_o_sintoma(self, cena) -> None:
        """⚠️ Nem id de caixa, nem prosa minha: o nome e o sintoma vêm do CSV."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[("xote da alegria", fila[:2])],
        )
        assert "Tira as repetidas" in texto, "o bloco 3 não nomeou a caixa"
        assert "A mesma música duas vezes na fila." in texto, (
            "o sintoma não foi COPIADO do CSV"
        )

    def test_o_bloco_4_diz_o_ALCANCE(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[("xote da alegria", fila[:2])],
        )
        assert "muda só esta busca" in texto or "muda a lista de TODO MUNDO" in texto, (
            "o relatório não disse o que acontece se mexer ali"
        )

    def test_o_bloco_4_nomeia_a_IRMA_quando_existe(self, cena) -> None:
        """A pergunta que faltou nas TRÊS reversões de ordenação."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[("xote da alegria", fila[:2])],
            alcance={"F1b": "home/ordenacao.py:_uma_vaga_por_musica"},
        )
        assert "a mesma decisão é tomada em OUTRO lugar" in texto
        assert "consertar um só não resolve" in texto

    def test_sem_achado_os_blocos_3_e_4_dizem_que_nao_ha(self) -> None:
        """Silêncio leria como "não localizei", que é diferente de "nada a
        localizar". Fixture limpo: uma faixa, reconhecida, sem repetição.
        """
        e = envelope("Asa Branca", "Luiz Gonzaga", vid="lim1")
        funil = _funil([
            ("R", 0, {e.id: "admitida"}),
            ("B4", 0, {e.id: "famosa"}),
            ("N5", 0, {e.id: "admitida"}),
        ])
        texto = rel.relatorio(funil, [e], semente="forró",
                              cota_gastou=0, cota_restam=99, cancoes=[])
        assert "não acharam problema" in texto


class TestOEstadoNaoARespostaDoModelo:
    """⚠️ O DEFEITO QUE ESTA CLASSE PRENDE. O relatório imprimia "o modelo
    reconhece 20 das 21" e o fundador recusou:

        "voce colocou o que o modelo faz, nao o estado atual"

    Aquele número é o veredito LIDO DO BANCO, carimbado dias antes. Medido:
    das 43 linhas `famosa` do banco local, 13 estão fora do topo do catálogo
    do próprio artista e 7 têm `rank = -1`. O banco já se contradiz.
    """

    def _fatos(self, fila, *, verdict="famosa", rank=1, listeners=1000):
        from hearqa_ai.home.discovery import fame

        return {
            fame.chave_de(e).sk: {
                "verdict": verdict, "rankNoArtista": rank,
                "listeners": listeners, "julgadaEm": 1763000000,
            }
            for e in fila
        }

    def test_o_banco_que_CONTRADIZ_e_nomeado_com_o_rank(self, cena) -> None:
        funil, fila = cena
        fatos = self._fatos(fila, rank=168, listeners=None)
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos,
        )
        assert "é OUTRA gravação" in texto
        assert "168ª mais ouvida" in texto, "disse que é outra e não disse por quê"
        assert "Falamansa" in texto, "contou e não nomeou — é fração sem nome"

    def test_fora_da_tabela_e_dito_em_portugues(self, cena) -> None:
        """`rank = -1` é `track_quality.MISSING_FROM_TABLE`: o artista TEM
        tabela e esta gravação não está nela. "-1" não se lê."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila, rank=-1),
        )
        assert "não está entre as músicas deste artista" in texto
        assert "-1" not in texto, "imprimiu o número cru"

    def test_sem_rank_a_faixa_ABSTEM(self, cena) -> None:
        """⚠️ A INVARIANTE DA ABSTENÇÃO. Sem posição gravada, a faixa não entra
        nem em "sustenta" nem em "contradiz" — "não sei" não é "não"."""
        _, fila = cena
        fatos = self._fatos(fila, rank=None)
        sust, contra = rel.o_banco_sustenta(fila, fatos)
        assert not sust and not contra, (
            "faixa sem rank foi classificada; o estado ausente nunca pontua "
            "abaixo do pior estado conhecido"
        )

    def test_o_topo_do_catalogo_SUSTENTA(self, cena) -> None:
        _, fila = cena
        sust, contra = rel.o_banco_sustenta(fila, self._fatos(fila, rank=2))
        assert len(sust) == len(fila) and not contra

    def test_nao_ha_piso_de_ouvintes(self, cena) -> None:
        """⚠️ RÉGUA REJEITADA QUATRO VEZES. Ouvintes baixo NÃO contradiz:
        Amália Rodrigues tem 30.239 e é canônica. Só a POSIÇÃO no catálogo
        do próprio artista decide."""
        _, fila = cena
        sust, contra = rel.o_banco_sustenta(
            fila, self._fatos(fila, rank=1, listeners=12)
        )
        assert len(sust) == len(fila) and not contra, (
            "um número baixo de ouvintes virou veto — é o piso que vira "
            "filtro de idioma (Amália Rodrigues tem 30.239 e é canônica)"
        )

    def test_o_veredito_funda_nao_entra_em_nenhum_lado(self, cena) -> None:
        _, fila = cena
        sust, contra = rel.o_banco_sustenta(fila, self._fatos(fila, verdict="funda"))
        assert not sust and not contra


class TestQualGravacaoOCatalogoPrefere:
    """O sinal que o banco já tinha e ninguém usava: `nomeMusica` agrupa as
    gravações da mesma composição, e dentro do grupo o rank separa a de
    referência da intrusa (1 contra 168)."""

    def test_agrupa_pela_composicao_e_mostra_o_rank(self) -> None:
        a = envelope("Xote da Alegria - Clipe Oficial", "Falamansa", vid="p1")
        b = envelope("FalaMansa • Xote da Alegria • VERSÃO FORROZINHO",
                     "Luiz Poderoso Chefão", vid="p2")
        from hearqa_ai.home.discovery import fame

        fatos = {
            fame.chave_de(a).sk: {"nomeMusica": "Xote da Alegria",
                                  "rankNoArtista": 1, "listeners": 126092},
            fame.chave_de(b).sk: {"nomeMusica": "Xote da Alegria",
                                  "rankNoArtista": 168, "listeners": None},
        }
        pares = rel.por_composicao([a, b], fatos)
        assert len(pares) == 1
        nome, itens = pares[0]
        assert nome == "Xote da Alegria"
        assert [r for _e, r, _o in itens] == [1, 168], (
            "o grupo não está ordenado pela preferência do catálogo"
        )

    def test_numeros_identicos_sao_declarados(self) -> None:
        """`MTG O Xote das Meninas` herdou rank 6 e 71.116 ouvintes da
        original: a mesma linha de catálogo sob chaves diferentes."""
        a = envelope("O Xote das Meninas", "Luiz Gonzaga", vid="q1")
        b = envelope("MTG O Xote das Meninas", "Luiz Gonzaga", vid="q2")
        from hearqa_ai.home.discovery import fame

        fatos = {
            fame.chave_de(x).sk: {"nomeMusica": "O Xote das Meninas",
                                  "rankNoArtista": 6, "listeners": 71116}
            for x in (a, b)
        }
        funil = _funil([("R", 0, {a.id: "admitida", b.id: "admitida"})])
        texto = rel.relatorio(
            funil, [a, b], semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos,
        )
        assert "MESMO registro de catálogo" in texto

    def test_sem_nomeMusica_nao_agrupa(self) -> None:
        """Abstenção: sem o nome do catálogo, não há grupo a afirmar."""
        a = envelope("Asa Branca", "Luiz Gonzaga", vid="r1")
        b = envelope("Asa Branca (Ao Vivo)", "Elba Ramalho", vid="r2")
        assert rel.por_composicao([a, b], {}) == []


class TestOPortaoDeTextoNaoVolta:
    """⚠️ O AVISO DO FUNDADOR, PRESO EM TESTE:

        "cuidado pra nao transforma isso demais em programacao e ficar sem
         llm bom"

    A versão anterior só perguntava ao modelo quando os dois títulos
    compartilhavam uma PALAVRA (`set(a) & set(b)`). Medido contra seis pares
    reais, ele cegava dois:

        川の流れのように × Kawa no Nagare no You ni   CEGO
        My Way × Comme d'habitude                     CEGO

    Economizava 79% das perguntas (158 em vez de 741) e cegava exatamente os
    casos não anglófonos. A economia volta a tentar; este teste é o que impede.
    """

    def test_a_transliteracao_CHEGA_ao_juiz(self) -> None:
        """Mesma música, escritas diferentes: zero palavra em comum."""
        import asyncio
        from unittest.mock import AsyncMock, patch

        a = envelope("川の流れのように", "美空ひばり", vid="j1")
        b = envelope("Kawa no Nagare no You ni", "Hibari Misora", vid="j2")
        with patch(
            "hearqa_ai.shared.mesma_musica.mesma_composicao",
            new=AsyncMock(return_value=True),
        ) as juiz:
            asyncio.run(rel.mesma_cancao_pelo_modelo([a, b], {}))
        assert juiz.await_count >= 1, (
            "o juiz não foi perguntado: um portão de texto voltou e cegou a "
            "transliteração"
        )

    def test_o_titulo_traduzido_CHEGA_ao_juiz(self) -> None:
        import asyncio
        from unittest.mock import AsyncMock, patch

        a = envelope("My Way", "Frank Sinatra", vid="t1")
        b = envelope("Comme d'habitude", "Claude François", vid="t2")
        with patch(
            "hearqa_ai.shared.mesma_musica.mesma_composicao",
            new=AsyncMock(return_value=True),
        ) as juiz:
            asyncio.run(rel.mesma_cancao_pelo_modelo([a, b], {}))
        assert juiz.await_count >= 1

    def test_o_catalogo_dispensa_a_pergunta(self) -> None:
        """A peneira que FICOU não é de texto: mesmo `nomeMusica` já é
        resposta do catálogo, e não gasta pergunta."""
        import asyncio
        from unittest.mock import AsyncMock, patch

        from hearqa_ai.home.discovery import fame

        a = envelope("Xote da Alegria (DVD)", "Falamansa", vid="c1")
        b = envelope("Xote da Alegria - Clipe", "Falamansa", vid="c2")
        fatos = {
            fame.chave_de(x).sk: {"nomeMusica": "Xote da Alegria"}
            for x in (a, b)
        }
        with patch(
            "hearqa_ai.shared.mesma_musica.mesma_composicao",
            new=AsyncMock(return_value=True),
        ) as juiz:
            grupos = asyncio.run(rel.mesma_cancao_pelo_modelo([a, b], fatos))
        assert juiz.await_count == 0, "gastou pergunta onde o catálogo já sabia"
        assert len(grupos) == 1 and len(grupos[0][1]) == 2

    def test_a_resposta_e_cacheada_por_par(self) -> None:
        """Sem cache, a mesma pergunta dá respostas diferentes: `tag_fits`
        mediu `True, False, True, False, False` em cinco chamadas idênticas."""
        import asyncio
        from unittest.mock import AsyncMock, patch

        fila = [
            envelope("Asa Branca", "Luiz Gonzaga", vid="x1"),
            envelope("Asa Branca (Ao Vivo)", "Elba Ramalho", vid="x2"),
            envelope("Asa Branca - Remaster", "Gal Costa", vid="x3"),
        ]
        with patch(
            "hearqa_ai.shared.mesma_musica.mesma_composicao",
            new=AsyncMock(return_value=False),
        ) as juiz:
            asyncio.run(rel.mesma_cancao_pelo_modelo(fila, {}))
        pares = {tuple(sorted(c.args)) for c in juiz.await_args_list}
        assert len(pares) == juiz.await_count, (
            "o mesmo par foi perguntado duas vezes — o cache não está valendo"
        )


class TestODecimalDoBancoNaoQuebraOTexto:
    """⚠️ A PRIMEIRA CORRIDA REAL MORREU NUM TRACEBACK. O armazenamento guarda
    número como `Decimal`, e `f"{Decimal('6'):3d}"` levanta
    `ValueError: invalid format string`. O relatório é o que o fundador lê:
    um traceback ali é pior que um número errado.
    """

    def test_rank_como_Decimal_e_formatado(self) -> None:
        from decimal import Decimal

        from hearqa_ai.home.discovery import fame

        a = envelope("Xote da Alegria", "Falamansa", vid="d1")
        b = envelope("Xote da Alegria VERSÃO", "Canal", vid="d2")
        fatos = {
            fame.chave_de(a).sk: {"verdict": "famosa", "nomeMusica": "Xote da Alegria",
                                  "rankNoArtista": Decimal("1"),
                                  "listeners": Decimal("126092")},
            fame.chave_de(b).sk: {"verdict": "famosa", "nomeMusica": "Xote da Alegria",
                                  "rankNoArtista": Decimal("168"), "listeners": None},
        }
        funil = _funil([("R", 0, {a.id: "admitida", b.id: "admitida"})])
        texto = rel.relatorio(
            funil, [a, b], semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos,
        )
        assert "168ª mais ouvida" in texto

    def test_rank_ilegivel_ABSTEM_em_vez_de_quebrar(self) -> None:
        from hearqa_ai.home.discovery import fame

        e = envelope("Asa Branca", "Luiz Gonzaga", vid="d3")
        fatos = {fame.chave_de(e).sk: {"verdict": "famosa", "rankNoArtista": "n/d"}}
        sust, contra = rel.o_banco_sustenta([e], fatos)
        assert not sust and not contra


class TestNaoEscritoParaMaquinaLer:
    """⚠️ A TERCEIRA RECUSA PELO MESMO MOTIVO. O fundador leu a saída e disse:

        "nao entendi nada, parece que foi feita pra maquinas lerem"

    "o banco sustenta", "fora da tabela", "rank 168", "ESCRITA", "LEITURA" e
    "a mesma pergunta vive em" são palavras MINHAS — jargão do código vazando
    para quem não lê código. Este teste é o que impede a volta delas.
    """

    @pytest.mark.parametrize("jargao", [
        "o banco sustenta", "o banco contradiz", "fora da tabela",
        "rank ", "ESCRITA ·", "LEITURA ·", "sem veredito (",
        "a mesma pergunta também vive em", "nomeMusica", "rankNoArtista",
        "song_key", "sk=", "veredito diz famosa",
    ])
    def test_sem_jargao_de_codigo(self, cena, jargao: str) -> None:
        """Com fichas do banco, que é o caminho onde o jargão aparecia."""
        from hearqa_ai.home.discovery import fame

        funil, fila = cena
        fatos = {
            fame.chave_de(e).sk: {
                "verdict": "famosa", "rankNoArtista": 168,
                "listeners": None, "julgadaEm": 1763000000,
                "nomeMusica": "Xote da Alegria",
            }
            for e in fila
        }
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos, alcance={"F1b": "home/ordenacao.py:_uma_vaga_por_musica"},
            cancoes=[("xote da alegria", fila[:2])],
        )
        assert jargao not in texto, (
            f"{jargao!r} é jargão de código: quem lê isto não lê código"
        )

    def test_diz_o_que_a_posicao_SIGNIFICA(self, cena) -> None:
        """Um número de posição sozinho não se lê. "a 168ª mais ouvida deste
        artista" se lê."""
        from hearqa_ai.home.discovery import fame

        funil, fila = cena
        fatos = {
            fame.chave_de(e).sk: {"verdict": "famosa", "rankNoArtista": 168,
                                  "julgadaEm": 1763000000}
            for e in fila
        }
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos,
        )
        assert "mais ouvida deste artista" in texto

    def test_o_nome_de_arquivo_nunca_chega_ao_fundador(self, cena) -> None:
        """`home/ordenacao.py:_uma_vaga_por_musica` é endereço para a IA."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[("xote da alegria", fila[:2])],
            alcance={"F1b": "home/ordenacao.py:_uma_vaga_por_musica"},
        )
        assert ".py" not in texto, "um caminho de arquivo vazou para o relatório"


class TestOEmpateNaoEscolheAVersaoErrada:
    """⚠️ A PRIMEIRA CORRIDA MARCOU A VERSÃO ERRADA COMO A CONHECIDA.

    "MTG O Xote das Meninas" herdou a posição 6 da gravação original — as duas
    são a mesma linha de catálogo sob chaves diferentes. Ordenando só pela
    posição, elas empatam, e o empate caía para quem chegasse primeiro: o
    relatório apontou o MTG com "esta →". Apontar a versão errada como a
    conhecida é pior que não apontar nada.
    """

    def test_no_empate_vence_o_titulo_mais_curto(self) -> None:
        from hearqa_ai.home.discovery import fame

        mtg = envelope("MTG O Xote das Meninas", "Luiz Gonzaga", vid="m1")
        orig = envelope("O Xote das Meninas", "Luiz Gonzaga", vid="m2")
        fatos = {
            fame.chave_de(x).sk: {"nomeMusica": "O Xote das Meninas",
                                  "rankNoArtista": 6, "listeners": 71116}
            for x in (mtg, orig)
        }
        # o MTG vem PRIMEIRO na fila, que é o caso que falhou
        pares = rel.por_composicao([mtg, orig], fatos)
        assert len(pares) == 1
        _nome, itens = pares[0]
        assert itens[0][0].id == orig.id, (
            "o empate apontou a versão com embalagem como a conhecida"
        )

    def test_a_marca_vai_para_a_gravacao_certa(self) -> None:
        from hearqa_ai.home.discovery import fame

        mtg = envelope("MTG O Xote das Meninas", "Luiz Gonzaga", vid="m3")
        orig = envelope("O Xote das Meninas", "Luiz Gonzaga", vid="m4")
        fatos = {
            fame.chave_de(x).sk: {"nomeMusica": "O Xote das Meninas",
                                  "rankNoArtista": 6}
            for x in (mtg, orig)
        }
        funil = _funil([("R", 0, {mtg.id: "admitida", orig.id: "admitida"})])
        texto = rel.relatorio(
            funil, [mtg, orig], semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos,
        )
        linhas = [ln for ln in texto.splitlines() if "esta →" in ln]
        assert linhas, "nenhuma gravação foi apontada como a conhecida"
        assert "MTG" not in linhas[0], (
            f"apontou a versão com embalagem: {linhas[0]!r}"
        )

    @pytest.mark.parametrize("musica,artista,embalada", [
        ("Bohemian Rhapsody", "Queen",
         "Bohemian Rhapsody (Official Video Remastered)"),
        ("川の流れのように", "美空ひばり", "川の流れのように (Live at NHK Hall 1989)"),
        ("Uma Casa Portuguesa", "Amália Rodrigues",
         "Uma Casa Portuguesa - Ao Vivo no Olympia"),
        ("Allah Hoo", "Nusrat Fateh Ali Khan",
         "Allah Hoo Allah Hoo (Remix Version) | Full Audio"),
    ])
    def test_a_regra_vale_FORA_do_forro(
        self, musica: str, artista: str, embalada: str
    ) -> None:
        """⚠️ A PROVA DE QUE NÃO É OVERFIT. O desempate foi achado num caso de
        forró, e uma regra que só vale na cena que a motivou é overfit — foi o
        que o fundador perguntou: *"isso é overfitting?"*.

        O código não cita cena, artista nem número: compara dois comprimentos
        de título. Aqui ele é exercitado em japonês, português europeu e
        qawwali, com a gravação embalada chegando PRIMEIRO em todos.
        """
        from hearqa_ai.home.discovery import fame

        nua = envelope(musica, artista, vid="n1")
        com_embalagem = envelope(embalada, artista, vid="n2")
        fatos = {
            fame.chave_de(e).sk: {"nomeMusica": musica, "rankNoArtista": 1}
            for e in (nua, com_embalagem)
        }
        pares = rel.por_composicao([com_embalagem, nua], fatos)
        assert pares, f"não agrupou {musica!r}"
        assert pares[0][1][0][0].id == nua.id, (
            "a regra do desempate só funciona na cena que a motivou"
        )


class TestOPlacarFechaORelatorio:
    """⚠️ O PROCESSO TERMINA COM O ESTADO, não com prosa. O fundador:

        "o processo tem que terminar com o status atual famosas e repetidas x/20"

    Antes o relatório acabava na lista das que tocaram, e para saber como a
    estação estava era preciso somar de cabeça o bloco 1 com o bloco 2.
    """

    def _fatos(self, fila, rank=1):
        from hearqa_ai.home.discovery import fame

        return {
            fame.chave_de(e).sk: {"verdict": "famosa", "rankNoArtista": rank,
                                  "julgadaEm": 1763000000}
            for e in fila
        }

    def test_o_placar_e_a_ULTIMA_coisa(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
        )
        assert "COMO ESTÁ A ESTAÇÃO" in texto
        assert texto.index("COMO ESTÁ A ESTAÇÃO") > texto.index("QUE TOCARAM"), (
            "o placar veio antes da lista — ele fecha o relatório"
        )

    def test_as_duas_linhas_tem_DENOMINADOR(self, cena) -> None:
        """"x/20", não "x". Uma fração sem denominador é rumor."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
        )
        assert f"famosas    {len(fila)}/{len(fila)}" in texto
        assert f"repetidas  0/{len(fila)}" in texto

    def test_conta_as_VAGAS_repetidas_e_quantas_cancoes(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila),
            cancoes=[("xote da alegria", fila[:2])],
        )
        assert f"repetidas  2/{len(fila)}" in texto
        assert "1 canção ocupando 2 vagas" in texto

    def test_sem_resposta_do_modelo_o_placar_DECLARA(self, cena) -> None:
        """⚠️ Imprimir "0 repetidas" sem ter perguntado é dizer que conferiu —
        o erro que custou uma análise inteira."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=None,
        )
        assert "repetidas  não perguntado" in texto
        assert "repetidas  0/" not in texto
        assert "None" not in texto, "'não perguntei' saiu como número"

    def test_com_o_modelo_caido_o_placar_avisa(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
            modelo_caiu=["recording_judge"],
        )
        assert "este placar está incompleto" in texto

    def test_o_placar_diz_quantas_FALTAM_para_fechar(self, cena) -> None:
        """Não é só o placar: é o que falta.

        ⚠️ Com ALGUMA famosa, as outras "não são a gravação conhecida" — isso é
        uma afirmação e o app julgou. Com ZERO, o texto muda para "o app nunca
        julgou", porque afirmar sem ter julgado foi o defeito que a corrida do
        fado revelou.
        """
        from hearqa_ai.home.discovery import fame

        funil, fila = cena
        fatos = self._fatos(fila, rank=168)
        # ⚠️ DUAS FAIXAS DO FIXTURE DOBRAM NA MESMA CHAVE (as duas gravações de
        # "Xote da Alegria"), então pôr rank 1 na última deixa 2 boas de 3.
        fatos[fame.chave_de(fila[-1]).sk]["rankNoArtista"] = 1
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=fatos, cancoes=[],
        )
        assert f"famosas    1/{len(fila)}" in texto
        assert "não são a gravação conhecida" in texto

    def test_sem_as_fichas_o_placar_diz_que_NAO_conferiu(self, cena) -> None:
        """Sem as fichas do banco, o número é o que o app marcou — e o placar
        não pode apresentar isso como se fosse o estado."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            cancoes=[],
        )
        assert "sem as fichas do banco para conferir" in texto

    def test_o_placar_nao_tem_nota_nem_simbolo(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila, rank=168), cancoes=[("x", fila[:2])],
        )
        placar = texto[texto.index("COMO ESTÁ A ESTAÇÃO"):]
        for simbolo in ("✅", "❌", "⚠️", "🔴", "🟢"):
            assert simbolo not in placar, f"{simbolo} no placar é nota"
        assert "score" not in placar.lower()


class TestOPlacarMostraAntesEDepois:
    """⚠️ O PEDIDO: *"quero o antes e depois do placar no final da execucao"*.

    O placar de uma corrida é gravado fora do repo e lido na seguinte. Sem
    corrida anterior não há antes, e o cabeçalho diz isso em vez de fingir que
    o número de hoje é um resultado.
    """

    def _fatos(self, fila, rank=1):
        from hearqa_ai.home.discovery import fame

        return {
            fame.chave_de(e).sk: {"verdict": "famosa", "rankNoArtista": rank,
                                  "julgadaEm": 1763000000}
            for e in fila
        }

    def test_com_antes_imprime_a_seta(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
            antes={"vagas": 20, "famosas": 11, "repetidas": 9, "cancoes": 3,
                   "conferido": True, "quando": "21/11 18:30"},
        )
        assert "ANTES → DEPOIS" in texto
        assert f"11/20 → {len(fila)}/{len(fila)}" in texto
        assert f"9/20 → 0/{len(fila)}" in texto
        assert "21/11 18:30" in texto, "não diz de quando é o antes"

    def test_sem_antes_declara_que_e_a_primeira(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[], antes=None,
        )
        assert "primeira corrida" in texto
        assert "→" not in texto.split("COMO ESTÁ A ESTAÇÃO")[1], (
            "inventou uma seta sem ter o antes"
        )

    def test_antes_sem_resposta_do_modelo_nao_vira_zero(self, cena) -> None:
        """⚠️ O lado ausente não compara. Anunciar '9 → 0' quando o antes era
        'não perguntei' é a mentira que §4.14 registra."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
            antes={"vagas": 20, "famosas": 11, "repetidas": None,
                   "cancoes": None, "conferido": True},
        )
        assert f"não perguntado → 0/{len(fila)}" in texto

    def test_conta_o_placar_separa_zero_de_nao_perguntei(self, cena) -> None:
        _, fila = cena
        grupos, _n = rel.famosas(_funil([("B4", 0, {})]), fila)
        sem_pergunta = rel.conta_o_placar(fila, grupos, None, [], None)
        com_zero = rel.conta_o_placar(fila, grupos, [], [], None)
        assert sem_pergunta["repetidas"] is None
        assert com_zero["repetidas"] == 0, (
            "zero e 'não perguntei' colapsaram no mesmo valor"
        )

    def test_o_placar_gravado_e_lido_de_volta(self, tmp_path, monkeypatch) -> None:
        """O fio inteiro: gravar numa corrida, ler na seguinte."""
        ra = _modulo("rastro")
        monkeypatch.setattr(ra, "_PLACARES", tmp_path)
        assert ra.le_o_placar_anterior("forró") is None
        ra.grava_o_placar("forró", {"vagas": 20, "famosas": 13, "repetidas": 7,
                                    "cancoes": 3, "conferido": True})
        lido = ra.le_o_placar_anterior("forró")
        assert lido and lido["famosas"] == 13 and lido["repetidas"] == 7
        assert "quando" in lido, "não carimbou a data, e o antes fica sem idade"

    def test_ler_placar_corrompido_nao_derruba(self, tmp_path, monkeypatch) -> None:
        """Um comparador que derruba a medição é pior que não comparar."""
        ra = _modulo("rastro")
        monkeypatch.setattr(ra, "_PLACARES", tmp_path)
        ra._arquivo_do_placar("forró").write_text("{isto não é json", encoding="utf-8")
        assert ra.le_o_placar_anterior("forró") is None

    def test_cada_semente_tem_o_seu_placar(self, tmp_path, monkeypatch) -> None:
        ra = _modulo("rastro")
        monkeypatch.setattr(ra, "_PLACARES", tmp_path)
        ra.grava_o_placar("forró", {"vagas": 20, "famosas": 13, "repetidas": 7})
        ra.grava_o_placar("fado", {"vagas": 20, "famosas": 0, "repetidas": 5})
        assert ra.le_o_placar_anterior("forró")["famosas"] == 13
        assert ra.le_o_placar_anterior("fado")["famosas"] == 0


class TestOPlacarExplicaPorQueParou:
    """⚠️ Uma fila de 11 com 20 vagas NÃO é defeito desde 2026-11-22 — *"podemos
    retornar menos de 20 musicas (...) mas o que trazer precisa ser famoso e sem
    repeticao"*. Sem esta explicação, quem lê conta 11 de 20 e lê como falha.
    """

    def _fatos(self, fila, verdict="famosa", rank=1):
        from hearqa_ai.home.discovery import fame

        return {
            fame.chave_de(e).sk: {"verdict": verdict, "rankNoArtista": rank,
                                  "julgadaEm": 1763000000}
            for e in fila
        }

    def test_acima_do_piso_diz_que_PREFERIU_fila_curta(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[], alvo=20, piso=2,
        )
        assert f"entregou {len(fila)} de 20" in texto
        assert "preferiu fila curta a fila ruim" in texto

    def test_abaixo_do_piso_diz_que_COMPLETOU(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[], alvo=20, piso=8,
        )
        assert "abaixo do mínimo de 8" in texto
        assert "completou com o que havia" in texto

    def test_zero_por_falta_de_JULGAMENTO_le_diferente(self, cena) -> None:
        """⚠️ O caso do fado: 20 faixas no banco e nenhuma julgada. "Zero
        porque medimos e não há" e "zero porque não medimos" são estados
        diferentes, e confundi-los é dizer que a cena não tem música famosa."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="fado", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila, verdict=None), cancoes=[], alvo=20, piso=8,
        )
        assert "nunca julgou as faixas" in texto
        assert "não é" in texto and "não há música famosa aqui" in texto

    def test_com_a_fila_cheia_diz_que_entregou(self, cena) -> None:
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[], alvo=len(fila), piso=2,
        )
        assert f"entregou as {len(fila)} que o pedido pediu" in texto

    def test_sem_alvo_nao_inventa_explicacao(self, cena) -> None:
        """O relatório é chamado sem `alvo` em teste e em uso antigo: ele não
        pode afirmar nada sobre um número que não recebeu."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[],
        )
        assert "entregou" not in texto

    def test_zero_famosas_nao_AFIRMA_que_nao_sao(self, cena) -> None:
        """⚠️ A CORRIDA DO FADO IMPRIMIU UMA MENTIRA: "20 não são a gravação
        conhecida", quando o app nunca as julgou. Afirmar que não são é dizer
        que conferiu."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="fado", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila, verdict=None), cancoes=[], alvo=20, piso=8,
        )
        assert "o app nunca julgou" in texto
        assert "não são a gravação conhecida" not in texto, (
            "afirmou que não são, sem ter julgado"
        )

    def test_mais_faixas_que_vagas_nao_diz_entregou_as_20(self, cena) -> None:
        """⚠️ A CORRIDA DO FORRÓ IMPRIMIU "entregou as 20" com 21 faixas. A que
        já tocava entra na fila sem ocupar vaga."""
        funil, fila = cena
        texto = rel.relatorio(
            funil, fila, semente="forró", cota_gastou=0, cota_restam=99,
            fatos=self._fatos(fila), cancoes=[], alvo=len(fila) - 1, piso=2,
        )
        assert "mais a que já tocava" in texto
        assert f"entregou as {len(fila) - 1} que o pedido pediu" not in texto
