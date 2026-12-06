"""``nq.runs`` - the run card by your key (hermetic MockTransport)."""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from nyquist import NyquistError

from .conftest import make_client


def recorder(reply=None, status=200):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=reply if reply is not None else {})

    return make_client(handler), seen


def test_get_reads_the_card_of_one_run_by_id():
    nq, seen = recorder({"run_id": "r1", "status": "ok"})
    card = nq.runs.get("r1")
    assert card["run_id"] == "r1"
    (request,) = seen
    assert (request.method, request.url.path) == ("GET", "/api/ontology/runs/r1")
    assert request.headers["x-api-key"] == "nyquist_test-key"


def test_get_takes_the_last_run_id_when_none_is_given():
    nq, seen = recorder({"run_id": "r9"})
    nq.last_run_id = "r9"
    nq.runs.get()
    assert seen[0].url.path == "/api/ontology/runs/r9"


def test_get_without_any_run_is_refused_before_a_request():
    nq, seen = recorder({})
    with pytest.raises(NyquistError):
        nq.runs.get()
    assert seen == []


def test_the_run_id_fills_exactly_one_path_segment():
    nq, seen = recorder({})
    for bad in (".", ".."):
        with pytest.raises(NyquistError):
            nq.runs.get(bad)
    nq.runs.get("a/b")
    nq.runs.get("../x")
    assert [r.url.raw_path for r in seen] == [
        b"/api/ontology/runs/a%2Fb",
        b"/api/ontology/runs/..%2Fx",
    ]


def test_list_sends_the_filters_and_returns_the_rows():
    nq, seen = recorder({"results": [{"run_id": "r1"}], "total": 1})
    since = datetime(2026, 11, 1, tzinfo=UTC)
    out = nq.runs.list(status="ok", label="var_parametric", since=since, limit=20, offset=40)
    assert out["total"] == 1
    (request,) = seen
    assert request.url.path == "/api/ontology/runs"
    assert dict(request.url.params) == {
        "status": "ok",
        "label": "var_parametric",
        "since": since.isoformat(),
        "limit": "20",
        "offset": "40",
    }


def test_a_run_that_is_not_yours_is_a_404_error():
    nq, _ = recorder({"detail": "run not found"}, status=404)
    with pytest.raises(NyquistError) as raised:
        nq.runs.get("someone-elses")
    assert raised.value.status_code == 404


def test_lineage_and_compare_hit_their_paths():
    nq, seen = recorder({})
    nq.runs.lineage("r1", depth=2)
    nq.runs.compare("r1", "r2")
    assert [(r.url.path, dict(r.url.params)) for r in seen] == [
        ("/api/ontology/runs/r1/lineage", {"depth": "2"}),
        ("/api/ontology/runs/diff", {"a": "r1", "b": "r2"}),
    ]
