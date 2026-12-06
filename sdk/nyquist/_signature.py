"""Webhook signature: HMAC-SHA256 over ``<unix timestamp>.<raw body>`` with the subscription secret.

The header is ``Nyquist-Signature: t=<unix>,v1=<hex>``. The timestamp is part of what is signed,
so a captured request cannot be replayed later than ``TOLERANCE_SECONDS``: a receiver checks both
the digest and the age. Comparison is constant-time and parsing never raises — a malformed header
simply does not verify.

Self-contained on purpose (standard library only): a receiving service can copy this file.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime

SIGNATURE_HEADER = "Nyquist-Signature"
TOLERANCE_SECONDS = 300


def sign(secret: str, body: bytes, *, at: datetime | None = None) -> str:
    stamp = int((at or datetime.now(UTC)).timestamp())
    return f"t={stamp},v1={_digest(secret, stamp, body)}"


def _digest(secret: str, stamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), str(stamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(
    secret: str,
    body: bytes,
    header: str,
    *,
    tolerance: int = TOLERANCE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """True when ``header`` is a fresh, correct signature of exactly ``body`` under ``secret``."""
    fields = dict(part.split("=", 1) for part in (header or "").split(",") if "=" in part)
    try:
        stamp = int(fields["t"])
        digest = fields["v1"]
    except (KeyError, ValueError):
        return False
    if abs(int((now or datetime.now(UTC)).timestamp()) - stamp) > tolerance:
        return False
    return hmac.compare_digest(digest, _digest(secret, stamp, body))
