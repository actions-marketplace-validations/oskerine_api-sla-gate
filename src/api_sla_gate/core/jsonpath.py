"""Minimal JSON path lookup (pure Python).

Supported syntax, with an optional leading "$":
- dot keys: "data.items", "$.data.items"
- bracket indexes: "items[0]", negative indexes count from the end
- quoted bracket keys: "['content-type']", '["a.b"]'
"""

from __future__ import annotations

import re
from typing import Any

_TOKEN_RE = re.compile(
    r"""
    \.(?P<dot>[^.\[\]]+)
  | \[(?P<index>-?\d+)\]
  | \[(?:'(?P<sq>[^']*)'|"(?P<dq>[^"]*)")\]
  | (?P<bare>[^.\[\]]+)
    """,
    re.VERBOSE,
)


class Missing:
    """Sentinel for a path that does not exist in the document."""

    def __repr__(self) -> str:
        return "<missing>"

    def __bool__(self) -> bool:
        return False


MISSING = Missing()


class JSONPathError(ValueError):
    """The path expression itself is invalid."""


def parse_path(path: str) -> list[str | int]:
    text = path.strip()
    if text.startswith("$"):
        text = text[1:]
    tokens: list[str | int] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if match is None:
            raise JSONPathError(f"Invalid JSON path {path!r} at position {pos}")
        if match.group("index") is not None:
            tokens.append(int(match.group("index")))
        elif match.group("sq") is not None:
            tokens.append(match.group("sq"))
        elif match.group("dq") is not None:
            tokens.append(match.group("dq"))
        else:
            key = match.group("dot") if match.group("dot") is not None else match.group("bare")
            tokens.append(key)
        pos = match.end()
    return tokens


def resolve(document: Any, path: str) -> Any:
    """Return the value at path, or MISSING."""
    current = document
    for token in parse_path(path):
        if isinstance(token, int):
            if isinstance(current, list) and -len(current) <= token < len(current):
                current = current[token]
            else:
                return MISSING
        elif isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.lstrip("-").isdigit():
            index = int(token)
            if -len(current) <= index < len(current):
                current = current[index]
            else:
                return MISSING
        else:
            return MISSING
    return current
