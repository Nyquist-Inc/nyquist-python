"""Stream sub-client — live alerts and prices that reconnect and say so when they drop.

Two generators, both of :class:`StreamEvent`::

    for event in nq.stream.alerts():
        if event.kind == "alert":
            handle(event.data)
        elif event.kind == "disconnected":
            log(event.data["reason"])          # a drop is an event, never silence

    for event in nq.stream.prices(["SBER", "GAZP"]):
        if event.kind == "price":
            print(event.data["topic"], event.data["data"])

Event kinds (the same for both streams unless noted):

* ``connected``    — a connection is open; ``resumed`` is true after a reconnect.
* ``alert`` / ``price`` — a record. Alerts carry the feed entry as stored (``alert_id`` first).
* ``gap``          — (alerts) the cursor left the feed window: entries between it and the
  first one received may be missing. The window follows; de-duplicate by ``alert_id``.
* ``disconnected`` — the connection ended: ``reason`` (``stream_closed``, ``session_limit``,
  ``feed_unavailable``, an HTTP status, a transport error class) and ``attempt``. The stream then
  waits (exponential back-off, capped) and reconnects. Prices are not replayed after a reconnect;
  alerts resume from the last ``alert_id`` seen.
* ``revoked``      — (prices) the server withdrew a topic you no longer may read; the stream ends.

A 4xx answer (bad key, no access to a topic) is not retried: it raises :class:`NyquistError`.
``max_reconnects`` bounds consecutive failed reconnects; the default is to keep trying.
Alerts are your own feed only (your user, your firm); prices are the public market topics.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from ._sse import iter_lines, parse_sse
from .errors import NyquistError

if TYPE_CHECKING:
    from .client import Nyquist

ALERTS_PATH = "/api/alerts/stream"
PRICES_PATH = "/api/v1/stream/sse"
#: The server sends a keep-alive comment every 15 s; silence for 45 s is a dead connection.
STREAM_TIMEOUT = httpx.Timeout(30.0, read=45.0)
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
#: A connection that stood this long counts as healthy: its end does not grow the back-off.
HEALTHY_SECONDS = 60.0
_SYMBOL = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


@dataclass(frozen=True)
class StreamEvent:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


class _Retry(Exception):
    """The connection failed in a way worth another try; ``reason`` is shown to the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Session:
    """What a decoder may change between frames of one connection."""

    cursor: str | None = None
    reason: str | None = None
    planned: bool = False
    stop: bool = False


Decoder = Callable[[str, dict[str, Any], _Session], list[StreamEvent]]


def _decode_alert_frame(event: str, data: dict[str, Any], session: _Session) -> list[StreamEvent]:
    if event == "ready":
        session.cursor = session.cursor or data.get("cursor")
        return []
    if event == "alert":
        session.cursor = str(data.get("alert_id") or session.cursor or "") or None
        return [StreamEvent("alert", data)]
    if event == "gap":
        return [StreamEvent("gap", data)]
    if event == "error":
        session.reason = str(data.get("reason") or "server_error")
    elif event == "end":
        session.reason = str(data.get("reason") or "session_limit")
        session.planned = True
    return []


def _decode_price_frame(event: str, data: dict[str, Any], session: _Session) -> list[StreamEvent]:
    kind = data.get("type")
    if kind == "data":
        return [StreamEvent("price", {"topic": data.get("topic"), "data": data.get("data")})]
    if kind == "revoked":
        session.stop = True
        return [StreamEvent("revoked", {"topics": list(data.get("topics") or [])})]
    return []


class Stream:
    """``nq.stream`` — see the module docstring."""

    def __init__(self, nq: Nyquist, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._nq = nq
        self._sleep = sleep

    def alerts(
        self, after: str | None = None, *, max_reconnects: int | None = None
    ) -> Iterator[StreamEvent]:
        """Your new alert-feed entries; ``after`` is the last ``alert_id`` you received."""
        return self._run(ALERTS_PATH, {}, _decode_alert_frame, after, max_reconnects)

    def prices(
        self, symbols: Sequence[str], *, max_reconnects: int | None = None
    ) -> Iterator[StreamEvent]:
        """Public market prices for ``symbols``; not replayed after a reconnect."""
        topics = []
        for symbol in symbols:
            if not isinstance(symbol, str) or not _SYMBOL.match(symbol):
                raise NyquistError(None, f"{symbol!r} is not a symbol this stream accepts")
            topics.append(f"market:{symbol}")
        if not topics:
            raise NyquistError(None, "name at least one symbol")
        return self._run(
            PRICES_PATH, {"topics": ",".join(topics)}, _decode_price_frame, None, max_reconnects
        )

    # -- the reconnecting loop ----------------------------------------------------

    def _run(
        self,
        path: str,
        params: dict[str, str],
        decode: Decoder,
        cursor: str | None,
        max_reconnects: int | None,
    ) -> Iterator[StreamEvent]:
        failures = 0
        opened_before = False
        while True:
            session = _Session(cursor=cursor)
            opened_at: float | None = None
            try:
                for item in self._connection(path, params, decode, session, resumed=opened_before):
                    if item.kind == "connected":
                        opened_before = True
                        opened_at = time.monotonic()
                    else:
                        failures = 0  # a record arrived: the connection is healthy
                    yield item
                    if session.stop:
                        return
                reason = session.reason or "stream_closed"
            except _Retry as retry:
                reason = retry.reason
            except httpx.HTTPError as exc:
                reason = type(exc).__name__
            cursor = session.cursor or cursor
            if opened_at is not None and time.monotonic() - opened_at >= HEALTHY_SECONDS:
                failures = 0  # it stood for a while: this is a drop, not a flapping server
            if not session.planned:
                failures += 1
            yield StreamEvent(
                "disconnected", {"reason": reason, "attempt": failures, "planned": session.planned}
            )
            if max_reconnects is not None and failures > max_reconnects:
                raise NyquistError(
                    None, f"the stream stayed down: {failures} failed reconnects ({reason})"
                )
            if not session.planned:
                self._sleep(min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (failures - 1)))

    def _connection(
        self,
        path: str,
        params: dict[str, str],
        decode: Decoder,
        session: _Session,
        *,
        resumed: bool,
    ) -> Iterator[StreamEvent]:
        headers = {"Accept": "text/event-stream"}
        if session.cursor:
            headers["Last-Event-ID"] = session.cursor
        with self._nq._client.stream(
            "GET", path, params=params or None, headers=headers, timeout=STREAM_TIMEOUT
        ) as resp:
            if resp.status_code >= 400:
                resp.read()
                if resp.status_code < 500 and resp.status_code != 429:
                    raise NyquistError(resp.status_code, _detail(resp))
                raise _Retry(f"http_{resp.status_code}")
            if not resp.headers.get("content-type", "").startswith("text/event-stream"):
                raise NyquistError(
                    resp.status_code,
                    f"{path} did not answer with an event stream "
                    f"— is {self._nq.base_url} the Nyquist API?",
                )
            yield StreamEvent("connected", {"resumed": resumed, "cursor": session.cursor})
            for event, data in parse_sse(iter_lines(resp.iter_text())):
                yield from decode(event, data, session)
                if session.reason is not None or session.stop:
                    return


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text or resp.reason_phrase
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])
    return resp.text or resp.reason_phrase


__all__ = ["Stream", "StreamEvent"]
