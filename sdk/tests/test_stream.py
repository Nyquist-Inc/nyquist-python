"""Stream: alerts and prices reconnect, resume from the last alert, show every drop."""

from __future__ import annotations

import json
from itertools import islice

import httpx
import pytest

from nyquist import NyquistError
from nyquist.stream import ALERTS_PATH, BACKOFF_CAP_SECONDS, PRICES_PATH, STREAM_TIMEOUT

from .conftest import make_client


def frame(event: str, data: dict, event_id: str | None = None) -> str:
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"


def sse(*frames: str, status: int = 200, ctype: str = "text/event-stream") -> httpx.Response:
    return httpx.Response(status, headers={"content-type": ctype}, content="".join(frames).encode())


def alert(alert_id: str) -> str:
    return frame("alert", {"alert_id": alert_id, "message": f"m-{alert_id}"}, alert_id)


class Script:
    """One scripted response per connection; the request headers and params are recorded."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


def client_with(script: Script):
    nq = make_client(script)
    delays: list[float] = []
    nq.stream._sleep = delays.append
    return nq, delays


def take(stream, n):
    return list(islice(stream, n))


def test_alerts_open_with_the_key_and_the_stream_accept_header_and_yield_new_entries():
    script = Script(
        sse(
            frame("ready", {"cursor": "a1"}),
            alert("a2"),
            alert("a3"),
            frame("end", {"reason": "session_limit"}),
        )
    )
    nq, _ = client_with(script)
    events = take(nq.stream.alerts(), 4)
    assert [e.kind for e in events] == ["connected", "alert", "alert", "disconnected"]
    assert [e.data["alert_id"] for e in events if e.kind == "alert"] == ["a2", "a3"]
    request = script.requests[0]
    assert request.url.path == ALERTS_PATH
    assert (
        request.headers["accept"] == "text/event-stream"
        and request.headers["x-api-key"] == "nyquist_test-key"
    )
    assert "last-event-id" not in request.headers


def test_the_planned_end_reconnects_at_once_from_the_last_alert_id_and_marks_it_resumed():
    script = Script(
        sse(
            frame("ready", {"cursor": "a1"}), alert("a2"), frame("end", {"reason": "session_limit"})
        ),
        sse(frame("ready", {"cursor": "a2"}), alert("a3")),
    )
    nq, delays = client_with(script)
    events = take(nq.stream.alerts(), 6)
    assert [e.kind for e in events] == [
        "connected",
        "alert",
        "disconnected",
        "connected",
        "alert",
        "disconnected",
    ]
    assert events[2].data == {"reason": "session_limit", "attempt": 0, "planned": True}
    assert events[3].data["resumed"] is True
    assert script.requests[1].headers["last-event-id"] == "a2"
    assert (
        delays == []
    )  # a planned close does not wait; the second connection's drop pause has not started


def test_a_dropped_connection_is_an_event_then_back_off_then_a_retry():
    script = Script(
        sse(alert("a2")),  # closed without end: a drop
        httpx.ConnectError("refused"),  # server is down
        sse(frame("error", {"reason": "feed_unavailable"})),
        sse(alert("a3")),
    )
    nq, delays = client_with(script)
    events = take(nq.stream.alerts(), 11)
    reasons = [e.data["reason"] for e in events if e.kind == "disconnected"]
    assert reasons == ["stream_closed", "ConnectError", "feed_unavailable", "stream_closed"]
    assert [e.data["attempt"] for e in events if e.kind == "disconnected"][:3] == [1, 2, 3]
    assert delays[:3] == [1.0, 2.0, 4.0]


def test_back_off_is_capped():
    script = Script(httpx.ConnectError("down"))
    nq, delays = client_with(script)
    take(nq.stream.alerts(), 14)
    assert max(delays) == BACKOFF_CAP_SECONDS


def test_a_5xx_is_retried_and_a_4xx_is_not():
    nq, _ = client_with(
        Script(httpx.Response(503, json={"detail": "feed store down"}), sse(alert("a2")))
    )
    events = take(nq.stream.alerts(), 4)
    assert [e.kind for e in events][:2] == ["disconnected", "connected"]
    assert events[0].data["reason"] == "http_503"

    nq, _ = client_with(Script(httpx.Response(401, json={"detail": "Invalid or inactive API Key"})))
    with pytest.raises(NyquistError) as caught:
        next(nq.stream.alerts())
    assert caught.value.status_code == 401 and "Invalid" in caught.value.detail


def test_max_reconnects_gives_up_loudly_after_showing_the_drop():
    nq, _ = client_with(Script(httpx.ConnectError("down")))
    seen = []
    with pytest.raises(NyquistError, match="stayed down"):
        for event in nq.stream.alerts(max_reconnects=2):
            seen.append(event)
    assert [e.kind for e in seen] == ["disconnected"] * 3


def test_a_gap_frame_is_passed_on():
    nq, _ = client_with(Script(sse(frame("gap", {"reason": "cursor_expired"}), alert("a9"))))
    events = take(nq.stream.alerts(after="a1"), 3)
    assert [e.kind for e in events] == ["connected", "gap", "alert"]
    assert events[1].data == {"reason": "cursor_expired"}


def test_the_given_cursor_is_sent_on_the_first_connection():
    script = Script(sse(alert("a2")))
    nq, _ = client_with(script)
    take(nq.stream.alerts(after="a1"), 1)
    assert script.requests[0].headers["last-event-id"] == "a1"


def test_a_non_stream_2xx_is_an_error_not_an_empty_stream():
    nq, _ = client_with(Script(sse("<html>", ctype="text/html")))
    with pytest.raises(NyquistError, match="event stream"):
        next(nq.stream.alerts())


# ── prices ───────────────────────────────────────────────────────────────────


def price(topic: str, last: float) -> str:
    return "data: " + json.dumps({"type": "data", "topic": topic, "data": {"last": last}}) + "\n\n"


def test_prices_ask_for_market_topics_and_yield_price_events():
    script = Script(sse(price("market:SBER", 1.5), price("market:GAZP", 2.5)))
    nq, _ = client_with(script)
    events = take(nq.stream.prices(["SBER", "GAZP"]), 3)
    assert [e.kind for e in events] == ["connected", "price", "price"]
    assert events[1].data == {"topic": "market:SBER", "data": {"last": 1.5}}
    request = script.requests[0]
    assert (
        request.url.path == PRICES_PATH
        and request.url.params["topics"] == "market:SBER,market:GAZP"
    )


def test_prices_are_not_replayed_after_a_reconnect_and_the_drop_is_visible():
    script = Script(sse(price("market:SBER", 1.0)), sse(price("market:SBER", 2.0)))
    nq, _ = client_with(script)
    events = take(nq.stream.prices(["SBER"]), 5)
    assert [e.kind for e in events] == ["connected", "price", "disconnected", "connected", "price"]
    assert "last-event-id" not in script.requests[1].headers


def test_a_revoked_topic_ends_the_stream_without_a_retry():
    script = Script(
        sse(price("market:SBER", 1.0), 'data: {"type": "revoked", "topics": ["market:SBER"]}\n\n')
    )
    nq, _ = client_with(script)
    events = list(nq.stream.prices(["SBER"]))
    assert [e.kind for e in events] == ["connected", "price", "revoked"]
    assert len(script.requests) == 1


@pytest.mark.parametrize("symbols", [[], ["bad symbol"], ["A/B"], ["x" * 33], [""], ["SBER,GAZP"]])
def test_symbols_that_could_smuggle_a_topic_are_refused_before_any_request(symbols):
    script = Script(sse())
    nq, _ = client_with(script)
    with pytest.raises(NyquistError):
        nq.stream.prices(symbols)
    assert script.requests == []


def test_the_read_timeout_is_longer_than_the_servers_keepalive():
    assert STREAM_TIMEOUT.read is not None and STREAM_TIMEOUT.read > 15
