"""``nq.request`` — the generic call the portal's «Copy as SDK code» snippet uses."""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from nyquist import Nyquist, NyquistError

from .conftest import make_client


def test_request_post_sends_json_with_the_client_headers():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["key"] = request.headers.get("x-api-key")
        seen["accept"] = request.headers.get("accept")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"var": 0.03})

    out = make_client(handler).request("POST", "/api/risk/var", json={"returns": [0.01, -0.02]})
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/risk/var"
    assert seen["key"] == "nyquist_test-key"
    assert seen["accept"] == "application/json"
    assert seen["body"] == {"returns": [0.01, -0.02]}
    assert out == {"var": 0.03}


def test_request_get_carries_params_and_drops_none():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["query"] = dict(request.url.params)
        return httpx.Response(200, json=[])

    make_client(handler).request("GET", "/api/x", params={"a": 1, "b": None})
    assert seen["method"] == "GET"
    assert seen["query"] == {"a": "1"}


@pytest.mark.parametrize("method", ["put", "PATCH", "Delete"])
def test_request_other_verbs_are_upper_cased(method: str):
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        return httpx.Response(200, json={})

    make_client(handler).request(method, "/api/x", json={})
    assert seen["method"] == method.upper()


def test_request_error_is_a_nyquist_error_with_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "bad horizon"})

    with pytest.raises(NyquistError) as exc:
        make_client(handler).request("POST", "/api/risk/var", json={})
    assert exc.value.status_code == 422
    assert exc.value.detail == "bad horizon"


def test_request_transport_failure_is_a_nyquist_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(NyquistError) as exc:
        make_client(handler).request("GET", "/api/x")
    assert exc.value.status_code is None


def test_request_returns_text_for_a_non_json_reply():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="a,b\n1,2", headers={"content-type": "text/csv"})

    assert make_client(handler).request("GET", "/api/x") == "a,b\n1,2"


def test_request_refuses_an_unknown_method_before_any_request():
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    with pytest.raises(NyquistError, match="method"):
        make_client(handler).request("TRACE", "/api/x")
    assert sent == []


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/steal",
        "//evil.example/steal",
        "api/x",
        "",
        "http://api.test/api/x",
        "/\\evil.example/x",
    ],
)
def test_request_refuses_a_path_that_could_leave_the_api_host(path: str):
    """An absolute URL would carry the X-API-Key header to another host."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    nq = make_client(handler)
    with pytest.raises(NyquistError, match="path"):
        nq.request("GET", path)
    assert sent == []


def test_get_and_post_share_the_same_path_guard():
    nq = make_client(lambda request: httpx.Response(200, json={}))
    with pytest.raises(NyquistError, match="path"):
        nq.get("https://evil.example/x")
    with pytest.raises(NyquistError, match="path"):
        nq.post("https://evil.example/x", json={})


def test_request_error_text_never_quotes_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with pytest.raises(NyquistError) as exc:
        make_client(handler).request("POST", "/api/x", json={})
    assert "nyquist_test-key" not in str(exc.value)


def test_request_without_a_key_fails_like_every_other_call(monkeypatch):
    monkeypatch.delenv("NYQUIST_API_KEY", raising=False)
    with pytest.raises(NyquistError, match="NYQUIST_API_KEY"):
        Nyquist(base_url="https://api.test")
