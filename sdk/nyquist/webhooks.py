"""Webhooks sub-client — wraps ``/api/webhooks/*`` (firm administrators only).

A subscription sends signed events to an https address the administrator names. An event carries
the id of the object and a link to the API path where *your own key* fetches it — never the
content. The signing secret comes back **once**, from :meth:`Webhooks.create` and
:meth:`Webhooks.rotate_secret`; keep it, only a sealed copy is stored on the server.

Receiving side::

    from nyquist import construct_event

    event = construct_event(secret, request_body_bytes, request.headers["Nyquist-Signature"])
    if event["type"] == "alert.fired":
        ...   # fetch event["ref"]["id"] from event["link"] with your key
    if event["type"] == "run.completed":
        # event["data"] = {"route": "POST /api/risk/var", "as_of": "...", "status": "ok"}
        card = nq.runs.get(event["ref"]["id"])    # inputs and results stay behind your key

``run.completed`` is sent for every run record your firm writes (a leaf, the SDK, a notebook, a
nightly job); ``brief.ready`` when a morning book brief is built (``data``: ``as_of``, ``trigger``,
``run_id``). Their ``data`` holds only those fields: never a run's inputs or results, never the
text of an error or of a brief.

Needs an API key of a ``firm_admin`` user. Anyone else gets a 403 :class:`NyquistError`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import _signature
from ._path import segment
from .errors import NyquistError

if TYPE_CHECKING:
    from .client import Nyquist

SIGNATURE_HEADER = _signature.SIGNATURE_HEADER
TOLERANCE_SECONDS = _signature.TOLERANCE_SECONDS


def verify_signature(
    secret: str,
    body: bytes,
    header: str,
    *,
    tolerance: int = TOLERANCE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """True when ``header`` (the ``Nyquist-Signature`` value) signs exactly ``body``, freshly.

    ``body`` must be the raw request bytes, not re-serialised JSON.
    """
    return _signature.verify(secret, body, header, tolerance=tolerance, now=now)


def construct_event(
    secret: str,
    body: bytes,
    header: str,
    *,
    tolerance: int = TOLERANCE_SECONDS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The event as a dict, or :class:`NyquistError` when the signature does not verify."""
    if not verify_signature(secret, body, header, tolerance=tolerance, now=now):
        raise NyquistError(None, "the webhook signature does not match, or it is too old")
    try:
        event = json.loads(body)
    except ValueError:
        raise NyquistError(None, "the webhook body is not JSON") from None
    if not isinstance(event, dict):
        raise NyquistError(None, "the webhook body is not an object")
    return event


class Webhooks:
    def __init__(self, nq: Nyquist) -> None:
        self._nq = nq

    def events(self) -> list[dict[str, Any]]:
        """The event catalog: type, object kind, API path, meaning. ``GET /api/webhooks/events``."""
        return self._nq._request("GET", "/api/webhooks/events")

    def list(self) -> list[dict[str, Any]]:
        """Your firm's subscriptions (no secrets). ``GET /api/webhooks/subscriptions``."""
        return self._nq._request("GET", "/api/webhooks/subscriptions")

    def create(
        self, url: str, events: Sequence[str], description: str | None = None
    ) -> dict[str, Any]:
        """Subscribe ``url`` (https, public host) to ``events``; the reply carries ``secret`` once.

        ``POST /api/webhooks/subscriptions``.
        """
        body: dict[str, Any] = {"url": url, "events": list(events)}
        if description is not None:
            body["description"] = description
        return self._nq._request("POST", "/api/webhooks/subscriptions", json_body=body)

    def update(
        self,
        subscription_id: str,
        *,
        url: str | None = None,
        events: Sequence[str] | None = None,
        description: str | None = None,
        active: bool | None = None,
    ) -> dict[str, Any]:
        """Change a subscription, leaving omitted fields as they are.

        ``PATCH /api/webhooks/subscriptions/{id}``.
        """
        body = {
            key: value
            for key, value in (
                ("url", url),
                ("events", None if events is None else list(events)),
                ("description", description),
                ("active", active),
            )
            if value is not None
        }
        return self._nq._request(
            "PATCH", f"/api/webhooks/subscriptions/{segment(subscription_id)}", json_body=body
        )

    def delete(self, subscription_id: str) -> dict[str, Any]:
        """Remove a subscription and its queue (the attempt log stays).

        ``DELETE /api/webhooks/subscriptions/{id}``.
        """
        return self._nq._request(
            "DELETE", f"/api/webhooks/subscriptions/{segment(subscription_id)}"
        )

    def rotate_secret(self, subscription_id: str) -> dict[str, Any]:
        """A new signing secret (in the reply, once); the old one stops verifying at once.

        ``POST /api/webhooks/subscriptions/{id}/rotate-secret``.
        """
        return self._nq._request(
            "POST", f"/api/webhooks/subscriptions/{segment(subscription_id)}/rotate-secret"
        )

    def ping(self, subscription_id: str) -> dict[str, Any]:
        """Send a signed ``webhook.ping`` now; the reply is what your server answered.

        ``POST /api/webhooks/subscriptions/{id}/ping``.
        """
        return self._nq._request(
            "POST", f"/api/webhooks/subscriptions/{segment(subscription_id)}/ping"
        )

    def attempts(self, subscription_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """The delivery log, newest first: status code and outcome class of every attempt.

        ``GET /api/webhooks/subscriptions/{id}/attempts``.
        """
        return self._nq._request(
            "GET",
            f"/api/webhooks/subscriptions/{segment(subscription_id)}/attempts",
            params={"limit": limit},
        )


__all__ = ["Webhooks", "construct_event", "verify_signature"]
