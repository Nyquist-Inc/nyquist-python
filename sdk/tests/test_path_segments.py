"""F34: a caller-supplied value fills ONE path segment and never moves the request.

Every sub-client that puts a ticker, an id or a server-returned job id into a
path must percent-encode it. Raw, ``..`` is collapsed by httpx, ``?`` starts a
query string, ``#`` cuts the rest of the path off and ``/`` adds a segment —
so the value, not the SDK, would choose which endpoint the key is sent to.
"""
from __future__ import annotations

import contextlib

import httpx
import pytest

from nyquist import Nyquist, NyquistError

from .conftest import make_client

#: Every character that can move a request, in one value.
_HOSTILE = "x/../../../execution-ledger/sync?as_of=1&limit=9#frag"


def _handler(value: str, sent: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        path = request.url.path
        if path.endswith("/submit"):
            return httpx.Response(202, json={"job_id": value, "status": "enqueued"})
        if "/job/" in path:
            return httpx.Response(200, json={"status": "completed", "result": {}})
        if path.endswith("/data"):
            return httpx.Response(200, text="a\n1\n", headers={"content-type": "text/csv"})
        if path.startswith("/api/datasets/"):
            return httpx.Response(200, json={"format": "csv"})
        return httpx.Response(200, json={})

    return handler


#: (call, the decoded paths it must request, in order). ``v`` is the value.
_BUILDERS = [
    ("marketdata.history", lambda nq, v: nq.marketdata.history(v),
     ["/api/market-data/history/{v}"]),
    ("marketdata.price", lambda nq, v: nq.marketdata.price(v),
     ["/api/market-data/stock/{v}"]),
    ("marketdata.fx base", lambda nq, v: nq.marketdata.fx(v),
     ["/api/market-data/currency/{v}/USD"]),
    ("marketdata.fx quote", lambda nq, v: nq.marketdata.fx("EUR", v),
     ["/api/market-data/currency/EUR/{v}"]),
    ("datasets.get", lambda nq, v: nq.datasets.get(v), ["/api/datasets/{v}"]),
    ("datasets.load", lambda nq, v: nq.datasets.load(v),
     ["/api/datasets/{v}", "/api/datasets/{v}/data"]),
    ("datasets.delete", lambda nq, v: nq.datasets.delete(v), ["/api/datasets/{v}"]),
    ("crypto.chart", lambda nq, v: nq.crypto.chart(v),
     ["/api/crypto-data/coingecko/coin/{v}/chart"]),
    ("agents.chat", lambda nq, v: nq.agents.chat(v, "hello"), ["/api/agents/{v}/chat"]),
    ("backtest.job", lambda nq, v: nq.backtest.job(v), ["/api/backtest/job/{v}"]),
    ("portfolio.get", lambda nq, v: nq.portfolio.get(v), ["/api/portfolio/plans/{v}"]),
]

#: The job id comes back from the server; it is put into a path all the same.
_SERVER_SUPPLIED = [
    ("backtest.run_async", lambda nq: nq.backtest.run_async({}, poll_interval=0, timeout=0),
     ["/api/backtest/submit", "/api/backtest/job/{v}"]),
]


def _ids(cases):
    return [c[0] for c in cases]


@pytest.mark.parametrize(("name", "call", "paths"), _BUILDERS, ids=_ids(_BUILDERS))
def test_a_hostile_value_stays_one_segment_of_its_own_route(name, call, paths):
    sent: list[httpx.Request] = []
    call(make_client(_handler(_HOSTILE, sent)), _HOSTILE)
    assert [r.url.path for r in sent] == [p.format(v=_HOSTILE) for p in paths]
    for request in sent:
        assert "as_of" not in request.url.params
        assert b"/../" not in request.url.raw_path


@pytest.mark.parametrize(("name", "call", "paths"), _SERVER_SUPPLIED, ids=_ids(_SERVER_SUPPLIED))
def test_a_hostile_job_id_from_the_server_stays_one_segment(name, call, paths):
    sent: list[httpx.Request] = []
    # A poll that strays off /job/ never sees "completed"; timeout=0 ends it
    # after one request so the stray path is what the assertion reports.
    with contextlib.suppress(NyquistError):
        call(make_client(_handler(_HOSTILE, sent)))
    assert [r.url.path for r in sent] == [p.format(v=_HOSTILE) for p in paths]


@pytest.mark.parametrize("value", ["..", ".", ""])
@pytest.mark.parametrize(("name", "call", "paths"), _BUILDERS, ids=_ids(_BUILDERS))
def test_a_dot_segment_or_empty_value_is_refused_before_any_request(name, call, paths, value):
    # ``quote`` leaves ``.`` alone, and httpx resolves ``.``/``..`` against the
    # path; an empty value drops the segment. No encoding makes them a value.
    sent: list[httpx.Request] = []
    with pytest.raises(NyquistError) as exc:
        call(make_client(_handler(value, sent)), value)
    assert sent == []
    assert exc.value.status_code is None


@pytest.mark.parametrize("value", ["^GSPC", "BRK.B", "EURUSD=X", "BTC-USD", "7203.T", "%2e%2e"])
def test_ordinary_values_arrive_unchanged_after_decoding(value):
    sent: list[httpx.Request] = []
    nq: Nyquist = make_client(_handler(value, sent))
    nq.marketdata.price(value)
    assert [r.url.path for r in sent] == [f"/api/market-data/stock/{value}"]
