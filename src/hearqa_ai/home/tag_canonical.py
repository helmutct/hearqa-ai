"""O nome que o Last.fm usa para esta cena. Zero quota do YouTube.

O BURACO QUE ISTO FECHA
=======================
O Last.fm indexa cada cena sob UM nome canônico, e toda variação em volta é
lixo ou vazio. Medido:

    classic rock       n=100  Fleetwood Mac, The Beatles, Queen
    rock classics      n=  0  VAZIA          <- a semente do botão "Rock" do app
    rock classico      n= 11  Maggie Bell, Rei Lagarto, Janela Oval

    progressive rock   n=100  Pink Floyd, Yes, King Crimson
    rock progressivo   n=100  Il Mucchio, Quarto Astral, Dônica

    post-punk          n=100  The Cure, The Smiths, Fontaines D.C.
    post punk          n=100  Miyagi, Glistening, Betterov   <- só falta o hífen

Ninguém adivinha que `post-punk` precisa de hífen, e a estação inteira depende
disso. O modelo sabe o nome canônico; perguntá-lo custa zero quota do YouTube.

⚠️ POR QUE ISTO ENTRA DEPOIS DA TAG ORIGINAL, e não no lugar dela
=================================================================
Onde a tag original já responde, a canônica devolve EXATAMENTE a mesma coisa —
medido em ciranda, catira, carimbó, frevo e sertanejo raiz, idênticas. Ou seja,
correr antes só gastaria uma chamada de modelo em todo pedido de estação sem
mudar nada. E o modelo tem duas maneiras de estragar o que já estava certo:

  * ALARGAR o pedido. Sem a cláusula "never drop part of the request", ele
    mapeava `sertanejo raiz` -> `sertanejo` (Marília Mendonça, Jorge & Mateus)
    e `rock alternativo anos 80` -> `alternative rock`. A alucinação do
    `sertanejo raiz` é a mesma já registrada em
    `hearqa-tag-first-model-when-the-tag-is-missing`.
  * TROCAR uma tag boa por outra. `synth pop` (Depeche Mode, Tears for Fears)
    vira `synthpop` (Charli xcx, Magdalena Bay) — mesma palavra, outra cena.

⚠️ E POR QUE ELA NÃO É VERIFICADA POR TAMANHO NEM POR FAMA
==========================================================
`80s rock` devolve 41 artistas liderados por `Universe`, com 23.404 ouvintes —
MAIS que `carimbó` (25.758 é próximo), `ciranda` (19.595) e muito mais que
`enka` (1.721), que são todas corretas. Não existe número que separe as duas
populações; isso já foi medido três vezes neste projeto.

O que protege contra uma tag canônica ruim é o passo SEGUINTE: se ela também
não convencer, `station_plan` responde direto — e para `rock anos 80` responde
Bon Jovi, U2, The Police, que é melhor que qualquer tag disponível.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: A saída é UMA string curta.
_RETRIES_DE_SAIDA = 2

#: A segunda frase é a que impede o alargamento, e foi comprada por medição:
#: sem ela, `sertanejo raiz` virava `sertanejo` e a estação trocava Tião
#: Carreiro por Marília Mendonça.
_PROMPT = (
    "Last.fm indexes music under ONE canonical English tag per genre or scene. "
    "Given a music request in any language, answer with the Last.fm tag that "
    "holds it — the exact string scrobblers use ('classic rock', "
    "'progressive rock', 'post-punk', 'new wave', 'sertanejo', 'fado'). "
    "Never drop part of the request to reach a broader tag: if the request "
    "narrows a genre by era, region or style and no tag holds that exact "
    "narrowing, answer with an empty string instead of the broader tag. "
    "Also answer empty if the request is not a genre or scene."
)


class _Tag(BaseModel):
    tag: str


async def canonical_tag(request: str) -> str:
    """O nome canônico desta cena no Last.fm, ou `""`.

    A string vazia é uma resposta legítima — significa "nenhuma tag guarda
    exatamente isto", e o chamador segue para o modelo. Nunca levanta.
    """
    pedido = (request or "").strip()
    if not pedido:
        return ""

    from hearqa_ai.shared.agents import judge_agent

    try:
        r = await judge_agent(
            system_prompt=_PROMPT,
            output_type=_Tag,
            retries=_RETRIES_DE_SAIDA,
        ).run(f"request={pedido!r}")
    except Exception as exc:  # noqa: BLE001
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("tag_canonical", exc)
        return ""

    tag = (r.output.tag or "").strip()
    # MESMA TAG NÃO É TRADUÇÃO. Devolver o próprio pedido faria o chamador
    # repetir a busca que acabou de falhar.
    if not tag or tag.casefold() == pedido.casefold():
        return ""
    log.info("tag_canonicalised", request=pedido[:40], tag=tag[:40])
    return tag


__all__ = ["canonical_tag"]
