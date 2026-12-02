"""Famosa é o que as pessoas reconhecem HOJE — e idade não é prova.

O FUNDADOR OLHOU A FILA E RECUSOU, DUAS VEZES
=============================================
Primeiro ele apontou quatro faixas de `anos 80` como não famosas. Eu fui medir
o Last.fm e ia reportá-las como obscuras — então ele avisou: *"cuidado com
numeros do last.fm, as vezes mentem"*. Verifiquei FORA do app e as três tinham
sido sucessos reais de 1985: `Absyntho — Lobo` foi tema de novela da Globo,
`Dr. Silvana — Eh! Oh!` *"um enorme sucesso em todas as rádios do Brasil"*,
`Rádio Taxi — Um Amor de Verão` o clássico da banda.

Eu as declarei famosas. **E ele recusou de novo:** *"ainda assim nao acho que
sejam famosas"*.

Ele está certo, e o prompt é que estava incompleto: ele perguntava se *"uma
pessoa reconheceria"*, sem HOJE. Um sucesso de rádio de 1985 que ninguém mais
toca passava.

⚠️ AS DUAS LINHAS ANDAM JUNTAS, e separá-las quebra os dois lados. Medido em 5
rodadas sobre 10 clássicos de 8 culturas e 6 faixas de cauda:

    sem "today"   clássicos 10,10,8,9,10    cauda que passou 4,0,4,0,0
    com "today"   clássicos 10,10,10,10,10  cauda que passou 0,0,0,0,1

O prompt antigo era instável nas DUAS pontas: aprovava os quatro sucessos
mortos E apagava `Allah Hoo` duas vezes e `Funiculì Funiculà` uma.

⚠️ E "AGE IS NOT EVIDENCE" É O QUE IMPEDE UM FILTRO DE DÉCADA. Sem ela,
"ainda se canta hoje" leria como "é recente", e isso apagaria Amália
Rodrigues (1950s), Carlos Gardel (1935), Luiz Gonzaga (1947) e Cartola (1976)
— canônicos justamente por serem antigos.

⚠️ NENHUMA CONTAGEM, E A MEDIÇÃO É O ARGUMENTO. O Last.fm contradizia nos dois
sentidos: 26 ouvintes para o clássico de uma banda, 510.487 para outro hit da
mesma década e do mesmo país. Contagem mede penetração do Last.fm num mercado;
a pergunta é de RECONHECIMENTO. Ver `decisoes-medidas §4.44`.
"""

from __future__ import annotations

from hearqa_ai.shared import reconhecimento


class TestAPerguntaEDeHOJE:
    def test_o_prompt_pergunta_sobre_hoje(self):
        assert "TODAY" in reconhecimento._PROMPT, (
            "o prompt voltou a perguntar só 'uma pessoa reconheceria', sem "
            "HOJE — e aí um sucesso de rádio de 1985 que ninguém mais toca "
            "passa como famosa"
        )

    def test_e_pede_o_que_AINDA_e_reconhecido(self):
        assert "STILL widely recognised" in reconhecimento._PROMPT, (
            "a instrução de saída deixou de pedir o que AINDA é reconhecido"
        )

    def test_e_recusa_o_que_foi_hit_e_nao_e_mais(self):
        assert "charted once" in reconhecimento._PROMPT, (
            "o prompt não diz mais que um hit de um ano só, que ninguém mais "
            "toca, NÃO é reconhecido hoje"
        )


class TestIdadeNaoEProva:
    """⚠️ A metade que impede o filtro de década."""

    def test_o_prompt_diz_que_idade_nao_e_prova(self):
        assert "AGE IS NOT EVIDENCE" in reconhecimento._PROMPT, (
            "sem esta linha, 'ainda se canta hoje' lê como 'é recente' e "
            "apaga Amália Rodrigues, Carlos Gardel, Luiz Gonzaga e Cartola"
        )

    def test_e_da_exemplos_ANTIGOS_que_contam(self):
        """Os exemplos são o que ensina o modelo a não cortar por década."""
        p = reconhecimento._PROMPT
        assert "Por una Cabeza" in p and "Asa Branca" in p, (
            "os exemplos de clássico antigo saíram do prompt"
        )


class TestNadaDeContagem:
    """⚠️ A catraca contra a régua que esta base recusou quatro vezes."""

    def test_o_prompt_nao_tem_piso_de_ouvintes(self):
        p = reconhecimento._PROMPT.casefold()
        proibidos = ("listener", "scrobble", "play count", "playcount",
                     "at least", "more than", "fewer than", "threshold")
        achados = [x for x in proibidos if x in p]
        assert not achados, (
            f"o prompt carrega {achados} — contagem mede penetração do "
            "Last.fm num mercado, não reconhecimento. Medido: 26 ouvintes "
            "para o clássico de uma banda e 510.487 para outro hit da mesma "
            "década"
        )

    def test_o_prompt_nao_tem_numero_cravado(self):
        import re

        numeros = re.findall(r"\b\d{2,}\b", reconhecimento._PROMPT)
        # As décadas nos exemplos são permitidas; qualquer outro número não.
        assert set(numeros) <= {"1930"}, (
            f"o prompt carrega números {numeros} — um piso disfarçado"
        )

    def test_a_cultura_decide_e_nao_o_pais(self):
        """O que mantém o app multicultural: nunca tratar idioma, país ou
        gênero como prova."""
        p = reconhecimento._PROMPT
        assert "Never treat a language, a country or a genre as evidence" in p
