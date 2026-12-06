"""One caller-supplied value as one URL path segment."""
from __future__ import annotations

from urllib.parse import quote

from .errors import NyquistError

#: ``quote`` leaves ``.`` as it is and httpx resolves ``.``/``..`` against the
#: path; an empty value drops the segment. No encoding turns these into values.
_NOT_A_SEGMENT = frozenset({"", ".", ".."})


def segment(value: object) -> str:
    """``value`` percent-encoded so it fills exactly one segment of its path.

    Raw, a ticker or an id chooses the request target: ``/`` adds a segment,
    ``?`` starts a query string, ``#`` cuts the rest of the path off and ``%``
    smuggles an escape the server decodes. ``quote(..., safe="")`` escapes all
    of them; a dot-segment or an empty value is refused before any request.
    """
    text = str(value)
    if text in _NOT_A_SEGMENT:
        raise NyquistError(None, f"{text!r} cannot be a path segment")
    return quote(text, safe="")
