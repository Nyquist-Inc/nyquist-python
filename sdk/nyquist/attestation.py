"""Offline verification of blocks the platform signs twice: Ed25519 and ML-DSA-65 (FIPS 204).

Three things carry such a pair of signatures over one canonical text:

* a proof-of-reserves commitment (``commitment_signature`` of the attestation),
* an audit-log checkpoint (``checkpoint`` of the audit verification),
* an evidence pack (``pack_canonical_json`` with ``signature`` / ``pq_signature``).

The holder keeps the block so that it can be checked later without asking the platform. This
module does that with the public keys alone: the ones the block carries (``public_keys``) or the
ones given separately (an evidence pack publishes its keys at ``/evidence-pack/public-key``).

Rules, the same as on the server:

* both signatures are over the same bytes — the UTF-8 text of ``statement`` / the canonical JSON;
* a statement must carry both and both must hold; one valid signature is not enough;
* an evidence pack issued before the second signature existed is valid by Ed25519 alone and is
  reported as not post-quantum; a second signature that IS presented must hold;
* a key id is the first 16 hex characters of SHA-256 of the raw public key; a key that does not
  hash to the id the signature names is refused.

What the keys are worth is the holder's decision, not this module's: pass ``pin`` / ``pin_pq`` to
accept only the key ids you recorded earlier. Needs the ``cryptography`` package (50 or newer):
``pip install "nyquist-quant[verify]"``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

_KEY_ID_HEX = 16
INSTALL_HINT = (
    'offline verification needs the cryptography package: pip install "nyquist-quant[verify]"'
)


@dataclass(frozen=True)
class Verdict:
    """What the signatures say about the text. ``valid`` is the only field to act on."""

    valid: bool
    classical: bool = False
    post_quantum: bool = False
    reason: str = ""
    purpose: str | None = None
    sha256: str | None = None
    key_id: str | None = None
    pq_key_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _primitives():
    """Ed25519 and ML-DSA-65 public-key classes; imported late so the SDK works without them."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey

    return Ed25519PublicKey, MLDSA65PublicKey, InvalidSignature


def _text_of(block: Mapping[str, Any]) -> str | None:
    for field in ("statement", "pack_canonical_json", "canonical_json"):
        value = block.get(field)
        if isinstance(value, str) and value:
            return value
    return None


def _purpose(text: str) -> str | None:
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    purpose = parsed.get("purpose") if isinstance(parsed, dict) else None
    return purpose if isinstance(purpose, str) else None


def _holds(
    public_class, invalid, key_hex: Any, key_id: Any, signature: Any, payload: bytes
) -> tuple[bool, str]:
    """One signature: the key hashes to the id the signature names, and the signature verifies."""
    if not (isinstance(key_hex, str) and isinstance(key_id, str) and isinstance(signature, str)):
        return False, "a signature, its key id or its public key is missing"
    try:
        raw_key, raw_signature = bytes.fromhex(key_hex), bytes.fromhex(signature)
    except ValueError:
        return False, "a signature or a public key is not hexadecimal"
    if hashlib.sha256(raw_key).hexdigest()[:_KEY_ID_HEX] != key_id:
        return False, "the key id does not match the public key"
    try:
        public_class.from_public_bytes(raw_key).verify(raw_signature, payload)
    except (invalid, ValueError):
        return False, "the signature does not match the text"
    return True, ""


def verify(
    block: Mapping[str, Any],
    *,
    keys: Mapping[str, Any] | None = None,
    pin: str | None = None,
    pin_pq: str | None = None,
) -> Verdict:
    """Check a signed block offline. Never raises on a malformed block: that is a verdict too.

    Raises:
        ImportError: the ``cryptography`` package is not installed (see ``INSTALL_HINT``).
    """
    if block.get("signed") is False:
        return Verdict(False, reason=f"unsigned: {block.get('reason') or 'no reason given'}")
    text = _text_of(block)
    if text is None:
        return Verdict(False, reason="the block carries no signed text")
    payload = text.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    key_id, pq_key_id = block.get("key_id"), block.get("pq_key_id")
    about = {
        "purpose": _purpose(text),
        "sha256": digest,
        "key_id": key_id if isinstance(key_id, str) else None,
        "pq_key_id": pq_key_id if isinstance(pq_key_id, str) else None,
    }
    published = keys if keys is not None else block.get("public_keys")
    if not isinstance(published, Mapping):
        return Verdict(
            False, reason="no public keys: the block carries none and none were given", **about
        )
    second_keys = published.get("post_quantum")
    second_keys = second_keys if isinstance(second_keys, Mapping) else {}

    ed25519, ml_dsa, invalid = _primitives()
    classical, why = _holds(
        ed25519, invalid, published.get("public_key_hex"), key_id, block.get("signature"), payload
    )
    presented = block.get("pq_signature") is not None or pq_key_id is not None
    post_quantum, why_pq = (
        _holds(
            ml_dsa,
            invalid,
            second_keys.get("public_key_hex"),
            pq_key_id,
            block.get("pq_signature"),
            payload,
        )
        if presented
        else (False, "")
    )

    reason = ""
    reported = block.get("sha256")
    if reported is not None and reported != digest:
        reason = "the reported sha256 is not the hash of the text"
    elif not classical:
        reason = f"ed25519: {why}"
    elif presented and not post_quantum:
        reason = f"ml-dsa-65: {why_pq}"
    elif not presented and "statement" in block:
        reason = "a statement must carry the second signature (ml-dsa-65) and it is absent"
    elif pin is not None and pin != key_id:
        reason = f"the ed25519 key id {key_id} is not the pinned one"
    elif pin_pq is not None and pin_pq != pq_key_id:
        reason = f"the ml-dsa-65 key id {pq_key_id} is not the pinned one"
    return Verdict(
        not reason, classical=classical, post_quantum=post_quantum, reason=reason, **about
    )


def describe(verdict: Verdict) -> list[str]:
    """The verdict as lines for a terminal."""
    lines = ["valid" if verdict.valid else f"NOT VALID: {verdict.reason}"]
    if verdict.sha256 is None:
        return lines
    first = "holds" if verdict.classical else "does not hold"
    second = (
        "holds"
        if verdict.post_quantum
        else ("does not hold" if verdict.pq_key_id else "not presented")
    )
    return [
        *lines,
        f"purpose: {verdict.purpose or '—'}",
        f"sha256 of the signed text: {verdict.sha256}",
        f"ed25519: {first} (key id {verdict.key_id or '—'})",
        f"ml-dsa-65: {second} (key id {verdict.pq_key_id or '—'})",
    ]
