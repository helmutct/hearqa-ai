"""Dois títulos do mesmo artista são a MESMA composição?

POR QUE ISTO É UMA PERGUNTA AO MODELO, e não mais uma regra de string
=====================================================================
A fila de `sertanejo` trouxe "Não Aprendi a Dizer Adeus" SETE vezes, e a causa
final não estava no app: a própria tabela do Last.fm lista a música com dois
títulos — `"nao aprendi a dizer adeus"` e `"nao aprendi dizer adeus"`. Duas
grafias do mesmo hit, dentro da mesma tabela de 185 faixas.

⚠️ E ISSO NÃO É UM CASO ISOLADO. Medido em 8 artistas (anglófonos e
brasileiros), 1.600 títulos: **684 pares onde um título está contido no outro**.
Queen 118, Jorge Aragão 117, Luiz Gonzaga 106. É estrutural.

A TENTAÇÃO ERA A QUARTA REGRA DE STRING. As três anteriores desta sessão —
`&`/`e`, `Fagner`/`Raimundo Fagner`, "o maior hit contido no título" — todas
foram regras de grafia, e todas resolveram um caso deixando o próximo. Uma
regra de contenção aqui funde exatamente o que não pode ser fundido:

    'asa branca'          DENTRO DE 'a volta da asa branca'   <- MÚSICAS
    'numa sala de reboco' DENTRO DE 'numa sala de reboco o…'      DIFERENTES
    'bohemian rhapsody'   DENTRO DE 'bohemian rhapsody live aid' <- a mesma

Nenhuma regra de string separa "variante da mesma música" de "música diferente
que cita a outra". A diferença é de SIGNIFICADO, e é a fronteira que este
projeto já registra: **o modelo responde significado, o código responde
identidade**.

Medido contra o modelo real, 6 de 6 — incluindo `asa branca` × `a volta da asa
branca`, que nenhuma regra de string acerta.

⚠️ O CUSTO É BAIXO PORQUE A PERGUNTA É RARA. Só pares que JÁ são candidatos por
contenção chegam aqui: medido nos pools vivos, **3,3 pares por pool** — não uma
chamada por faixa. Um pool de 200 faixas gera 11 perguntas.

⚠️ E `None` É DISTINTO DE `False`. Um modelo indisponível não pode virar "são
músicas diferentes", que deixaria as duas entrarem — nem virar "são a mesma",
que apagaria repertório legítimo. Sem veredicto, o chamador decide pela regra
de sempre. É a mesma disciplina de `recording_judge`.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_PROMPT = """Você recebe DUAS entradas da discografia de um mesmo artista.

Responda se são a MESMA composição — variação de grafia, versão ao vivo,
remaster, remix, participação, edição de DVD — ou músicas DIFERENTES.

Uma música cujo título CITA outra é uma música DIFERENTE:
"A Volta da Asa Branca" cita "Asa Branca" e não é a mesma composição.

Um medley ou pot-pourri que contém a música também é DIFERENTE."""


class _Veredicto(BaseModel):
    mesma: bool


def _agente():
    from hearqa_ai.shared.agents import judge_agent

    # Cacheado por (provider, model, prompt, output type) — um agente para todo
    # o processo, não um por par.
    return judge_agent(system_prompt=_PROMPT, output_type=_Veredicto)


async def mesma_composicao(a: str, b: str) -> bool | None:
    """`True` = a mesma música, `False` = músicas diferentes, `None` = sem veredicto.

    O `None` carrega peso: um provedor fora do ar não pode virar nenhuma das
    duas respostas, porque as duas mudam a fila em direções opostas.
    """
    a = (a or "").strip()
    b = (b or "").strip()
    if not a or not b:
        return None
    if a == b:
        return True
    try:
        r = await _agente().run(f'A: "{a[:200]}"\nB: "{b[:200]}"')
    except Exception as exc:  # noqa: BLE001 - ver o docstring
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("mesma_musica", exc)
        return None
    return bool(r.output.mesma)


__all__ = ["mesma_composicao"]
