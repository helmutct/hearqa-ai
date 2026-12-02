"""`_Batch` é ESTADO COMPARTILHADO, e é por isso que a ordenação não sai.

⚠️ ESTE ARQUIVO EXISTE PARA IMPEDIR UMA TENTATIVA CEGA. O plano listava um
"Passo 3 (opcional): o módulo de ORDENAÇÃO" — `_ordered` e ~10 auxiliares
exclusivos, *"~1.637 linhas respondendo uma pergunta: em que ordem as músicas
tocam"* — e a proposta PARECE óbvia até alguém medir o acoplamento.

O QUE A MEDIÇÃO MOSTROU (2026-09-15, antes de mover uma linha)
==============================================================
Sete das treze funções do conjunto recebem `b: _Batch` e liam, juntas, **23 dos
32 campos**. O acoplamento era CONCENTRADO: **`_ordered` sozinho lia 13 campos e
ESCREVIA de volta em 4** (`audiencia`, `pool`, `rank`, `vereditos`); as outras
seis só liam, e pouco — 8, 6, 2, 2, 1 e 0 campos.

⚠️ E concentrado é PIOR para a extração, não melhor: quem escreve é justamente
a maior função do conjunto, a única com chamadores de fora. As seis
somente-leitoras sairiam limpas; sem `_ordered` o módulo não tem o que ordenar.

⚠️ OS NÚMEROS ACIMA SÃO HISTÓRICOS. Quatro passos depois, `_Batch` tem **16
campos** (era 32) e `_ordered` **escreve em 2** (`pool`, `vereditos`), lendo 4
do pedido congelado e 7 de estado. Saíram: a `Requisicao` (13 campos, `frozen`),
`rank`/`audiencia` (locais), o `Livro` do dedupe (3 campos) e uma etapa
intermediária do pool.

⚠️ E DUAS CONCLUSÕES DESTE PRÓPRIO ARQUIVO FORAM DERRUBADAS por medição mais
funda. *"`pool` é intocável, três lugares o reatribuem"* era falso: **três das
quatro escritas são ETAPAS** (`b.pool = f(b.pool)`) e só uma instala estado
novo. *"As cinco da fama são um grupo"* também: quatro eram locais de uma
função ou memo de um método só. **"Bloqueado" costuma querer dizer que a
medição estava grossa demais, não que o caminho fechou** — contar QUANTOS
lugares escrevem não distingue um pipeline de estado compartilhado.

O que ainda segura a extração é real e está medido: `b.pool` precisa guardar o
universo admitido porque `_completa_a_fila` o lê DEPOIS (para a busca extra e
para `_completa_repetindo`), e `vereditos` é escrito em duas funções e lido numa
terceira. Localizar qualquer um dos dois mudaria COMPORTAMENTO, não forma.

Então `_Batch` não é um saco de parâmetros que viaja junto — é a **memória de
trabalho do orquestrador**, e as três saídas fecham:

    discovery/ordenacao.py   proibido: `discovery/` nao pode nomear `_Batch`
                             (catraca em `test_as_camadas.py`)
    home/ordenacao.py        precisa de `_Batch`, e `radio` precisa do modulo:
                             CICLO, em qualquer diretorio
    tirar `_Batch` da API    `_ordered` com 13 argumentos, ainda escrevendo 4
                             valores de volta — pior que os 9 argumentos que
                             este plano ja recusou duas vezes

⚠️ NÃO É UM TESTE DE "NUNCA MEXA AQUI". É um teste de PREÇO: ele falha quando o
acoplamento MUDA, para quem for tentar de novo começar pelo número em vez do
palpite. Se um dia `_ordered` deixar de escrever em `_Batch` e passar a ler
poucos campos, este teste fica vermelho — e aí a extração virou possível.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect

from hearqa_ai.home import radio

# As sete que recebem `b: _Batch` — o conjunto da ordenação mais os auxiliares
# que atravessam a costura.
_RECEBEM_O_LOTE = [
    "_ordered",
    "_completa_do_indice",
    "ordena_a_fila",
    "_completa_a_fila",
    "_das_famosas_do_banco",
    "_com_as_famosas",
    "_publica_as_famosas",
]


def _campos_de_b(nome: str) -> tuple[set[str], set[str]]:
    """Os campos de `b` que a função LÊ e os que ela ESCREVE, por AST.

    ⚠️ POR AST, NUNCA POR TEXTO: `b.pool` aparece em comentários destes blocos,
    e uma contagem textual mediria a prosa junto com o código.
    """
    arv = ast.parse(inspect.getsource(getattr(radio, nome)))
    le: set[str] = set()
    escreve: set[str] = set()
    for no in ast.walk(arv):
        if (
            isinstance(no, ast.Attribute)
            and isinstance(no.value, ast.Name)
            and no.value.id == "b"
        ):
            (escreve if isinstance(no.ctx, ast.Store) else le).add(no.attr)
    return le, escreve


class TestOLoteEMemoriaDeTrabalho:
    def test_o_conjunto_escreve_de_volta_no_lote(self) -> None:
        """⚠️ O FATO QUE FECHA AS TRÊS SAÍDAS.

        Um parâmetro só de LEITURA poderia virar argumentos soltos. Escrever de
        volta significa que o chamador lê o resultado pelo objeto — é estado
        compartilhado, e estado compartilhado não atravessa um limite de módulo
        sem virar ciclo.
        """
        escritos: set[str] = set()
        for nome in _RECEBEM_O_LOTE:
            escritos |= _campos_de_b(nome)[1]

        assert escritos, (
            "nenhuma das sete escreve em `b` — se isso passou a ser verdade, o "
            "acoplamento afrouxou e o módulo de ordenação voltou a ser "
            "possível: releia a medição no plano antes de comemorar"
        )

    def test_ordered_depende_do_ESTADO_e_nao_so_do_pedido(self) -> None:
        """⚠️ CONTA SÓ O ESTADO DE TRABALHO, e a distinção é o teste.

        Uma primeira versão desta asserção contava TODAS as leituras de `b` e
        exigia `> 9`. Depois do corte `Requisicao`, 4 das 13 passaram a ser
        leituras de um VALOR CONGELADO — e um valor atravessa limite de módulo
        sem ciclo nenhum. Ou seja: a asserção continuava verde medindo, em
        parte, algo que já não argumenta nada.

        O que de fato bloqueia a extração é a dependência do estado MUTÁVEL:
        campos de trabalho lidos, mais os que `_ordered` escreve de volta. Se
        um dia isso encolher, este teste fica vermelho — e aí a extração virou
        possível, que é justamente o aviso que se quer receber.
        """
        le, escreve = _campos_de_b("_ordered")
        do_pedido = {f.name for f in dataclasses.fields(radio.Requisicao)}
        de_trabalho = le - do_pedido

        assert escreve, (
            "`_ordered` não escreve mais no lote — metade do impedimento caiu"
        )
        assert len(de_trabalho) > 5, (
            f"`_ordered` lê só {len(de_trabalho)} campos de ESTADO "
            f"({sorted(de_trabalho)}) além do pedido congelado — o acoplamento "
            "afrouxou e a extração da ordenação merece ser remedida"
        )


class TestACatracaDeCamadasCobreEsteCaso:
    def test_o_lote_mora_no_radio_e_discovery_nao_pode_ve_lo(self) -> None:
        """⚠️ POR QUE `discovery/ordenacao.py` NÃO EXISTE.

        `_Batch` é uma classe de `radio.py`. Um módulo em `discovery/` que a
        nomeasse precisaria importar `home.radio`, que é exatamente o que
        `test_as_camadas.py` proíbe — e a proibição está certa: `radio` é o
        orquestrador, `discovery/` é a camada de baixo.
        """
        assert radio._Batch.__module__.endswith("home.radio"), (
            "`_Batch` mudou de módulo — se ele desceu para `discovery/`, a "
            "direção das camadas mudou e esta medição precisa ser refeita"
        )
