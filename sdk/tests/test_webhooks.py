"""Webhooks sub-client and the receiving-side signature check (hermetic)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
import pytest

from nyquist import NyquistError, construct_event, verify_signature
from nyquist import _signature as sig

from .conftest import make_client

SECRET = "whsec_example_secret_0123456789abcdef"
NOW = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)


def recorder(reply=None, status=200):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=reply if reply is not None else {})

    return make_client(handler), seen


def test_create_sends_url_events_and_note_and_returns_the_secret_once():
    nq, seen = recorder({"id": "w1", "secret": SECRET})
    out = nq.webhooks.create("https://hooks.example/in", ["alert.fired"], "ops")
    assert out["secret"] == SECRET
    (request,) = seen
    assert (request.method, request.url.path) == ("POST", "/api/webhooks/subscriptions")
    assert json.loads(request.content) == {
        "url": "https://hooks.example/in",
        "events": ["alert.fired"],
        "description": "ops",
    }
    assert request.headers["x-api-key"] == "nyquist_test-key"


def test_update_sends_only_the_fields_that_were_given():
    nq, seen = recorder({})
    nq.webhooks.update("w1", active=False)
    nq.webhooks.update("w1", events=["recon.break"], description="")
    assert [json.loads(r.content) for r in seen] == [
        {"active": False},
        {"events": ["recon.break"], "description": ""},
    ]
    assert {(r.method, r.url.path) for r in seen} == {("PATCH", "/api/webhooks/subscriptions/w1")}


def test_the_other_calls_hit_their_paths():
    nq, seen = recorder([])
    nq.webhooks.events()
    nq.webhooks.list()
    nq.webhooks.delete("w1")
    nq.webhooks.rotate_secret("w1")
    nq.webhooks.ping("w1")
    nq.webhooks.attempts("w1", limit=5)
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/webhooks/events"),
        ("GET", "/api/webhooks/subscriptions"),
        ("DELETE", "/api/webhooks/subscriptions/w1"),
        ("POST", "/api/webhooks/subscriptions/w1/rotate-secret"),
        ("POST", "/api/webhooks/subscriptions/w1/ping"),
        ("GET", "/api/webhooks/subscriptions/w1/attempts"),
    ]
    assert seen[-1].url.params["limit"] == "5"


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "w1?x=1", "w1#f"])
def test_an_id_cannot_choose_the_request_target(bad):
    nq, seen = recorder({})
    try:
        nq.webhooks.delete(bad)
    except NyquistError:
        assert seen == []  # refused before the request: empty and dot segments
        return
    (request,) = seen
    # One path segment: reserved characters are encoded, no query and no fragment.
    assert request.url.raw_path == b"/api/webhooks/subscriptions/" + quote(bad, safe="").encode()
    assert request.url.query == b""


def test_a_403_for_a_non_administrator_is_an_error_with_the_servers_text():
    nq, _ = recorder({"detail": "Firm administrator access required"}, status=403)
    with pytest.raises(NyquistError) as caught:
        nq.webhooks.list()
    assert caught.value.status_code == 403 and "administrator" in caught.value.detail


# ── receiving side ───────────────────────────────────────────────────────────


def signed(body: bytes, at: datetime = NOW, secret: str = SECRET) -> str:
    return sig.sign(secret, body, at=at)


def test_a_fresh_correct_signature_verifies_and_construct_event_returns_the_event():
    body = json.dumps({"id": "e1", "type": "alert.fired"}).encode()
    header = signed(body)
    assert verify_signature(SECRET, body, header, now=NOW) is True
    assert construct_event(SECRET, body, header, now=NOW)["type"] == "alert.fired"


def test_a_run_completed_event_keeps_its_data_and_points_to_the_card_read_by_nq_runs():
    event_body = {
        "id": "e2",
        "type": "run.completed",
        "occurred_at": "2026-11-07T06:00:01+00:00",
        "ref": {"kind": "analysis_run", "id": "abc123"},
        "link": "https://api.test/api/ontology/runs/abc123",
        "data": {
            "route": "POST /api/risk/var",
            "as_of": "2026-11-07T06:00:00+00:00",
            "status": "ok",
        },
    }
    body = json.dumps(event_body, separators=(",", ":")).encode()
    event = construct_event(SECRET, body, signed(body), now=NOW)
    assert event["data"]["status"] == "ok"

    nq, seen = recorder({"run_id": "abc123"})
    nq.runs.get(event["ref"]["id"])
    assert event["link"].endswith(seen[0].url.path)


def test_tampered_body_wrong_secret_and_replayed_request_do_not_verify():
    body = b'{"id":"e1"}'
    header = signed(body)
    assert verify_signature(SECRET, body + b" ", header, now=NOW) is False
    assert verify_signature(SECRET + "x", body, header, now=NOW) is False
    late = NOW + timedelta(seconds=sig.TOLERANCE_SECONDS + 1)
    assert verify_signature(SECRET, body, header, now=late) is False
    with pytest.raises(NyquistError):
        construct_event(SECRET, body, header, now=late)


@pytest.mark.parametrize("header", ["", "nonsense", "t=x,v1=00", "t=1", "v1=" + "0" * 64])
def test_a_malformed_header_never_raises_and_never_verifies(header):
    assert verify_signature(SECRET, b"{}", header, now=NOW) is False


def test_a_signed_body_that_is_not_an_object_is_refused():
    body = b"[1, 2]"
    with pytest.raises(NyquistError, match="object"):
        construct_event(SECRET, body, signed(body), now=NOW)
    with pytest.raises(NyquistError, match="JSON"):
        construct_event(SECRET, b"nope", signed(b"nope"), now=NOW)
