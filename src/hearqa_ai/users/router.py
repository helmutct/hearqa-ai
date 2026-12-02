"""FastAPI router for `/v1/users/*` — o perfil e o perfil de voz.

Veio do backend Java (`UserProfileController`, apagado em 2026-12). O que NÃO
veio: plano, assinatura, expiração, estado de pagamento e o gate de permissões
por plano. Era cobrança, e o projeto é pessoal.

⚠️ O FORMATO DAS RESPOSTAS É O QUE O SITE JÁ CONSOME, de propósito — ver
`hearqa-website/src/lib/api/users.ts`. Em particular:

  - O perfil de voz usa `embeddingB64`, não `embedding`.
  - **Perfil de voz ausente devolve 404**, e o cliente trata 404 como "ainda
    não calibrou" (`fetchVoiceProfile` devolve `null`). Um 200 com corpo vazio
    faria o cliente guardar `null` no cache como se fosse um perfil.
  - `PUT` devolve `{success, updatedAt}` — o cliente usa o `updatedAt` para
    invalidar o cache local dele.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.auth import Permission, validate_jwt
from hearqa_ai.users import store

router = APIRouter(prefix="/v1/users", tags=["users"])
log = get_logger(__name__)


class UserProfile(BaseModel):
    email: str
    name: str | None = None
    preferredLanguage: str | None = None
    preferredPosition: str | None = None
    createdAt: str | None = None
    onboardingCompletedAt: str | None = None


class ProfileUpdate(BaseModel):
    # Todos opcionais: a tela de ajustes manda UM campo por vez, e um modelo
    # com campos obrigatórios transformaria "mudei meu nome" em "apague meu
    # idioma".
    name: str | None = Field(default=None, max_length=120)
    preferredLanguage: str | None = Field(default=None, max_length=16)
    preferredPosition: str | None = Field(default=None, max_length=120)
    onboardingCompletedAt: str | None = Field(default=None, max_length=40)


class VoiceProfile(BaseModel):
    embeddingB64: str
    updatedAt: str


class VoiceProfileUpdate(BaseModel):
    embeddingB64: str = Field(..., min_length=1, max_length=8192)


class VoiceProfileWritten(BaseModel):
    success: bool
    updatedAt: str


def _identidade(authorization: str | None) -> tuple[str, str]:
    """(sub, email) do token. Levanta 401 por `validate_jwt`."""
    claims = validate_jwt(authorization)
    return claims.sub, (claims.email or "")


@router.get("/profile", response_model=UserProfile)
async def get_profile(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> UserProfile:
    sub, email = _identidade(authorization)
    return UserProfile(**await store.get_profile(sub, email=email))


@router.put("/profile", response_model=UserProfile)
async def put_profile(
    req: ProfileUpdate,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> UserProfile:
    sub, email = _identidade(authorization)
    # `exclude_unset`: distingue "não mandou o campo" de "mandou null para
    # apagar". Sem isso, salvar o nome apagaria o idioma.
    await store.put_profile(sub, req.model_dump(exclude_unset=True))
    return UserProfile(**await store.get_profile(sub, email=email))


@router.delete("/profile")
async def delete_profile(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, bool]:
    sub, _ = _identidade(authorization)
    await store.delete_profile(sub)
    log.info("perfil_apagado", user_sub=sub[:8])
    return {"success": True}


@router.get("/voice-profile", response_model=VoiceProfile)
async def get_voice_profile(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> VoiceProfile:
    sub, _ = _identidade(authorization)
    perfil = await store.get_voice_profile(sub)
    if perfil is None:
        # 404, NÃO um 200 vazio: o cliente trata 404 como "ainda não calibrou"
        # e um corpo vazio num 200 iria para o cache como se fosse perfil.
        raise HTTPException(status_code=404, detail="no voice profile")
    return VoiceProfile(embeddingB64=perfil["embedding"], updatedAt=perfil["updatedAt"])


@router.put("/voice-profile", response_model=VoiceProfileWritten)
async def put_voice_profile(
    req: VoiceProfileUpdate,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> VoiceProfileWritten:
    sub, _ = _identidade(authorization)
    try:
        atualizado = await store.put_voice_profile(sub, req.embeddingB64)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return VoiceProfileWritten(success=True, updatedAt=atualizado)


@router.delete("/voice-profile")
async def delete_voice_profile(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, bool]:
    sub, _ = _identidade(authorization)
    await store.delete_voice_profile(sub)
    return {"success": True}


@router.get("/access-status")
async def access_status(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, object]:
    """O que esta conta pode ver. O cliente gate a UI nisto
    (`features/auth/usePermissions.ts`, `UserAuthGuard.tsx`).

    Era um gate por PLANO: cada e-mail tinha `AccessAllowed` e uma lista
    `Permissions` numa linha do DynamoDB, concedida por um endpoint de admin do
    backend Java. Isso era cobrança e saiu em 2026-12.

    Com uma conta só, a resposta é "tudo" para quem é `AUTH_EMAIL` — e o
    `validate_jwt` acima já garantiu que é. O endpoint FICA porque o cliente o
    consome e porque é o lugar certo para um gate futuro que não seja
    pagamento (esconder TV ao vivo, por exemplo).

    ⚠️ A LISTA É O CONTRATO COM O CLIENTE, não um enum interno: o
    `PermissionGate` do portal ESCONDE o que não estiver aqui, então faltar um
    nome esconde uma aba. `IPTV` virou `LIVE_TV` quando o IPTV saiu em 2026-12
    — a permissão guarda hoje os canais 24/7 gratuitos do YouTube —, e por um
    tempo os dois nomes viajaram juntos, até o portal parar de conhecer o
    antigo.
    """
    _identidade(authorization)
    return {
        "accessAllowed": True,
        "permissions": [Permission.LIVE_TV, Permission.MUSIC, Permission.VIDEO, Permission.ADVANCED],
    }


@router.get("/data-export")
async def data_export(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, object]:
    """Tudo que este serviço guarda sobre o usuário, num JSON.

    Era um endpoint de GDPR no Java que varria várias tabelas. Aqui devolve o
    que existe: o perfil e se há perfil de voz (o embedding em si não vai —
    são 256 floats em base64 que não dizem nada a um humano e o download
    inteiro serve para ser lido).
    """
    sub, email = _identidade(authorization)
    perfil = await store.get_profile(sub, email=email)
    voz = await store.get_voice_profile(sub)
    return {
        "profile": perfil,
        "voiceProfile": {"calibrated": voz is not None, "updatedAt": (voz or {}).get("updatedAt")},
    }
