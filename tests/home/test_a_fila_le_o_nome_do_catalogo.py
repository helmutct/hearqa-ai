"""A fila lê o nome que o MODELO já resolveu, em vez de adivinhar do título.

O SINAL QUE O APP JÁ PAGOU E A FILA NÃO LIA
===========================================
`vereditos_de` grava `nomeMusica` junto com o veredito de fama: o modelo
(`shared/nome_real.py`) propõe o nome como um catálogo o escreve, e a proposta
só vence se tiver MAIS ouvintes que a nossa leitura — propor e verificar.
Medido no banco local, **422 das 446 linhas** já têm o campo.

`scripts/relatorio.py` já lia isso, com estas palavras: *"O SINAL QUE O BANCO
JÁ TINHA E NINGUÉM USAVA"*. **Era por isso que o relatório VIA a repetição que
a fila não via** — duas respostas para a mesma pergunta, a armadilha da IRMÃ.

O QUE `artist_of` ERRA, E POR QUE NÃO É CONSERTÁVEL COM REGRA
=============================================================
`artist_of` lê o prefixo do título (`"Artista - Música"`), e a convenção
INVERTE. Medido no pool vivo de classic rock:

    título                                        artist_of devolve
    Fly Like An Eagle - Steve Miller Band (1976)  "Fly Like An Eagle"   ← a CANÇÃO
    Steve Miller Band Ft Joe Satriani "- Fly…"    "Live Music HD"       ← o CANAL
    1964 Animals - The House Of The Rising Sun    "1964 Animals"

A guarda existente usa o CANAL para desempatar, e aqui não alcança: o canal é
`MetalGuruMessiah`. Resultado: a mesma canção contava como quatro diferentes.

⚠️ E O DETECTOR DE TEXTO REPROVA, medido: "o nome do artista está no
vocabulário de canções do pool?" dá **17 suspeitas nos 5 pools e só 3 reais** —
`America`, `Steve Miller Band`, `Carlos Paredes`, `Verdes Anos` são artistas de
verdade cujo nome coincide com canção. Seria a quarta regra de texto desta base.

⚠️ O MODELO JÁ RESPONDE, E A RESPOSTA JÁ ESTÁ GRAVADA. Custo da leitura: ZERO
chamadas ao modelo — `fatos_de` é uma leitura que o caminho da fila já faz, e o
nome viaja na mesma linha do veredito.

**ANTES → DEPOIS, nos pools reais:** classic rock 8 → 6 vagas repetidas; as
outras quatro cenas inalteradas. O que sobra está em exatamente 2 gravações por
canção, que é `_VERSOES_POR_MUSICA` permitindo, não o dedupe falhando.
"""

from __future__ import annotations

from collections import Counter

from hearqa_ai.home import ordenacao
from hearqa_ai.home.discovery import fame
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, titulo: str, canal: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=titulo, subtitle=canal,
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


#: Os títulos reais do pool de classic rock, com os canais reais. As três do
#: meio são as que `artist_of` lê errado.
_MESMA_CANCAO = [
    _env("a", "Fly Like An Eagle", "Steve Miller Band"),
    _env("b", "Fly Like An Eagle - Steve Miller Band (1976) FLAC", "MetalGuruMessiah"),
    _env("c", 'Steve Miller Band Ft Joe Satriani "- Fly Like An Eagle -" Live', "Live Music HD"),
    _env("d", "Fly Like An Eagle (acoustic) *RARE* - Steve Miller Band", "MachoCityRadio"),
]


def _nomes_do_indice(envs: list[MediaEnvelope], cancao: str) -> dict[str, str]:
    """O que o índice já guardou: todas estas gravações são a mesma canção."""
    return {fame.chave_de(e).sk: cancao for e in envs}


def _recheio(quantas: int) -> tuple[list[MediaEnvelope], dict[str, str]]:
    """`quantas` canções DIFERENTES, para a fila passar do piso.

    ⚠️ SEM ISTO O TETO NÃO PODE AGIR, e não é defeito: abaixo de
    `policy.PISO_SERVIVEL` a fila degrada de propósito — o fundador prefere
    uma fila repetida a uma fila de duas faixas. Um fixture pequeno mede a
    degradação, não o teto.
    """
    envs = [
        _env(f"r{i}", f"Banda {i} - Cancao {i}", f"Banda {i}")
        for i in range(quantas)
    ]
    return envs, {
        fame.chave_de(e).sk: f"Cancao {i}" for i, e in enumerate(envs)
    }


class TestOIndiceVenceOPalpiteDoTitulo:
    def test_quatro_gravacoes_da_mesma_cancao_nao_passam_do_teto(self):
        recheio, nomes_recheio = _recheio(10)
        nomes = {
            **_nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle"),
            **nomes_recheio,
        }

        fila = ordenacao._uma_vaga_por_musica(
            _MESMA_CANCAO + recheio, {}, 20, nomes=nomes
        )
        quantas = sum(
            1 for e in fila
            if nomes[fame.chave_de(e).sk] == "Fly Like An Eagle"
        )

        assert quantas <= ordenacao._VERSOES_POR_MUSICA, (
            f"as quatro são a MESMA canção pelo índice, e {quantas} vagas "
            "ficaram com ela — o teto por composição não as reconheceu"
        )

    def test_sem_o_indice_as_quatro_escapam(self):
        """A medida do defeito: sem o nome do catálogo, nada colide."""
        recheio, nomes_recheio = _recheio(10)
        nomes = {
            **_nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle"),
            **nomes_recheio,
        }

        fila = ordenacao._uma_vaga_por_musica(
            _MESMA_CANCAO + recheio, {}, 20, nomes=None
        )
        quantas = sum(
            1 for e in fila
            if nomes[fame.chave_de(e).sk] == "Fly Like An Eagle"
        )

        assert quantas == 4, (
            "sem o índice o dedupe não tem como saber que são a mesma canção "
            "— é exatamente o estado que o conserto corrige"
        )

    def test_cancoes_diferentes_continuam_entrando(self):
        """⚠️ O conserto não pode FUNDIR repertório: cada canção, sua vaga."""
        envs = [
            _env("x", "Steve Miller Band - The Joker", "Steve Miller Band"),
            _env("y", "Steve Miller Band - Rock'n Me", "Steve Miller Band"),
            _env("z", "Steve Miller Band - Jet Airliner", "Steve Miller Band"),
        ]
        nomes = {
            fame.chave_de(envs[0]).sk: "The Joker",
            fame.chave_de(envs[1]).sk: "Rock'n Me",
            fame.chave_de(envs[2]).sk: "Jet Airliner",
        }

        fila = ordenacao._uma_vaga_por_musica(list(envs), {}, 20, nomes=nomes)

        assert len(fila) == 3, (
            "três canções diferentes do mesmo artista são REPERTÓRIO, não "
            "repetição — fundi-las esvaziaria a estação"
        )


class TestAAbstencaoDoIndice:
    def test_linha_sem_nome_decide_como_antes(self):
        """Sem `nomeMusica` a fila não fica cega — cai no caminho antigo."""
        envs = [
            _env("p", "Falamansa - Xote da Alegria", "Falamansa"),
            _env("q", "Falamansa - Xote dos Milagres", "Falamansa"),
        ]
        tabelas = {
            "falamansa": {"xote da alegria": 1, "xote dos milagres": 2},
        }

        fila = ordenacao._uma_vaga_por_musica(list(envs), tabelas, 20, nomes={})

        assert len(fila) == 2, (
            "o índice calado é ABSTENÇÃO: as tabelas de fama ainda decidem, e "
            "estas são duas canções diferentes"
        )

    def test_sem_tabela_e_sem_nome_devolve_o_pool(self):
        fila = ordenacao._uma_vaga_por_musica(
            list(_MESMA_CANCAO), {}, 20, nomes={}
        )
        assert fila == _MESMA_CANCAO, (
            "sem vocabulário nenhum a função abstém — não corta no escuro"
        )

    def test_o_indice_sozinho_ja_decide(self):
        """⚠️ Sem tabela de fama, mas COM o índice, o dedupe tem de funcionar:
        era a condição `if not fame_tables: return pool` que o impedia, e ela
        desligava o conserto exatamente nas gravações de CANAL, que são as que
        não têm tabela."""
        recheio, nomes_recheio = _recheio(10)
        nomes = {
            **_nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle"),
            **nomes_recheio,
        }

        fila = ordenacao._uma_vaga_por_musica(
            _MESMA_CANCAO + recheio, {}, 20, nomes=nomes
        )

        assert len(fila) < len(_MESMA_CANCAO) + len(recheio), (
            "o índice responde sozinho; exigir tabela de fama desligaria o "
            "conserto exatamente nas gravações de canal, que não têm tabela"
        )


class TestACatraca:
    def test_a_sequencia_le_o_indice(self):
        """Se esta chamada sair, a fila volta a adivinhar pelo título — e o
        relatório continua vendo repetição que a fila não vê."""
        import sys

        sys.path.insert(0, "tests")
        from ast_helpers import chama

        assert chama(ordenacao.ordena_a_fila, "nomes_do_catalogo"), (
            "`ordena_a_fila` não lê `fame.nomes_do_catalogo`: o nome que o "
            "modelo resolveu está no banco e a fila está adivinhando"
        )

    def test_os_dois_retornos_passam_o_indice(self):
        """⚠️ A SEXTA OCORRÊNCIA DA ARMADILHA, presa por AST.

        `radio.py` escreve: *"toda regra que decide o CONTEÚDO da fila precisa
        correr nos dois retornos"*. Medido: a sequência recebia `nomes` e
        colapsava "Fly Like An Eagle" em 2 vagas, e a fila servida tinha 4 —
        porque `_ordered` chama `_uma_vaga_por_musica` DIRETO, sem passar por
        `ordena_a_fila`. Toda chamada tem de passar o índice.
        """
        import ast
        import inspect
        import textwrap

        from hearqa_ai.home import radio

        faltam: list[str] = []
        for modulo in (ordenacao, radio):
            arv = ast.parse(
                textwrap.dedent(inspect.getsource(modulo))
            )
            for no in ast.walk(arv):
                if not isinstance(no, ast.Call):
                    continue
                nome = getattr(no.func, "id", None) or getattr(
                    no.func, "attr", None
                )
                if nome != "_uma_vaga_por_musica":
                    continue
                if not any(k.arg == "nomes" for k in no.keywords):
                    faltam.append(
                        f"{modulo.__name__}:{no.lineno}"
                    )

        assert not faltam, (
            f"estas chamadas de `_uma_vaga_por_musica` não passam `nomes`: "
            f"{faltam} — a fila ali volta a adivinhar a canção pelo título, e "
            "o relatório vai ver repetição que a fila não vê"
        )

    def test_o_juiz_unico_usa_o_indice(self):
        """`_cancao_de` é o juiz único das duas metades (laço e reposição);
        o índice tem de entrar NELE, senão as duas divergem outra vez."""
        import ast
        import inspect
        import textwrap

        arv = ast.parse(
            textwrap.dedent(
                inspect.getsource(ordenacao._uma_vaga_por_musica)
            )
        )
        juiz = next(
            n for n in ast.walk(arv)
            if isinstance(n, ast.FunctionDef) and n.name == "_cancao_de"
        )
        nomes_lidos = {
            n.id for n in ast.walk(juiz) if isinstance(n, ast.Name)
        }

        assert "nomes" in nomes_lidos, (
            "`_cancao_de` não olha o índice — então a reposição e o laço "
            "voltam a responder coisas diferentes"
        )


class TestOContratoQueNaoMuda:
    def test_nunca_devolve_vazio(self):
        nomes = _nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle")
        assert ordenacao._uma_vaga_por_musica(
            list(_MESMA_CANCAO), {}, 20, nomes=nomes
        )

    def test_uma_vaga_por_cancao_por_interprete(self):
        """O mesmo intérprete nunca repete a canção, nem com o índice."""
        recheio, nomes_recheio = _recheio(10)
        nomes = {
            **_nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle"),
            **nomes_recheio,
        }
        fila = ordenacao._uma_vaga_por_musica(
            _MESMA_CANCAO + recheio, {}, 20, nomes=nomes
        )
        c = Counter(nomes[fame.chave_de(e).sk] for e in fila)
        assert all(n <= ordenacao._VERSOES_POR_MUSICA for n in c.values())

    def test_abaixo_do_piso_a_degradacao_ainda_roda(self):
        """⚠️ O teto NÃO pode esvaziar uma cena magra. Com só 4 gravações de
        uma canção e nada mais, entregar 2 é pior que entregar 4 — é o piso
        que o fundador pediu: *"piso de 8 a 20 famosas sem repetição"*."""
        nomes = _nomes_do_indice(_MESMA_CANCAO, "Fly Like An Eagle")

        fila = ordenacao._uma_vaga_por_musica(
            list(_MESMA_CANCAO), {}, 20, nomes=nomes
        )

        assert len(fila) == 4, (
            "abaixo do piso a fila degrada de propósito; cortar aqui deixaria "
            "a estação com 2 faixas"
        )
