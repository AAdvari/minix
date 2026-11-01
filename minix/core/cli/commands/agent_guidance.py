"""Managed blocks in agent guidance files (``AGENTS.md``, ``CLAUDE.md``).

Minix owns the text between the BEGIN/END markers; everything outside them
belongs to the project and is preserved byte for byte.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import re

BEGIN_PREFIX = "<!-- BEGIN MINIX"
END_MARKER = "<!-- END MINIX -->"

# sha256 of every AGENTS.md that earlier Minix versions shipped. A project file
# identical to one of these was never edited, so it is replaced outright.
KNOWN_TEMPLATE_SHA256 = frozenset(
    {
        "a4685ff4b4f9621c25a2cdc58ccc30fa3f7eec77e89234f48aa443d3f2954b6b",
        "f0f387d3b5fea08f802f736313e83e440c8cc360c77e95acf3c7bf1184c5c0b7",
        "cbdfbffec77f5e5fc85145ec6b9ea072c6307fb44fbe94c056dbbbc6904782ee",
        "dd53cb4cb4e802bce2865b3a322efa488d04357c2c4ceb6353561fc4fc3252e5",
        "72507d929174a6ad4d387a6a1a6f2893cc0d549218f862ba694b4a77c75de1e2",
    }
)

_BEGIN_RE = re.compile(r"^" + re.escape(BEGIN_PREFIX), re.MULTILINE)
_END_RE = re.compile(r"^" + re.escape(END_MARKER), re.MULTILINE)
_VERSION_RE = re.compile(r", minix [^;]*;")


class ManagedBlockError(ValueError):
    """The managed markers in a file are missing a half, duplicated, or out of order."""


def installed_version() -> str:
    try:
        return importlib.metadata.version("minix")
    except importlib.metadata.PackageNotFoundError:
        return "0+unknown"


def _span(text: str) -> tuple[int, int] | None:
    begins = [m.start() for m in _BEGIN_RE.finditer(text)]
    ends = [m.end() for m in _END_RE.finditer(text)]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise ManagedBlockError("expected exactly one BEGIN MINIX ... END MINIX block")
    return begins[0], ends[0]


def extract_block(text: str) -> str | None:
    span = _span(text)
    return None if span is None else text[span[0] : span[1]]


def stamp(block: str, version: str) -> str:
    first, sep, rest = block.partition("\n")
    return _VERSION_RE.sub(f", minix {version};", first, count=1) + sep + rest


def merge_managed(existing: str | None, block: str) -> str:
    if existing is None:
        return block + "\n"
    if hashlib.sha256(existing.encode("utf-8")).hexdigest() in KNOWN_TEMPLATE_SHA256:
        return block + "\n"
    newline = "\r\n" if "\r\n" in existing else "\n"
    block = block.replace("\r\n", "\n").replace("\n", newline)
    span = _span(existing)
    if span is None:
        return block + newline + newline + existing
    return existing[: span[0]] + block + existing[span[1] :]
