from __future__ import annotations

import time

import jwt
import pytest

from apps.reminder.app.sdk import AUDIENCE, TokenError, decode_invocation_claims
from apps.reminder.app.settings import settings

_SECRET = settings.token_signing_key


def _make(**overwrites: object) -> str:
    claims: dict[str, object] = {
        "iss": "gateway",
        "aud": AUDIENCE,
        "installation_id": "install_01J",
        "capability_id": "reminder.evaluate/v1",
        "app_release_id": "apprel_reminder_0001",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
    }
    claims.update(overwrites)
    return jwt.encode(claims, _SECRET, algorithm="HS256")


def test_valid_token_decodes_to_claims() -> None:
    claims = decode_invocation_claims(_make(), verify_signature=False)
    assert claims.capability_id == "reminder.evaluate/v1"
    assert claims.aud == AUDIENCE


def test_wrong_audience_is_rejected() -> None:
    with pytest.raises(TokenError, match="wrong audience"):
        decode_invocation_claims(_make(aud="app://other"), verify_signature=False)


def test_expired_token_is_rejected() -> None:
    with pytest.raises(TokenError, match="expired"):
        decode_invocation_claims(_make(exp=int(time.time()) - 10), verify_signature=False)


def test_expiry_boundary_untrusted_issuer_and_future_issue_fail_closed() -> None:
    now = int(time.time())
    with pytest.raises(TokenError, match="expired"):
        decode_invocation_claims(_make(exp=now), verify_signature=False)
    with pytest.raises(TokenError, match="issuer"):
        decode_invocation_claims(_make(iss="other"), verify_signature=False)
    with pytest.raises(TokenError, match="future"):
        decode_invocation_claims(_make(iat=now + 60), verify_signature=False)
