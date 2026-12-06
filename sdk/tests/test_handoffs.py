"""``nq.handoffs`` / ``nq.last_run_id`` / ``nyq handoff pull`` (hermetic MockTransport)."""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from nyquist import NyquistError, cli

from .conftest import make_client

HID = "AbCdEf123456"
GONE = "Handoff not found or expired"
NOTEBOOK = {"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": []}


def _payload(**over: Any) -> dict[str, Any]:
    return {"id": HID, "filename": f"RSK-04-{HID}.ipynb", "notebook": NOTEBOOK, "calls": [], **over}


def test_use_tags_every_later_request_and_clear_stops_it():
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-nyquist-handoff"))
        return httpx.Response(200, json={})

    nq = make_client(handler)
    nq.request("GET", "/api/x")
    assert nq.handoffs.use(HID) == HID
    nq.request("GET", "/api/x")
    nq.handoffs.clear()
    nq.request("GET", "/api/x")
    assert seen == [None, HID, None]


@pytest.mark.parametrize(
    "bad", ["short", "../../etc/passwd", "AbCdEf12345 ", "AbCdEf123456\r\nX-A: 1", ""],
)
def test_a_handoff_id_that_is_not_an_id_never_reaches_a_header_or_a_path(bad: str):
    nq = make_client(lambda request: pytest.fail("no request expected"))
    with pytest.raises(NyquistError, match="12 characters"):
        nq.handoffs.use(bad)
    with pytest.raises(NyquistError, match="12 characters"):
        nq.handoffs.get(bad)


def test_the_run_id_of_the_latest_answer_is_kept_even_when_it_is_an_error():
    answers = iter([
        httpx.Response(200, json={}, headers={"X-Nyquist-Run-Id": "run-1"}),
        httpx.Response(200, json={}),
        httpx.Response(422, json={"detail": "bad"}, headers={"X-Nyquist-Run-Id": "run-2"}),
    ])
    nq = make_client(lambda request: next(answers))
    assert nq.last_run_id is None
    nq.request("GET", "/api/x")
    assert nq.last_run_id == "run-1"
    nq.request("GET", "/api/x")
    assert nq.last_run_id == "run-1", "an answer without the header keeps the previous id"
    with pytest.raises(NyquistError):
        nq.request("GET", "/api/x")
    assert nq.last_run_id == "run-2"


def test_get_reads_the_handoff_by_its_path():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"], seen["method"] = request.url.path, request.method
        return httpx.Response(200, json=_payload())

    assert make_client(handler).handoffs.get(HID)["id"] == HID
    assert (seen["method"], seen["path"]) == ("GET", f"/api/studio/sdk/handoffs/{HID}")


def test_somebody_elses_handoff_is_a_404_error():
    nq = make_client(lambda request: httpx.Response(404, json={"detail": GONE}))
    with pytest.raises(NyquistError) as err:
        nq.handoffs.get(HID)
    assert err.value.status_code == 404


def test_pull_writes_the_notebook_and_does_not_overwrite_your_edits(tmp_path: Path):
    nq = make_client(lambda request: httpx.Response(200, json=_payload()))
    path = nq.handoffs.pull(HID, tmp_path)
    assert path == tmp_path / f"RSK-04-{HID}.ipynb"
    assert json.loads(path.read_text(encoding="utf-8")) == NOTEBOOK
    path.write_text("my edits", encoding="utf-8")
    with pytest.raises(NyquistError, match="already exists"):
        nq.handoffs.pull(HID, tmp_path)
    assert path.read_text(encoding="utf-8") == "my edits"
    nq.handoffs.pull(HID, tmp_path, force=True)
    assert json.loads(path.read_text(encoding="utf-8")) == NOTEBOOK


@pytest.mark.parametrize(
    "name", ["../escape.ipynb", "/etc/x.ipynb", "a/b.ipynb", "x.py", "", ".ipynb"],
)
def test_pull_writes_only_a_plain_notebook_name(tmp_path: Path, name: str):
    nq = make_client(lambda request: httpx.Response(200, json=_payload(filename=name)))
    with pytest.raises(NyquistError, match="will not write"):
        nq.handoffs.pull(HID, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_run_url_points_at_my_runs_and_quotes_the_id(monkeypatch: pytest.MonkeyPatch):
    nq = make_client(lambda request: httpx.Response(200, json={}))
    monkeypatch.delenv("NYQUIST_PORTAL_URL", raising=False)
    assert nq.handoffs.run_url("abc-1") == "https://nyquist.pro/analytics?method=my-runs&run=abc-1"
    assert nq.handoffs.run_url("a b&c") == "https://nyquist.pro/analytics?method=my-runs&run=a%20b%26c"
    monkeypatch.setenv("NYQUIST_PORTAL_URL", "https://portal.test/")
    assert nq.handoffs.run_url("abc-1").startswith("https://portal.test/analytics?")


def test_run_url_without_a_run_says_so():
    nq = make_client(lambda request: httpx.Response(200, json={}))
    with pytest.raises(NyquistError, match="no run yet"):
        nq.handoffs.run_url(None)


# ── nyq handoff pull ─────────────────────────────────────────────────────────

_ENV = {"NYQUIST_API_KEY": "nyquist_k", "NYQUIST_BASE_URL": "https://api.test"}


def _run(argv, handler):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, transport=httpx.MockTransport(handler), env=_ENV, stdout=out, stderr=err,
                    config_path=Path("/nonexistent/nyquist/config.json"))
    return code, out.getvalue(), err.getvalue()


def test_the_terminal_verb_writes_the_notebook_into_the_folder(tmp_path: Path):
    code, out, _ = _run(["handoff", "pull", HID, "--dir", str(tmp_path)],
                        lambda request: httpx.Response(200, json=_payload()))
    assert code == 0 and f"RSK-04-{HID}.ipynb" in out
    assert (tmp_path / f"RSK-04-{HID}.ipynb").exists()


def test_the_terminal_verb_reports_a_refusal_not_a_traceback(tmp_path: Path):
    code, _, err = _run(["handoff", "pull", HID, "--dir", str(tmp_path)],
                        lambda request: httpx.Response(404, json={"detail": GONE}))
    assert code == 1 and "Handoff not found" in err
