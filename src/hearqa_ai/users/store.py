"""O perfil do usuário e o perfil de voz dele.

  PK = USER#{user_id}   SK = PROFILE        → nome, idioma, onboarding
  PK = USER#{user_id}   SK = VOICE_PROFILE  → o embedding de voz (base64)

Era do backend Java (`UserProfileController` + `UserServiceImpl`, ~1.020
linhas), apagado em 2026-12. O que o Java guardava e NÃO voltou: plano,
assinatura, data de expiração, estado de pagamento — era cobrança.

Linha de escritor único (só este serviço escreve), então `put_item` basta.
Uma ausência devolve o default, nunca levanta: um perfil que não existe ainda
é um usuário novo, não um erro.

O PERFIL DE VOZ FICA NUMA LINHA SEPARADA, de propósito. Ele é um embedding de
~1 KB em base64 que o copiloto de entrevista lê a cada sessão para separar a
voz do usuário da do interlocutor; o perfil comum é lido em toda abertura de
tela. Juntos, cada leitura de nome pagaria o embedding.
"""

from __future__ import annotations

from typing import Any

from hearqa_ai.shared.dynamodb import delete_item, get_item, put_item

_SK_PROFILE = "PROFILE"
_SK_VOICE = "VOICE_PROFILE"

#: Nome: o suficiente para um nome real, curto o bastante para não virar texto.
_MAX_NAME = 120
#: O embedding de voz em base64. O wespeaker devolve 256 floats; em base64 com
#: folga, 8 KB cobre com sobra e barra um upload de arquivo disfarçado.
_MAX_EMBEDDING_B64 = 8192


def _pk(user_id: str) -> str:
    return f"USER#{user_id}"


def _clean_str(raw: object, cap: int) -> str | None:
    if not isinstance(raw, str):
        return None
    limpo = raw.strip()[:cap]
    return limpo or None


async def get_profile(user_id: str, *, email: str | None = None) -> dict[str, Any]:
    """O perfil, ou o default de um usuário que nunca gravou nada.

    `email` vem do token, não do banco: é a identidade, e guardá-la numa
    segunda cópia só cria uma para ficar velha.
    """
    row = await get_item(_pk(user_id), _SK_PROFILE) or {}
    return {
        "email": email or "",
        "name": _clean_str(row.get("name"), _MAX_NAME),
        "preferredLanguage": _clean_str(row.get("preferredLanguage"), 16),
        "preferredPosition": _clean_str(row.get("preferredPosition"), 120),
        "createdAt": _clean_str(row.get("createdAt"), 40),
        "onboardingCompletedAt": _clean_str(row.get("onboardingCompletedAt"), 40),
    }


async def put_profile(user_id: str, campos: dict[str, Any]) -> None:
    """Grava SÓ os campos enviados, preservando o resto.

    Um `put_item` com o dicionário parcial apagaria o que não veio — e a tela
    de ajustes manda um campo por vez. Então lê, mescla, grava.
    """
    atual = await get_item(_pk(user_id), _SK_PROFILE) or {}
    for chave, cap in (
        ("name", _MAX_NAME),
        ("preferredLanguage", 16),
        ("preferredPosition", 120),
        ("onboardingCompletedAt", 40),
    ):
        if chave in campos:
            valor = _clean_str(campos[chave], cap)
            if valor is None:
                atual.pop(chave, None)
            else:
                atual[chave] = valor
    if "createdAt" not in atual:
        from datetime import UTC, datetime

        atual["createdAt"] = datetime.now(UTC).isoformat()
    await put_item(_pk(user_id), _SK_PROFILE, atual)


async def delete_profile(user_id: str) -> None:
    """Apaga o perfil e o perfil de voz. NÃO apaga chats, biblioteca nem
    memória — isso é outra decisão, e apagar por engano não tem volta."""
    await delete_item(_pk(user_id), _SK_PROFILE)
    await delete_item(_pk(user_id), _SK_VOICE)


async def get_voice_profile(user_id: str) -> dict[str, Any] | None:
    """O embedding de voz, ou None quando o usuário nunca calibrou."""
    row = await get_item(_pk(user_id), _SK_VOICE)
    if not row:
        return None
    emb = row.get("embedding")
    if not isinstance(emb, str) or not emb:
        return None
    return {"embedding": emb, "updatedAt": row.get("updatedAt") or ""}


async def put_voice_profile(user_id: str, embedding_b64: str) -> str:
    """Grava o embedding. Devolve o `updatedAt` que o cliente usa para
    invalidar o cache dele."""
    from datetime import UTC, datetime

    if not isinstance(embedding_b64, str) or not embedding_b64.strip():
        raise ValueError("embedding vazio")
    if len(embedding_b64) > _MAX_EMBEDDING_B64:
        raise ValueError("embedding grande demais")
    agora = datetime.now(UTC).isoformat()
    await put_item(
        _pk(user_id),
        _SK_VOICE,
        {"embedding": embedding_b64.strip(), "updatedAt": agora},
    )
    return agora


async def delete_voice_profile(user_id: str) -> None:
    await delete_item(_pk(user_id), _SK_VOICE)
