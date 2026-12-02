"""Gera o hash de senha que vai em `AUTH_PASSWORD_HASH`.

    uv run python -m hearqa_ai.auth_bff.hash
    uv run python -m hearqa_ai.auth_bff.hash --verificar '<hash>'

scrypt da biblioteca padrão, sem dependência nova. Os parâmetros (n=2**15,
r=8, p=1) são a recomendação do RFC 7914 para uso interativo: ~100 ms e ~32 MB
por verificação, caro o suficiente para força bruta e barato o suficiente para
um login.

O hash é auto-descritivo (`scrypt$n$r$p$salt$hash`, tudo em base64) para que
trocar os parâmetros depois não invalide o que já está guardado.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sys

_N = 2**15
_R = 8
_P = 1
_DKLEN = 32
_SALT_BYTES = 16
# O OpenSSL recusa scrypt acima de 32 MB por padrão; n=2**15 com r=8 pede
# ~32 MB (128 * n * r). Sem isto, `gerar` levanta
# "memory limit exceeded" em vez de hashear.
_MAXMEM = 64 * 1024 * 1024


def gerar(senha: str, *, n: int = _N, r: int = _R, p: int = _P) -> str:
    """Hash de uma senha, no formato guardável em variável de ambiente."""
    salt = secrets.token_bytes(_SALT_BYTES)
    dk = hashlib.scrypt(
        senha.encode("utf-8"), salt=salt, n=n, r=r, p=p,
        dklen=_DKLEN, maxmem=_MAXMEM,
    )
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(dk)}"


def confere(senha: str, guardado: str) -> bool:
    """A senha corresponde ao hash guardado?

    Devolve False — nunca levanta — para qualquer hash malformado: um valor
    inválido em `AUTH_PASSWORD_HASH` tem de recusar o login, não derrubar a
    rota com um 500 que vaza o formato.

    A comparação é `hmac.compare_digest`: comparar com `==` vaza, pelo tempo,
    quantos bytes iniciais acertaram.
    """
    try:
        algo, n, r, p, salt_b64, hash_b64 = guardado.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        esperado = base64.b64decode(hash_b64)
        dk = hashlib.scrypt(
            senha.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(esperado),
            maxmem=_MAXMEM,
        )
    except Exception:
        return False
    return hmac.compare_digest(dk, esperado)


def _main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "--verificar":
        senha = input("senha: ")
        print("confere" if confere(senha, sys.argv[2]) else "NÃO confere")
        return 0
    senha = input("senha nova: ")
    if len(senha) < 8:
        print("senha curta demais (mínimo 8)", file=sys.stderr)
        return 1
    print()
    print("Ponha no .env:")
    print(f"AUTH_PASSWORD_HASH={gerar(senha)}")
    print(f"AUTH_SIGNING_KEY={secrets.token_urlsafe(48)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
