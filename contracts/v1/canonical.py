from __future__ import annotations

import hashlib
from typing import Any

import jcs

#: Prefix used for all content-addressed digests in the Reminder App.
DIGEST_PREFIX = "sha256:"


def canonical_bytes(obj: Any) -> bytes:
    """Serialize ``obj`` to RFC 8785 (JCS) canonical JSON bytes.

    Canonicalization is the foundation of content-addressing: two values with the
    same logical content produce identical bytes regardless of key order or
    whitespace, so their digest is stable and reproducible.
    """
    out = jcs.canonicalize(obj)
    if isinstance(out, str):
        return out.encode("utf-8")
    return out


def digest(obj: Any) -> str:
    """Return the ``sha256:<hex>`` content digest of ``obj`` under RFC 8785."""
    return DIGEST_PREFIX + hashlib.sha256(canonical_bytes(obj)).hexdigest()
