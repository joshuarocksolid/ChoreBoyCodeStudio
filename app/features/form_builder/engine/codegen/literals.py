"""Deterministic Python literals for generated modules.

String literals follow CONTRACTS.md section 9.3. The rule does not call ``repr``
and does not depend on a Python version's Unicode tables.
"""

from __future__ import annotations

import math
import re
from typing import Match

_STRING_ESCAPE = re.compile(r'[\x00-\x1f\x7f"\\\ud800-\udfff]')
_SIMPLE_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def _escape_char(match: Match[str]) -> str:
    char = match.group(0)
    simple = _SIMPLE_ESCAPES.get(char)
    if simple is not None:
        return simple
    code = ord(char)
    if code < 0x20 or code == 0x7F:
        return "\\x%02x" % code
    return "\\u%04x" % code


def py_string(text: str) -> str:
    """``u"..."`` with the contract's escape rule."""
    if not text:
        return 'u""'
    if _STRING_ESCAPE.search(text) is None:
        return 'u"' + text + '"'
    return 'u"' + _STRING_ESCAPE.sub(_escape_char, text) + '"'


def py_float(value: float) -> str:
    """A Python float token that parses back to ``value`` on 3.9 and 3.11."""
    if math.isnan(value):
        return "float('nan')"
    if value == float("inf"):
        return "float('inf')"
    if value == float("-inf"):
        return "float('-inf')"
    if value == 0.0:
        return "0.0"
    text = format(value, ".16g")
    if float(text) != value:
        text = format(value, ".17g")
    if "e" not in text and "E" not in text and "." not in text:
        text += ".0"
    return text


def py_bytes(data: bytes) -> str:
    """A ``bytes`` literal. Printable ASCII is raw. Everything else is ``\\xNN``."""
    parts = ['b"']
    for byte in data:
        if byte == ord("\\"):
            parts.append("\\\\")
        elif byte == ord('"'):
            parts.append('\\"')
        elif byte == ord("\n"):
            parts.append("\\n")
        elif byte == ord("\r"):
            parts.append("\\r")
        elif byte == ord("\t"):
            parts.append("\\t")
        elif 32 <= byte < 127:
            parts.append(chr(byte))
        else:
            parts.append("\\x%02x" % byte)
    parts.append('"')
    return "".join(parts)
