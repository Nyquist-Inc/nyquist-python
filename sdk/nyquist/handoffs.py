"""Handoffs sub-client — wraps ``/api/studio/sdk/handoffs`` (leaf -> notebook, notebook -> leaf).

The portal's «Open in Studio» button hands the *call* a leaf made (method, path, query, body)
and the leaf's view to the server. This client brings it into a notebook and brings the run
back to the leaf:

    nyq handoff pull <id>                 # terminal: writes <leaf>-<id>.ipynb into this folder

    nq = Nyquist()
    nq.handoffs.use("<id>")               # the runs below carry the handoff id
    result = nq.request("POST", "/api/stress/test", json={...})
    nq.handoffs.run_url(nq.last_run_id)   # the run in My Runs; «Open on its page» opens the leaf

The calculation always runs on the Nyquist server. A run whose inputs equal the leaf's own
opens back on that leaf; edit the inputs and the run keeps its origin but not the leaf's view
(the card says the inputs changed). A handoff is yours alone: another user, or another firm,
gets a 404.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ._path import segment
from .errors import NyquistError

if TYPE_CHECKING:
    from .client import Nyquist

#: Request header that tags a run with its handoff (server: ``leaf_handoff.HEADER``).
HEADER = "X-Nyquist-Handoff"
DEFAULT_PORTAL_URL = "https://nyquist.pro"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12}$")
_FILENAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\.ipynb$")


def _checked_id(handoff_id: object) -> str:
    text = str(handoff_id)
    if not _ID_RE.match(text):
        raise NyquistError(None, "a handoff id is 12 characters of A-Z a-z 0-9 _ -")
    return text


class Handoffs:
    """Read a handoff, write its notebook, tag runs with it, link a run back to its leaf."""

    def __init__(self, nq: Nyquist) -> None:
        self._nq = nq

    def get(self, handoff_id: str) -> dict[str, Any]:
        """The handoff and its notebook (``nbformat`` dict under ``notebook``).

        Wraps ``GET /api/studio/sdk/handoffs/{id}``. 404 when it is not yours, expired or absent.
        """
        hid = _checked_id(handoff_id)
        return self._nq._request("GET", f"/api/studio/sdk/handoffs/{segment(hid)}")

    def use(self, handoff_id: str) -> str:
        """Tag every later request of this client with the handoff.

        Only runs of the endpoints the leaf called are marked on the server; other calls pass
        through unmarked. Returns the id.
        """
        hid = _checked_id(handoff_id)
        self._nq._client.headers[HEADER] = hid
        return hid

    def clear(self) -> None:
        """Stop tagging requests."""
        self._nq._client.headers.pop(HEADER, None)

    def pull(
        self, handoff_id: str, directory: str | os.PathLike[str] = ".", *, force: bool = False,
    ) -> Path:
        """Write the handoff's notebook into ``directory`` and return its path.

        Refuses to overwrite an existing file unless ``force`` (the notebook may hold your edits).
        """
        import json  # noqa: PLC0415 - stdlib, only needed here

        data = self.get(handoff_id)
        name = str(data.get("filename", ""))
        if not _FILENAME_RE.match(name):
            raise NyquistError(None, "the server sent a notebook name this client will not write")
        target = Path(directory) / name
        if target.exists() and not force:
            raise NyquistError(
                None, f"{target} already exists; pass force=True (--force) to overwrite it",
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data["notebook"], indent=1, ensure_ascii=False)
        target.write_text(text + "\n", encoding="utf-8")
        return target

    def run_url(self, run_id: str | None) -> str:
        """Link to the run in My Runs (ANL-28); ``NYQUIST_PORTAL_URL`` overrides the host.

        ``run_id`` is ``nq.last_run_id``: the id the server printed on the response. A run card
        exists only for endpoints that record runs.
        """
        base = os.getenv("NYQUIST_PORTAL_URL", DEFAULT_PORTAL_URL).rstrip("/")
        if not run_id:
            raise NyquistError(None, "no run yet: make a request first (nq.last_run_id is empty)")
        return f"{base}/analytics?method=my-runs&run={quote(str(run_id), safe='')}"
