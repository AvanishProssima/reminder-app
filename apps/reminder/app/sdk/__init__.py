from __future__ import annotations

import time

import jwt
from pydantic import BaseModel, ValidationError

from apps.reminder.app.settings import settings

#: Workload audience bound to this App's Release (APP_PLATFORM_CONTRACTS.md §Invocation Token).
AUDIENCE = "app://reminder"


class InvocationClaims(BaseModel):
    iss: str
    aud: str
    installation_id: str
    capability_id: str
    app_release_id: str | None = None
    exp: int
    iat: int


class TokenError(Exception):
    """Raised when an Invocation Token fails structural or policy validation."""


def decode_invocation_claims(
    token: str,
    *,
    verify_signature: bool | None = None,
) -> InvocationClaims:
    """Validate and decode an Invocation Token to typed claims.

    Audience and expiry are enforced regardless of signature verification, so a
    dev-mode unsigned token still cannot target the wrong App or outlive its window.
    Signature verification is governed by ``settings.token_verify_signature`` (on in
    production once the signing key / JWKS trust root is configured).
    """
    verify = settings.token_verify_signature if verify_signature is None else verify_signature
    try:
        payload = jwt.decode(
            token,
            settings.token_signing_key,
            algorithms=["HS256"],
            options={
                "verify_signature": verify,
                "verify_aud": False,
                "verify_exp": False,
                "verify_iat": False,
                "require": ["exp", "iat", "iss"],
            },
        )
    except jwt.PyJWTError as exc:
        raise TokenError(f"invalid invocation token: {exc}") from exc

    if payload.get("aud") != AUDIENCE:
        raise TokenError("wrong audience")
    exp = payload.get("exp")
    now = int(time.time())
    if exp is None or int(exp) <= now:
        raise TokenError("expired or missing exp")
    if payload.get("iss") != settings.token_issuer:
        raise TokenError("untrusted issuer")
    if int(payload.get("iat", now + 1)) > now:
        raise TokenError("token issued in the future")

    try:
        return InvocationClaims(**payload)
    except ValidationError as exc:
        raise TokenError(f"malformed token claims: {exc}") from exc
