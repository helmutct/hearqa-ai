"""As quatro fases existem como AGENTES, não como parágrafos numa skill.

⚠️ POR QUE ESTE ARQUIVO EXISTE. O fundador pediu agentes separados três vezes:

    "talvez deva ter um agente maior na engenharia pra rever o projeto todo
     sob a otica do problema e solucao, provavelmente nossos agentes e
     estrategia de analize sao pobres"

    "[aqui pode haver um agente pra re-avaliar os risco e como mitiga-los]
     [aqui pode ter um agente que reconfere todo o processo]
     [aqui outro agente pra garantir nao regressao e nao overffiting]"

    "voce pode querer re-estruturar em fases, eu ja falei varias vezes de
     agentes separados: analize, e outros e voce segue nao fazendo nada"

E eu escrevia parágrafos dizendo que um agente PODERIA auditar, sem nunca
lançar nenhum. Um parágrafo numa skill é um passo que eu preciso lembrar de
executar; um arquivo em `.claude/agents/` é um agente que existe.

A separação não é burocracia: quem analisa tem pressa de consertar, e quem
propõe tem investimento na proposta. A fase 3 existe porque um subagente achou,
nesta base, que o `router.py` alegava um limitador de taxa que ele não
importava — achou porque não tinha a hipótese.
"""

from __future__ import annotations

import pathlib

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2].parent
_AGENTES = _RAIZ / ".claude" / "agents"

#: Nome do arquivo → (o que a fase entrega, o que ela NÃO pode fazer).
_FASES = {
    "hea-fase1-analise": ("problema", "propor conserto"),
    "hea-fase2-conserto": ("CONSERTO", "implementar"),
    "hea-fase3-auditor": ("SOBREVIVE", "propor conserto"),
    "hea-fase4-regressao": ("mutação", "mudar código"),
}


@pytest.mark.parametrize("nome", sorted(_FASES))
def test_a_fase_existe_como_arquivo_de_agente(nome: str) -> None:
    """Um parágrafo numa skill é um passo a lembrar; um agente é um agente."""
    assert (_AGENTES / f"{nome}.md").is_file(), (
        f"{nome} não existe em .claude/agents/ — voltou a ser parágrafo"
    )


@pytest.mark.parametrize("nome", sorted(_FASES))
def test_o_frontmatter_nomeia_a_fase_e_descreve_quando_usar(nome: str) -> None:
    texto = (_AGENTES / f"{nome}.md").read_text(encoding="utf-8")
    assert texto.startswith("---\n"), f"{nome} sem frontmatter"
    cabeca = texto.split("---")[1]
    assert f"name: {nome}" in cabeca, f"{nome}: o `name` não bate com o arquivo"
    assert "description:" in cabeca
    assert "Use " in cabeca or "use " in cabeca, (
        f"{nome}: a descrição não diz QUANDO usar, então ninguém a escolhe"
    )


@pytest.mark.parametrize("nome", sorted(_FASES))
def test_cada_fase_declara_o_que_NUNCA_faz(nome: str) -> None:
    """⚠️ A PROIBIÇÃO É O QUE SEPARA AS FASES. Sem ela, a fase 1 propõe
    conserto e a 3 reescreve a proposta — e aí não há fases, há uma só."""
    texto = (_AGENTES / f"{nome}.md").read_text(encoding="utf-8")
    assert "NUNCA" in texto, f"{nome} não diz o que não pode fazer"
    _entrega, proibido = _FASES[nome]
    assert proibido.lower() in texto.lower(), (
        f"{nome} não proíbe {proibido!r}, que é o que o separa da fase vizinha"
    )


def test_a_fase_2_PROPOE_conserto() -> None:
    """⚠️ O ERRO QUE CUSTOU UMA SESSÃO. Eu apliquei "quem analisa não propõe
    conserto" à ferramenta inteira e entreguei diagnóstico sem conserto. O
    fundador: *"se voce nao propor concerto voce nao serve pra nada"*. A regra
    separa as FASES; a fase 2 existe para propor.
    """
    texto = (_AGENTES / "hea-fase2-conserto.md").read_text(encoding="utf-8")
    assert "PROPOR É O SEU TRABALHO" in texto
    assert "CONSERTO:" in texto, "a fase 2 não tem campo de conserto na saída"
    assert "RISCO:" in texto, "propôs conserto e não nomeia o risco"


def test_a_fase_2_recusa_regua_e_aquecimento() -> None:
    """As duas recusas que mais voltaram nesta base."""
    texto = (_AGENTES / "hea-fase2-conserto.md").read_text(encoding="utf-8")
    for proibido in ("Régua", "piso de ouvintes", "cron", "pré-aquec"):
        assert proibido.lower() in texto.lower(), f"não recusa {proibido!r}"


def test_a_fase_4_exige_mercado_nao_anglofono() -> None:
    """Toda regra de texto que ganhou em inglês perdeu em outra escrita."""
    texto = (_AGENTES / "hea-fase4-regressao.md").read_text(encoding="utf-8")
    assert "não anglófona" in texto or "não anglófono" in texto
    assert "mutar.py" in texto, "a fase 4 não roda mutação"
    assert "à mão" in texto, (
        "não exige o mutante conferido à mão — `mutar.py` já reportou 'morreu' "
        "para uma remoção que deixava a suíte verde"
    )


def test_a_skill_do_conserto_aponta_para_os_quatro() -> None:
    """A skill é a entrada; se ela não nomeia os agentes, ninguém os lança."""
    skill = (_RAIZ / ".claude" / "skills" / "hea-consertar" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    for nome in _FASES:
        assert nome in skill, f"a skill não aponta para {nome}"
    assert "um por vez, na ordem" in skill.lower(), (
        "a skill não diz que as fases são sequenciais"
    )


def test_a_skill_registra_que_o_diagnostico_CABE_num_prompt() -> None:
    """⚠️ O PEDIDO ORIGINAL DO FUNDADOR, e eu nunca mostrei a prova:
    *"o ideal seria se tudo pudesse couber em um prompt, hoje a ia nao
    consegue entender o app"*. Cabe: 34 KB. O motor tem 28 mil linhas e nunca
    vai caber — o mapa é o que torna o diagnóstico possível.
    """
    skill = (_RAIZ / ".claude" / "skills" / "hea-consertar" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "8 mil tokens" in skill
    assert "28 mil linhas" in skill, (
        "não registra o que NÃO cabe, que é metade da resposta"
    )


def test_a_fase_4_termina_com_o_placar() -> None:
    """⚠️ O PEDIDO, nas palavras do fundador: *"o processo tem que terminar com
    o status atual famosas e repetidas x/20"*. Uma fase que termina em prosa de
    auditoria deixa quem lê somando de cabeça.
    """
    texto = (_AGENTES / "hea-fase4-regressao.md").read_text(encoding="utf-8")
    assert "COMO ESTÁ CADA ESTAÇÃO" in texto
    assert "famosas" in texto and "repetidas" in texto
    assert "não somado à mão" in texto, (
        "o placar tem de vir do rodapé da ferramenta, não da minha soma"
    )
    assert "não perguntado" in texto, (
        "não exige declarar quando o modelo calou — `0` ali afirma que conferiu"
    )


@pytest.mark.parametrize("nome", sorted(_FASES))
def test_cada_fase_ensina_as_DUAS_cotas(nome: str) -> None:
    """⚠️ O FUNDADOR PERGUNTOU SE AS REGRAS ESTÃO FÁCEIS DE ENTENDER, e a
    medição disse não: a palavra "colheita" não aparecia em nenhum dos 4
    agentes nem nas 2 skills, e uma skill ensinava que cota é um recurso único
    — mandando PARAR com 10.000 unidades disponíveis.

    Essa lacuna, e não um bug, é o que produziu 160 canais nunca visitados.
    """
    texto = (_AGENTES / f"{nome}.md").read_text(encoding="utf-8")
    assert "10.000" in texto, f"{nome} não ensina o segundo balde"
    assert "29×" in texto or "29x" in texto, f"{nome} não diz o quanto é barato"
    assert "só alcança canal" in texto, (
        f"{nome} não diz a limitação que explica os 160 canais"
    )
    assert "é a ESCRITA" in texto, (
        f"{nome} não diz que o custo que importa é a escrita, não a cota"
    )
    assert "NÃO é motivo para parar" in texto, (
        f"{nome} deixa quem lê parar com um balde cheio na mão"
    )


def test_a_fase_1_mede_contra_O_CRITERIO_e_nao_contra_20() -> None:
    """⚠️ O critério virou *"piso de 8 a 20 famosas sem repetição"*. Uma fila de
    12 boas PASSA; uma de 20 com 8 repetições FALHA. Sem isto escrito, a análise
    reporta "13 de 21" como defeito."""
    texto = (_AGENTES / "hea-fase1-analise.md").read_text(encoding="utf-8")
    assert "8 e 20" in texto or "8 a 20" in texto
    assert "piso" in texto.lower()
    assert "TRÊS causas" in texto, (
        "não ensina que zero tem três causas — reggae (2 canções em 6 "
        "gravações), fado (nunca julgado) e maracatu (pool raso) pedem "
        "consertos opostos"
    )


def test_a_fase_2_sabe_que_INDICE_e_POOL_sao_dois_lugares() -> None:
    """⚠️ Custou uma sessão: a colheita trouxe 70 linhas ao índice e o placar
    não mudou, porque a fila lê do pool."""
    texto = (_AGENTES / "hea-fase2-conserto.md").read_text(encoding="utf-8")
    assert "ÍNDICE E POOL SÃO DOIS LUGARES" in texto
    assert "só a busca" in texto, "não diz que o pool é escrito só pela busca"
    assert "86%" in texto, (
        "não diz por que forçar o índice na fila é pior — ele é 86% faixa funda"
    )


def test_a_fase_4_nao_le_placar_parado_como_fracasso() -> None:
    texto = (_AGENTES / "hea-fase4-regressao.md").read_text(encoding="utf-8")
    assert "piso de 8" in texto
    assert "a fila lê do POOL" in texto, (
        "não avisa que um conserto de colheita não move o placar na mesma "
        "corrida"
    )


def test_a_fase_2_sabe_qual_ferramenta_traz_ARTISTA_NOVO() -> None:
    """⚠️ TRÊS FERRAMENTAS E SÓ UMA TRAZ ARTISTA NOVO. Medido no fado: a
    varredura de fama levou a cena de 0 para 2 e parou, porque Amália, Mariza
    e Ana Moura têm ZERO linhas no índice. Nenhuma varredura alcança quem nunca
    entrou — só a busca, e ela custa do balde escasso."""
    texto = (_AGENTES / "hea-fase2-conserto.md").read_text(encoding="utf-8")
    assert "SÓ UMA TRAZ ARTISTA NOVO" in texto
    assert "fama_sweep" in texto and "harvest_sweep" in texto
    assert "zero linhas" in texto.lower(), (
        "não cita a medição que prova o limite das varreduras"
    )
