"""Runs sub-client - wraps ``/api/ontology/runs*`` (the run card, by your API key).

Every calculation your key makes on a recording endpoint leaves a run card: who ran it, which
route, the inputs (secrets removed), the objects it produced, when and how it ended. The server
sends the id of the latest one back in ``X-Nyquist-Run-Id``, which the client keeps as
``nq.last_run_id``::

    nq.risk.var(returns)
    card = nq.runs.get()               # the card of the call you just made
    card = nq.runs.get("a1b2c3d4")     # or any run of yours

You read only your own runs, in your own firm. A run that is someone else's, or from another
firm, is a 404 like one that does not exist. A key made for a BI tool (scope ``bi_feed``) does not
pass here. Reading is all this client does; a run is written by the server, never by the client.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from ._path import segment
from .errors import NyquistError

if TYPE_CHECKING:
    from .client import Nyquist


class Runs:
    def __init__(self, nq: Nyquist) -> None:
        self._nq = nq

    def _id(self, run_id: str | None) -> str:
        chosen = run_id if run_id is not None else self._nq.last_run_id
        if not chosen:
            raise NyquistError(
                None, "no run id given and this client has not made a recorded call yet"
            )
        return segment(chosen)

    def get(self, run_id: str | None = None) -> dict[str, Any]:
        """The card of one of your runs; without an id, the latest call of this client.

        ``GET /api/ontology/runs/{run_id}``.
        """
        return self._nq._request("GET", f"/api/ontology/runs/{self._id(run_id)}")

    def list(
        self,
        *,
        status: str | None = None,
        label: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Your runs, newest first: ``{"results": [...], "total": n}`` (``total`` is this page).

        ``GET /api/ontology/runs``.
        """
        return self._nq._request(
            "GET",
            "/api/ontology/runs",
            params={
                "status": status,
                "label": label,
                "since": since.isoformat() if since else None,
                "until": until.isoformat() if until else None,
                "limit": limit,
                "offset": offset,
            },
        )

    def lineage(
        self, run_id: str | None = None, *, depth: int | None = None, kind: str | None = None
    ) -> dict[str, Any]:
        """Where the numbers of a run come from: inputs, objects, sources and runs beneath it.

        ``GET /api/ontology/runs/{run_id}/lineage``.
        """
        return self._nq._request(
            "GET",
            f"/api/ontology/runs/{self._id(run_id)}/lineage",
            params={"depth": depth, "kind": kind},
        )

    def compare(self, a: str, b: str) -> dict[str, Any]:
        """The difference between the inputs and the results of two of your runs.

        ``GET /api/ontology/runs/diff``.
        """
        return self._nq._request("GET", "/api/ontology/runs/diff", params={"a": a, "b": b})


__all__ = ["Runs"]
