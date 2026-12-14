"""The minix requirement a project declares in ``pyproject.toml`` or ``requirements.txt``.

It is the project's one list of minix features: its extras (``minix[postgresql,rag]``) say what pip or Poetry
installs, and the Docker files are generated from the same extras, so the two cannot disagree.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

# Where a project declares minix, in the order minix reads them.
DEPENDENCY_FILES = ("pyproject.toml", "requirements.txt")

_NAME = re.compile(r"^\s*minix\s*(?:\[(?P<extras>[^\]]*)\])?(?=[\s(<>=!~;,@]|$)", re.IGNORECASE)


@dataclass(frozen=True)
class MinixRequirement:
    """The file that requires minix, and the extras it asks for."""

    file: str
    extras: frozenset[str]


def _split(extras: str | None) -> set[str]:
    return {extra.strip().lower() for extra in (extras or "").split(",") if extra.strip()}


def _pep508_extras(requirement: str) -> set[str] | None:
    match = _NAME.match(requirement)
    return None if match is None else _split(match.group("extras"))


def requirement_extras(text: str, pyproject: bool) -> set[str] | None:
    """The extras of the minix requirement in ``text``, or None when it doesn't require minix."""
    if not pyproject:
        for line in text.splitlines():
            extras = _pep508_extras(line.split("#", 1)[0])
            if extras is not None:
                return extras
        return None
    data = tomllib.loads(text)
    for requirement in data.get("project", {}).get("dependencies", []):
        extras = _pep508_extras(requirement)
        if extras is not None:
            return extras
    poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("minix")
    if isinstance(poetry, str):
        return set()
    if isinstance(poetry, dict):
        return {str(extra).lower() for extra in poetry.get("extras", [])}
    return None


def find(root: Path, sources: Mapping[str, str] | None = None) -> MinixRequirement | None:
    """The first dependency file that requires minix. ``sources`` stands in for files not written yet."""
    for name in DEPENDENCY_FILES:
        if sources and name in sources:
            text = sources[name]
        elif (root / name).is_file():
            text = (root / name).read_text()
        else:
            continue
        extras = requirement_extras(text, pyproject=name == "pyproject.toml")
        if extras is not None:
            return MinixRequirement(name, frozenset(extras))
    return None


def with_extras(source: str, pyproject: bool, extras: Iterable[str]) -> str:
    """``source`` with ``extras`` added to its minix requirement, keeping its version constraint and layout."""
    wanted = set(extras)
    if not wanted:
        return source

    def requirement(match: re.Match) -> str:
        return f'{match.group("pre")}minix[{",".join(sorted(_split(match.group("extras")) | wanted))}]'

    quote = "[\"']" if pyproject else ""
    pattern = rf"^(?P<pre>[ \t]*{quote})minix(?:\[(?P<extras>[^\]]*)\])?(?=[\s(<>=!~;,\"']|$)"
    result = re.sub(pattern, requirement, source, flags=re.MULTILINE)
    if not pyproject:
        return result

    # Poetry tables: `minix = "^0.3"` or `minix = { version = "^0.3", extras = [...] }`.
    def table(match: re.Match) -> str:
        line = match.group(0)
        listed = re.search(r"\bextras\s*=\s*\[(?P<items>[^\]]*)\]", line)
        current = re.findall(r"[\"']([^\"']+)[\"']", listed.group("items")) if listed else []
        missing = sorted(wanted - {extra.lower() for extra in current})
        if not missing:
            return line
        items = ", ".join(f'"{extra}"' for extra in [*missing, *current])
        if listed:
            return f"{line[:listed.start()]}extras = [{items}]{line[listed.end():]}"
        return re.sub(r"\s*\}$", f", extras = [{items}] }}", line)

    result = re.sub(
        r'^(?P<key>[ \t]*minix[ \t]*=[ \t]*)(?P<spec>"[^"\n]*")[ \t]*$',
        lambda match: f'{match.group("key")}{{ version = {match.group("spec")} }}',
        result,
        flags=re.MULTILINE,
    )
    result = re.sub(r"^[ \t]*minix[ \t]*=[ \t]*\{[^\n]*\}", table, result, flags=re.MULTILINE)
    tomllib.loads(result)
    return result
