"""Stress sub-client — wraps the synchronous ``/api/stress/*`` endpoints.

Also hosts :func:`_poll_job`, the shared submit→poll helper used by
:class:`~nyquist.backtest.Backtest` (one polling implementation).
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from .errors import NyquistError

if TYPE_CHECKING:
    from .client import Nyquist


class Stress:
    """Portfolio stress-testing over the synchronous endpoints. Reachable with an API key.

    There is no queued variant: ``POST /api/stress/submit`` answers 400 (no
    computation stands behind the queue), so ``submit`` / ``job`` / ``run`` were
    removed rather than left pointing at a refusal.
    """

    def __init__(self, nq: Nyquist) -> None:
        self._nq = nq

    def test(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Stress a book given by return/covariance inputs and scenarios.

        Wraps ``POST /api/stress/test``. ``payload`` is the raw request body
        (``mu`` or ``factor_shock``, ``cov_matrix``, ``initial_capital``,
        ``risk_free_rate``, ``gamma``, ``scenarios``, ``weights`` ...).
        """
        return self._nq._request("POST", "/api/stress/test", json_body=payload)

    def symbol_test(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Stress a book given by tickers: returns and covariance come from the Golden Record.

        Wraps ``POST /api/stress/symbol/test``.
        """
        return self._nq._request("POST", "/api/stress/symbol/test", json_body=payload)

    def scenarios(self) -> Any:
        """List available historical crisis scenarios.

        Wraps ``GET /api/stress/historical-scenarios``.
        """
        return self._nq._request("GET", "/api/stress/historical-scenarios")


def _poll_job(
    nq: Nyquist,
    job_path: str,
    *,
    poll_interval: float = 2.0,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Poll ``GET {job_path}`` until ``status`` is terminal or ``timeout`` elapses.

    Used by ``Backtest.run_async`` — the async-job
    contract is identical across worker domains. Returns the job's
    ``result`` on ``completed``; raises :class:`NyquistError` on ``failed``
    (carrying the job's ``error``) or on timeout.
    """
    deadline = time.monotonic() + timeout
    while True:
        status = nq._request("GET", job_path)
        state = status.get("status")
        if state == "completed":
            return status.get("result")
        if state == "failed":
            raise NyquistError(
                None, f"job failed: {status.get('error', 'unknown error')}"
            )
        if time.monotonic() >= deadline:
            raise NyquistError(
                None,
                f"job did not complete within {timeout}s "
                f"(last status: {state!r})",
            )
        time.sleep(poll_interval)


__all__ = ["Stress"]
