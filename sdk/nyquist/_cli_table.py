"""Plain-text output of ``nyq admin``: a JSON dump for scripts and an aligned table for people."""
from __future__ import annotations

import json
from typing import IO, Any


def dump(data: Any, out: IO[str]) -> None:
    json.dump(data, out, indent=2, default=str)
    out.write("\n")


def cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        return " ".join(f"{k}={cell(v)}" for k, v in value.items())
    if isinstance(value, list):
        return ",".join(cell(v) for v in value) or "-"
    return str(value)


def table(rows: list[dict[str, Any]], columns: tuple[str, ...], out: IO[str]) -> None:
    if not rows:
        print("(none)", file=out)
        return
    cells = [[cell(r.get(c)) for c in columns] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(columns)]
    print("  ".join(c.upper().ljust(w) for c, w in zip(columns, widths, strict=True)), file=out)
    for row in cells:
        print("  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)).rstrip(), file=out)
