"""A revisão pega o que eu errei — cada regra provada com o erro que aconteceu.

⚠️ UM LINT QUE NUNCA FICA VERMELHO É UM LINT QUE NÃO EXISTE. Cada teste aqui
alimenta o `revisa.py` com uma linha que eu DE FATO escrevi nesta sessão, e
exige a queixa. O caso que importa é `test_pega_a_varredura`: aquela frase
chegou ao fundador, com a regra contra ela escrita por mim uma hora antes.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RAIZ / "scripts"))


def _modulo(nome: str):
    caminho = _RAIZ / "scripts" / f"{nome}.py"
    spec = importlib.util.spec_from_file_location(nome, caminho)
    assert spec and spec.loader, caminho
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


rev = _modulo("revisa")

#: Uma proposta COMPLETA e limpa. Os testes a sujam numa linha só, para que a
#: queixa que aparece seja atribuível àquela linha e a nenhuma outra.
LIMPA = """CAIXA: LB,LB,Last.fm · quem canta esta gravação?,Last.fm,escrita no banco
IRMÃ: `_ordem_confirmada` responde a mesma pergunta na escrita; as duas mudam juntas
CONSERTO: conferir o artista também sobre o que já está salvo, não só no que chega
ANTES: forró 21 títulos · k-pop 20 títulos · fado 14 títulos — guardados
DEPOIS: forró 20 títulos · k-pop 20 títulos · fado 14 títulos
REVISÃO: sem id de caixa no texto do fundador; medido nos 3 mercados
"""


def _sujando(secao: str, linha_nova: str) -> str:
    """A proposta limpa com UMA linha trocada."""
    fora = []
    for linha in LIMPA.splitlines():
        fora.append(f"{secao} {linha_nova}" if linha.startswith(secao) else linha)
    return "\n".join(fora)


class TestAPropostaLimpaPassa:
    def test_sem_queixa(self) -> None:
        """⚠️ SE ESTE FALHAR, TODOS OS OUTROS VALEM ZERO: um lint que reprova
        tudo não discrimina nada."""
        assert rev.revisa(LIMPA) == []


class TestOErroQueChegouAoFundador:
    def test_pega_a_varredura(self) -> None:
        """O erro nº 1 desta sessão, verbatim.

        Eu havia escrito "NUNCA cron, NUNCA pré-aquecimento" no FAÇA/NÃO FAÇA
        e, uma hora depois, repeti a conclusão de um agente sem conferir. O
        fundador: *"esse app nunca faz warm, a gestão do banco é orgânica das
        buscas… imagine colocar música de todos os estilos e buscas do mundo?
        levaria décadas? isso é overfit"*.
        """
        texto = _sujando("CONSERTO:", "conserta-se rodando a varredura, não mexendo na seleção")
        queixas = rev.revisa(texto)
        assert any("varredura" in q for q in queixas), queixas
        assert any("o mundo tem milhões" in q for q in queixas), (
            "a queixa tem de dizer POR QUÊ, senão quem lê contorna"
        )

    @pytest.mark.parametrize(
        "frase",
        ["um cron diário resolveria", "fazer backfill do rank",
         "pré-aquecer as cenas populares", "um sweep noturno", "warm up do banco"],
    )
    def test_pega_as_outras_formas_de_encher_a_dedo(self, frase: str) -> None:
        assert rev.revisa(_sujando("CONSERTO:", frase)), frase

    @pytest.mark.parametrize("legitima", ["o cronograma do refil", "sincroniza a letra"])
    def test_nao_dispara_em_palavra_legitima(self, legitima: str) -> None:
        """`cron` dentro de "cronograma" e "sincroniza" não é aquecimento."""
        assert rev.revisa(_sujando("CONSERTO:", legitima)) == [], legitima


class TestOVocabularioQueOFundadorNaoLe:
    def test_pega_id_de_caixa(self) -> None:
        texto = _sujando("CONSERTO:", "a caixa F1b não viu as duas como a mesma música")
        assert any("id de caixa" in q for q in rev.revisa(texto))

    def test_a_linha_copiada_do_csv_e_isenta(self) -> None:
        """A linha `CAIXA:` começa pelo id — é a cópia do mapa, endereço para
        a IA. Reprová-la obrigaria a mutilar a cópia."""
        assert rev.revisa(LIMPA) == []

    def test_a_linha_da_funcao_e_isenta(self) -> None:
        texto = LIMPA + "função: station_pool.py:_com_artista_resolvido (caixa LB)\n"
        assert rev.revisa(texto) == []

    @pytest.mark.parametrize("marca", ["⚠️ 13 de 20 são famosas", "❌ repetiu", "nota 0.33"])
    def test_pega_veredito(self, marca: str) -> None:
        assert any("veredito" in q for q in rev.revisa(_sujando("CONSERTO:", marca)))


class TestARegua:
    @pytest.mark.parametrize(
        "frase",
        ["exigir pelo menos 50 mil ouvintes", "um piso de audiência",
         "acima de 200 faixas no pool", "comparar com a baseline"],
    )
    def test_pega_a_regua(self, frase: str) -> None:
        assert any("régua" in q for q in rev.revisa(_sujando("CONSERTO:", frase))), frase

    def test_o_vocabulario_nao_divergiu_do_teste_do_ciclo(self) -> None:
        """⚠️ DOIS LUGARES COM A MESMA REGRA DIVERGEM. O teste do ciclo vigia o
        mapa; este vigia a minha prosa. Se as listas se separarem, uma frase
        reprovada num lugar passa no outro."""
        from tests.docs.test_o_ciclo_nao_propoe_overfit import _CHEIRO_DE_REGUA

        assert set(_CHEIRO_DE_REGUA) <= set(rev.REGUA), (
            f"o `revisa.py` não cobre {set(_CHEIRO_DE_REGUA) - set(rev.REGUA)}"
        )

    def test_os_nomes_nao_divergiram_do_teste_do_ciclo(self) -> None:
        from tests.docs.test_o_ciclo_nao_propoe_overfit import _NOMES_DAS_MEDICOES

        assert set(_NOMES_DAS_MEDICOES) == set(rev.NOMES)


class TestONomeProprioSoNoConserto:
    def test_pega_nome_no_conserto(self) -> None:
        """Erro que eu cometi no mapa: "pedir canônico para Metallica seria
        trocar o pedido" — a regra passou a citar um artista."""
        texto = _sujando("CONSERTO:", "tratar Metallica como exceção no teto por artista")
        assert any("nome" in q and "metallica" in q.lower() for q in rev.revisa(texto))

    def test_nome_em_ANTES_e_medicao_nao_overfit(self) -> None:
        """Em `ANTES:`/`DEPOIS:` o nome é o dado: *"corta os 3 Shanghai e
        mantém os 21 do Xangai real"* é a medição que justifica o mecanismo."""
        texto = _sujando("ANTES:", "forró: 3 Shanghai e 21 Xangai · fado 14 títulos")
        assert rev.revisa(texto) == []


class TestAsSecoesObrigatorias:
    def test_irma_vazia_reprova(self) -> None:
        """A pergunta que faltou nas três correções revertidas."""
        texto = _sujando("IRMÃ:", "")
        queixas = rev.revisa(texto)
        assert any("IRMÃ" in q for q in queixas)
        assert any("num ramo só" in q for q in queixas), (
            "a queixa tem de lembrar POR QUE a irmã importa"
        )

    @pytest.mark.parametrize("secao", ["CAIXA:", "CONSERTO:", "ANTES:", "DEPOIS:", "REVISÃO:"])
    def test_secao_faltando_reprova(self, secao: str) -> None:
        texto = "\n".join(ln for ln in LIMPA.splitlines() if not ln.startswith(secao))
        assert any(secao in q for q in rev.revisa(texto))


class TestAReguaEmPROSA:
    """⚠️ O ERRO DE HOJE, que o vocabulário de régua NÃO pegava.

    Eu não escrevi "piso de ouvintes" — escrevi uma comparação de ouvintes
    seguida de "logo não é famosa". Mesma régua, em forma de argumento, e
    espalhada por duas linhas. O Last.fm mede scrobbles e erra nos DOIS
    sentidos; a medição está em `docs/decisoes-medidas.md §4.11`.

    ⚠️ E OS NÚMEROS NÃO SE REPETEM AQUI DE PROPÓSITO. Eu citei a contagem
    cinco vezes nesta sessão — inclusive nas frases em que a criticava — e o
    fundador perguntou por quê. Um número escrito num arquivo que eu releio é
    um convite a repeti-lo; a medição mora num lugar só, e se lê de lá.
    """

    def test_pega_contagem_usada_para_decidir_fama(self) -> None:
        texto = _sujando(
            "CONSERTO:",
            "tem 3.637 ouvintes contra 110.272 do Asa Branca, logo não é famosa",
        )
        queixas = rev.revisa(texto)
        assert any("scrobbles" in q for q in queixas), queixas
        assert any("perguntas.py fama" in q for q in queixas), (
            "a queixa tem de dizer QUAL comando responde a pergunta certa"
        )

    def test_pega_mesmo_o_argumento_QUEBRADO_em_duas_linhas(self) -> None:
        """A primeira versão olhava linha a linha e deixava passar: o número
        numa linha, a conclusão na seguinte."""
        texto = LIMPA.replace(
            "CONSERTO: conferir o artista também sobre o que já está salvo, não só no que chega",
            "CONSERTO: a música tem 3.637 ouvintes contra 110.272 da outra,\n"
            "  logo não é conhecida e deve sair",
        )
        assert any("scrobbles" in q for q in rev.revisa(texto))

    def test_contagem_em_ANTES_e_MEDICAO_e_passa(self) -> None:
        """⚠️ A METADE QUE IMPEDE O LINT DE REPROVAR TUDO. Em `ANTES:` um
        número de ouvintes é o dado medido, não um argumento sobre fama."""
        texto = _sujando("ANTES:", "forró 21 títulos · Xangai tem 3.637 ouvintes")
        assert rev.revisa(texto) == [], rev.revisa(texto)

    def test_contagem_SEM_falar_de_fama_passa(self) -> None:
        """"Gastou 2 buscas, restam 76" tem número e não é régua."""
        texto = _sujando("CONSERTO:", "contar quantas views a API devolve por página")
        assert rev.revisa(texto) == [], rev.revisa(texto)
