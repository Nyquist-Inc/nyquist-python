"""Nyquist — Python SDK for the Nyquist quantitative financial operating platform and API.

Quickstart::

    from nyquist import Nyquist

    nq = Nyquist()                       # reads NYQUIST_API_KEY from the env
    df = nq.marketdata.history("NVDA")   # date-indexed OHLCV DataFrame
    ans = nq.ontology.ask("largest counterparty exposure?")
    print(ans.answer)
    call = nq.desk.debate("NVDA")        # bull vs bear, then a verdict
"""
from __future__ import annotations

from .client import Nyquist
from .desk import Debate, Turn
from .errors import NyquistError
from .ontology import AskResult
from .stream import StreamEvent
from .tools import ToolSearch
from .webhooks import construct_event, verify_signature

__version__ = "0.6.0"
__all__ = [
    "AskResult", "Debate", "Nyquist", "NyquistError", "StreamEvent", "ToolSearch", "Turn",
    "__version__",
    "construct_event", "verify_signature",
]
