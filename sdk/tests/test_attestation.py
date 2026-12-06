"""Offline verification of blocks the platform signs twice: Ed25519 and ML-DSA-65 (FIPS 204).

A holder keeps the block — a proof-of-reserves commitment, an audit checkpoint, an evidence pack —
precisely so that it can be checked later WITHOUT asking the platform. ``nyq attest verify`` does
that with the public keys alone. What the keys are worth is the holder's call: the command prints
the key ids and can be told which ones to accept (``--pin``).
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey  # noqa: E402

from nyquist import attestation, cli  # noqa: E402

STATEMENT = '{"entry_id":42,"head":"ab12","purpose":"audit-checkpoint"}'
_NO_CONFIG = Path("/nonexistent/nyquist/config.json")


def _key_id(public_key) -> str:
    return hashlib.sha256(public_key.public_bytes_raw()).hexdigest()[:16]


class Signer:
    def __init__(self) -> None:
        self.first, self.second = Ed25519PrivateKey.generate(), MLDSA65PrivateKey.generate()

    def keys(self) -> dict:
        first, second = self.first.public_key(), self.second.public_key()
        return {
            "key_id": _key_id(first),
            "public_key_hex": first.public_bytes_raw().hex(),
            "algorithm": "ed25519",
            "post_quantum": {
                "key_id": _key_id(second),
                "public_key_hex": second.public_bytes_raw().hex(),
                "algorithm": "ml-dsa-65",
            },
        }

    def statement(self, text: str = STATEMENT) -> dict:
        payload = text.encode("utf-8")
        return {
            "signed": True,
            "statement": text,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "algorithm": "ed25519",
            "signature": self.first.sign(payload).hex(),
            "key_id": _key_id(self.first.public_key()),
            "pq_algorithm": "ml-dsa-65",
            "pq_signature": self.second.sign(payload).hex(),
            "pq_key_id": _key_id(self.second.public_key()),
            "public_keys": self.keys(),
        }

    def pack(self, text: str = '{"pack_id":"pk-1"}', *, second: bool = True) -> dict:
        payload = text.encode("utf-8")
        out = {
            "pack_canonical_json": text,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "signature": self.first.sign(payload).hex(),
            "key_id": _key_id(self.first.public_key()),
        }
        if second:
            out |= {
                "pq_signature": self.second.sign(payload).hex(),
                "pq_key_id": _key_id(self.second.public_key()),
            }
        return out


@pytest.fixture
def signer() -> Signer:
    return Signer()


def test_a_statement_with_both_signatures_holds(signer: Signer) -> None:
    verdict = attestation.verify(signer.statement())
    assert (verdict.valid, verdict.classical, verdict.post_quantum) == (True, True, True)
    assert verdict.purpose == "audit-checkpoint" and verdict.reason == ""
    assert (verdict.key_id, verdict.pq_key_id) == (
        signer.keys()["key_id"],
        signer.keys()["post_quantum"]["key_id"],
    )


def test_changed_text_fails_both_signatures(signer: Signer) -> None:
    block = signer.statement()
    block["statement"] = block["statement"].replace("ab12", "cd34")
    block["sha256"] = hashlib.sha256(block["statement"].encode()).hexdigest()
    verdict = attestation.verify(block)
    assert (verdict.valid, verdict.classical, verdict.post_quantum) == (False, False, False)


def test_a_forged_second_signature_fails_the_block_even_when_ed25519_holds(signer: Signer) -> None:
    block = signer.statement()
    block["pq_signature"] = MLDSA65PrivateKey.generate().sign(STATEMENT.encode()).hex()
    verdict = attestation.verify(block)
    assert (verdict.valid, verdict.classical, verdict.post_quantum) == (False, True, False)


def test_a_statement_without_the_second_signature_is_not_valid(signer: Signer) -> None:
    block = {k: v for k, v in signer.statement().items() if not k.startswith("pq_")}
    verdict = attestation.verify(block)
    assert (
        verdict.valid is False
        and verdict.classical is True
        and "second signature" in verdict.reason
    )


def test_a_public_key_that_does_not_match_its_key_id_is_refused(signer: Signer) -> None:
    block = signer.statement()
    block["public_keys"]["public_key_hex"] = Signer().keys()["public_key_hex"]
    verdict = attestation.verify(block)
    assert verdict.valid is False and "key id" in verdict.reason


def test_the_reported_hash_must_be_the_hash_of_the_text(signer: Signer) -> None:
    block = signer.statement() | {"sha256": "0" * 64}
    verdict = attestation.verify(block)
    assert verdict.valid is False and "sha256" in verdict.reason


def test_an_unsigned_block_says_why(signer: Signer) -> None:
    verdict = attestation.verify({"signed": False, "reason": "signing key not configured"})
    assert verdict.valid is False and verdict.reason == "unsigned: signing key not configured"


def test_pinned_key_ids_must_match(signer: Signer) -> None:
    block, keys = signer.statement(), signer.keys()
    assert (
        attestation.verify(block, pin=keys["key_id"], pin_pq=keys["post_quantum"]["key_id"]).valid
        is True
    )
    wrong = attestation.verify(block, pin="0" * 16)
    assert wrong.valid is False and "pinned" in wrong.reason
    assert attestation.verify(block, pin_pq="0" * 16).valid is False


def test_an_evidence_pack_is_checked_with_keys_given_separately(signer: Signer) -> None:
    verdict = attestation.verify(signer.pack(), keys=signer.keys())
    assert (verdict.valid, verdict.post_quantum) == (True, True)
    earlier = attestation.verify(signer.pack(second=False), keys=signer.keys())
    # A pack issued before the second signature is valid by Ed25519
    # and is reported as not post-quantum.
    assert (earlier.valid, earlier.classical, earlier.post_quantum) == (True, True, False)
    no_keys = attestation.verify(signer.pack())
    assert no_keys.valid is False and "public keys" in no_keys.reason


def test_garbage_is_a_verdict_not_a_crash() -> None:
    for block in (
        {},
        {"statement": 5},
        {"statement": "x", "signature": "zz", "key_id": "k", "public_keys": {}},
    ):
        assert attestation.verify(block).valid is False


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env={}, stdout=out, stderr=err, config_path=_NO_CONFIG)
    return code, out.getvalue(), err.getvalue()


def test_the_command_needs_no_api_key_and_exits_by_the_verdict(
    signer: Signer, tmp_path: Path
) -> None:
    good, bad = tmp_path / "checkpoint.json", tmp_path / "tampered.json"
    good.write_text(json.dumps(signer.statement()), encoding="utf-8")
    bad.write_text(json.dumps(signer.statement() | {"pq_signature": "00"}), encoding="utf-8")
    code, out, _ = _run(["attest", "verify", str(good)])
    assert (
        code == cli.EXIT_OK
        and "valid" in out
        and "ml-dsa-65: holds" in out
        and signer.keys()["key_id"] in out
    )
    code, out, _ = _run(["attest", "verify", str(bad)])
    assert code == cli.EXIT_FAIL and "NOT VALID" in out and "ml-dsa-65: does not hold" in out
    code, out, _ = _run(["attest", "verify", str(good), "--json"])
    assert code == cli.EXIT_OK and json.loads(out)["valid"] is True


def test_the_command_reads_pack_keys_and_pins(signer: Signer, tmp_path: Path) -> None:
    pack, keys = tmp_path / "pack.json", tmp_path / "keys.json"
    pack.write_text(json.dumps(signer.pack()), encoding="utf-8")
    keys.write_text(json.dumps(signer.keys()), encoding="utf-8")
    assert _run(["attest", "verify", str(pack), "--keys", str(keys)])[0] == cli.EXIT_OK
    assert (
        _run(["attest", "verify", str(pack), "--keys", str(keys), "--pin", "0" * 16])[0]
        == cli.EXIT_FAIL
    )
    code, _, err = _run(["attest", "verify", str(tmp_path / "missing.json")])
    assert code == cli.EXIT_USAGE and "cannot read" in err


def test_without_the_cryptography_package_the_command_says_what_to_install(
    signer: Signer, tmp_path, monkeypatch
) -> None:
    block = tmp_path / "checkpoint.json"
    block.write_text(json.dumps(signer.statement()), encoding="utf-8")

    def missing():
        raise ImportError("No module named 'cryptography'")

    monkeypatch.setattr(attestation, "_primitives", missing)
    code, _, err = _run(["attest", "verify", str(block)])
    assert code == cli.EXIT_USAGE and "nyquist-quant[verify]" in err
