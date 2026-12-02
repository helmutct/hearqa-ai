"""Normalização de texto para COMPARAÇÃO — não para exibição.

⚠️ MORA AQUI PORQUE ESTAVA NO LUGAR ERRADO. `fold_text` vivia num módulo de
charset de uma superfície que saiu em 2026-12, e por um momento ia sair com
ela — mas quem o usa é o cache de intenção (`intent/intent_cache.py`), que
monta a chave do cache com ele. A lição: uma função compartilhada escondida
dentro de uma feature morre com a feature, sem aviso. Só a parte de fato
específica daquela superfície (decodificar feed mal rotulado) foi apagada.
"""

from __future__ import annotations

import unicodedata


def fold_text(s: str) -> str:
    """Chave de comparação sem acento e em minúscula.

    NFKD + descarta as marcas combinantes, então uma busca sem acento como
    "caze"/"sao" casa com "Cazé"/"São". Seguro em Unicode: mantém letras não
    latinas em vez de as derrubar.

    É chave de COMPARAÇÃO, não texto para mostrar — nunca devolva isto à tela.
    """
    decomposed = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()
