"""O teto por artista vale no caminho do POOL, não só no das fontes.

POR QUE ISTE ARQUIVO EXISTE — A QUARTA OCORRÊNCIA DA MESMA ARMADILHA
=====================================================================
`radio.py` escreve, na linha ~2672:

    ⚠️ TERCEIRA VEZ desta armadilha neste arquivo — toda regra que decide o
    CONTEÚDO da fila precisa correr nos dois retornos.

E o mesmo bloco afirma que o problema está resolvido: *"a quinta recorrência
não vai acontecer porque não há mais onde esquecer: existe uma sequência, e os
dois caminhos a usam"*. **A afirmação é falsa, e foi medida.**

`ordena_a_fila` — a sequência compartilhada — é chamada em `_completa_do_indice`
(linha ~2125) e em `_completa_a_fila` (~4237). `_do_pool_guardado` vive nas
linhas 2366-2883 e **retorna antes**, então nunca a alcança. Por AST, ele não
chama nenhuma das sete guardas de variedade:

    _uma_musica_por_artista  nao chama      artista_cheio     nao chama
    _uma_vaga_por_musica     nao chama      _cap_por_artista  nao chama
    _quem_toca_hoje          nao chama      _spaced           nao chama
    admit                    nao chama

MEDIDO em `samba`, com o pool SAUDÁVEL (15 artistas distintos em 29 faixas):

    fila servida   20 faixas / 7-10 artistas
    maior artista  9x, 9x, 6x em três corridas   (o teto é 4)

`per_artist_cap = ceil(limit/6) = 4` é calculado e passado em
`build_radio_batch`, mas só `admit` o lê — e `admit` não roda no caminho
quente. O teto existia, estava correto, e não era aplicado onde 46% das
estações são servidas.

⚠️ POR QUE NÃO UM PISO DE VARIEDADE, que foi a minha primeira proposta: o app
já recusou pisos DUAS vezes com medição (`docs/decisoes-medidas.md` §4.1 e
§5.13). Todo piso corta a CAUDA, e a cauda é onde a variedade está — um piso de
score levou uma estação de sertanejo a 5 de 8 Luan Santana. A correção certa
não acrescenta número nenhum: faz o teto que JÁ EXISTE correr nos dois
retornos, que é o que o próprio arquivo prescreve.
"""

from __future__ import annotations

import ast
import inspect

import pytest

from hearqa_ai.home import radio
from hearqa_ai.home.discovery import identity, station_pool
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(vid: str, artista: str) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{vid}", src=vid, title=f"{artista} - Musica {vid}",
        subtitle=artista, durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestOCaminhoDoPoolAplicaOTeto:
    def test_o_pool_chama_o_teto_por_artista(self) -> None:
        """⚠️ POR AST, no ponto de CHAMADA.

        O teto é uma função pura e já testada (`test_os_caps_estao_presos.py`);
        o que faltava era alguém chamá-la aqui. Ancorar por AST porque o nome
        `_cap_por_artista` aparece nos comentários deste bloco — um
        `assert "..." in fonte` passaria com a chamada apagada.
        """
        from tests.ast_helpers import chama

        assert chama(radio._do_pool_guardado, "_cap_por_artista"), (
            "`_do_pool_guardado` não aplica teto por artista. É o caminho que "
            "serve 46% das estações, e sem o teto um artista com catálogo "
            "fundo toma a fila (medido: 9 de 20 Cartola, com o teto em 4)."
        )

    def test_o_teto_usado_e_o_do_PEDIDO_e_nao_um_numero_novo(self) -> None:
        """⚠️ NENHUMA CONSTANTE NOVA — era o ponto da recomendação.

        `per_artist_cap` já é calculado em `build_radio_batch`
        (`ceil(limit/6)`) e viaja no pedido congelado. Inventar um número aqui
        criaria uma segunda verdade para a mesma pergunta, que é o defeito que
        `test_one_rule_per_question` existe para impedir.
        """
        fonte = inspect.getsource(radio._do_pool_guardado)
        arv = ast.parse(fonte)
        usa_do_pedido = any(
            isinstance(n, ast.Attribute) and n.attr == "per_artist_cap"
            for n in ast.walk(arv)
        )
        assert usa_do_pedido, (
            "o teto aplicado no caminho do pool não vem de `b.per_artist_cap` "
            "— um literal aqui é uma segunda verdade para a mesma pergunta"
        )


class TestAsFORMASDeCenaNaoSoUMA:
    """⚠️ A CATRACA ANTI-OVERFIT DESTE ARQUIVO.

    Eu medi o teto em UMA cena (`samba`) e declarei ganho. A memória do projeto
    registra esse erro exato numa sessão anterior: *"corrigi a chave do pool,
    medi no Brasil (1 pool), declarei consertado — `lang_for` conhece 24 países
    e na Islândia, Tailândia e ~170 outros a correção DESLIGAVA"*.

    Então o teste não mede cenas por NOME — mede FORMAS de cena, que é o que
    uma regra tem de atravessar. As quatro abaixo foram escolhidas por serem
    estruturalmente diferentes, não por serem gêneros que existem.

    ⚠️ E FOI ESTA CLASSE QUE ACHOU UM BUG MEU. A forma "pedido por um nome"
    caía de 20 faixas para 4: eu reproduzi o teto sem a guarda de âncora que o
    `Livro.artista_cheio` tem, e criei o defeito que o docstring dele descreve
    — *"capar a âncora responderia 'toca Queen' com duas músicas do Queen"*.
    """

    def test_cena_MAGRA_passa_intacta(self) -> None:
        """3 artistas, 9 faixas (a forma de `qawwali`). O teto não pode cortar
        nada: ninguém abusa."""
        pool = [_env(f"v{i}", f"Ato {i % 3}") for i in range(9)]
        assert len(station_pool._cap_por_artista(pool, 4)) == 9

    def test_cena_FUNDA_com_um_dominante_e_cortada(self) -> None:
        """24 de um + 6 de outros (a forma de `classic rock`). O teto corta o
        topo do dominante e PRESERVA os seis."""
        pool = (
            [_env(f"v{i}", "Dominante") for i in range(24)]
            + [_env(f"w{i}", f"Ato {i}") for i in range(6)]
        )
        saida = station_pool._cap_por_artista(pool, 4)
        assert len({e.subtitle for e in saida}) == 7
        assert sum(1 for e in saida if e.subtitle == "Dominante") == 4

    def test_cena_PLANA_passa_intacta(self) -> None:
        """20 artistas, 1 faixa cada. Nada a cortar."""
        pool = [_env(f"v{i}", f"Ato {i}") for i in range(20)]
        assert len(station_pool._cap_por_artista(pool, 4)) == 20

    def test_estacao_ANCORADA_nao_e_capada(self) -> None:
        """⚠️ O BUG QUE ESTA CLASSE ACHOU, preso no ponto de chamada.

        Quem pede "Cartola" quer Cartola. `admit` exempta a âncora
        explicitamente (`if anchor: return False`); o caminho do pool tem de
        fazer o mesmo, senão o pedido por um nome volta com 4 faixas dele.

        Por AST, porque o que importa é a GUARDA existir no ponto de chamada —
        a função pura não sabe o que é âncora.
        """
        fonte = inspect.getsource(radio._do_pool_guardado)
        arv = ast.parse(fonte)
        protegido = False
        for no in ast.walk(arv):
            if not isinstance(no, ast.If):
                continue
            teste = ast.unparse(no.test)
            if "anchor" not in teste:
                continue
            corpo = ast.unparse(no)
            if "_cap_por_artista" in corpo:
                protegido = True
        assert protegido, (
            "o teto por artista no caminho do pool não está sob uma guarda de "
            "`anchor` — numa estação com nome de artista ele capa o artista "
            "PEDIDO, e 'toca Cartola' volta com 4 faixas de Cartola. "
            "`Livro.artista_cheio` registra esta exceção por escrito."
        )


class TestOEfeitoNaFila:
    """O teto é pura função: testável sem banco, sem rede, sem cota."""

    def test_um_artista_dominante_nao_toma_a_fila(self) -> None:
        """20 faixas de um artista com teto 4: saem 4, não 20."""
        dominante = [_env(f"v{i}", "Ato Dominante") for i in range(20)]
        saida = station_pool._cap_por_artista(dominante, 4)
        assert len(saida) == 4

    def test_a_variedade_do_pool_SOBREVIVE_ao_teto(self) -> None:
        """⚠️ A METADE QUE O PISO QUEBRAVA. Um pool com muitos artistas não
        pode ser encolhido pelo teto — ele corta só o excesso de quem abusa.

        É a diferença entre teto (corta o topo do dominante) e piso (corta a
        cauda, onde os outros artistas estão). §5.13 mediu o piso levando uma
        estação a 5 de 8 Luan Santana.
        """
        variado = [_env(f"v{i}", f"Ato {i}") for i in range(12)]
        saida = station_pool._cap_por_artista(variado, 4)
        assert len(saida) == 12, (
            f"o teto encolheu um pool VARIADO de 12 para {len(saida)} — ele "
            "está cortando a cauda como um piso, não o topo do dominante"
        )

    def test_corta_o_dominante_e_PRESERVA_os_outros(self) -> None:
        """O caso real: um artista fundo mais vários rasos."""
        pool = (
            [_env(f"d{i}", "Ato Fundo") for i in range(15)]
            + [_env(f"o{i}", f"Ato Raso {i}") for i in range(8)]
        )
        saida = station_pool._cap_por_artista(pool, 4)
        por_artista: dict[str, int] = {}
        for e in saida:
            k = identity.artist_key(identity.artist_of(e))
            por_artista[k] = por_artista.get(k, 0) + 1

        assert max(por_artista.values()) <= 4, (
            f"o dominante passou do teto: {por_artista}"
        )
        assert len(por_artista) == 9, (
            f"perdeu artistas: esperado 9 distintos, veio {len(por_artista)}"
        )

    @pytest.mark.parametrize("teto", [1, 2, 4, 6, 99])
    def test_o_teto_e_respeitado_em_qualquer_valor(self, teto: int) -> None:
        """⚠️ A PROPRIEDADE, não a tabela: `per_artist_cap` é derivado de
        `limit`, então ele varia com o pedido e o teste não pode fixar um."""
        pool = [_env(f"v{i}", "Ato Unico") for i in range(30)]
        assert len(station_pool._cap_por_artista(pool, teto)) == min(teto, 30)
