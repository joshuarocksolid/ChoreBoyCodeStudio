# pyright: reportMissingImports=false
"""Shared checks for the opt-in ``pg93`` suite.

``server_auth_rejection`` proves a failed login was the server's md5 rejection,
not a client-side error whose text happens to mention authentication.
``driver_shadow_failure`` names a psycopg on the path that this interpreter
cannot use (the vendored 3.3 wheel ahead of the 3.9 AppRun's own 3.2).
"""

from __future__ import annotations

import re
import sys
from typing import Optional

AUTH_SQLSTATES = ("28P01", "28000")

# pg8000 keeps the server's ErrorResponse fields. ``str()`` of the error, and
# so the generated module's CbcsConnectionError text, is the dict repr.
_PG8000_STATE = re.compile(r"'C': '(28P01|28000)'")
_PG8000_FATAL = re.compile(r"'S': 'FATAL'")
# libpq 18 drops the SQLSTATE of a 9.3 md5 rejection but keeps the server's
# severity and message. Client-side libpq errors never carry ``FATAL:``.
_LIBPQ_FATAL = re.compile(r"FATAL:\s+password authentication failed for user")


def server_auth_rejection(error: object, driver: str) -> str:
    """Return the server evidence in ``error`` or raise ``AssertionError``.

    ``error`` is the driver exception, or text that embeds ``str()`` of it.
    """

    text = str(error)
    if driver == "pg8000":
        args = getattr(error, "args", ())
        fields = args[0] if args and isinstance(args[0], dict) else None
        if fields is not None:
            state = str(fields.get("C") or "")
            assert fields.get("S") == "FATAL" and state in AUTH_SQLSTATES, (
                "pg8000 error is not a server auth rejection: %r" % fields
            )
            return "pg8000 server ErrorResponse S=FATAL C=%s" % state
        found = _PG8000_STATE.search(text)
        assert found is not None and _PG8000_FATAL.search(text), (
            "no server SQLSTATE 28P01/28000 in pg8000 error text: %s" % text
        )
        return "pg8000 server ErrorResponse S=FATAL C=%s" % found.group(1)
    state = getattr(error, "sqlstate", None)
    if isinstance(state, str) and state:
        assert state.upper() in AUTH_SQLSTATES, "psycopg SQLSTATE %s is not an auth rejection" % state
        return "psycopg SQLSTATE %s" % state.upper()
    assert _LIBPQ_FATAL.search(text), "no server FATAL password rejection in psycopg error text: %s" % text
    pgconn = getattr(error, "pgconn", None)
    if pgconn is not None:
        assert pgconn.used_password, "libpq did not send a password, so the server did not reject one"
    return "psycopg/libpq server FATAL password authentication failed"


def driver_shadow_failure(driver: str) -> Optional[str]:
    """Why ``driver`` cannot load on this interpreter, or None when it should load.

    The psycopg that imports is the first one on ``sys.path``. If its wheel
    declares a ``Requires-Python`` this interpreter does not meet, the run is
    misconfigured: either it shadows a usable copy further down the path
    (``testing/pgtest_vendor.py`` exists to prevent that) or the runtime has
    no usable copy at all. Either way the case fails with this text.
    """

    if driver != "psycopg":
        return None
    try:
        from importlib.metadata import distributions
    except ImportError:
        return None
    found = []
    for dist in distributions():
        if (dist.metadata.get("Name") or "").lower() == "psycopg":
            found.append(dist)
    if not found:
        return None
    first = found[0]
    if _supports(first.metadata.get("Requires-Python") or ""):
        return None
    where = str(getattr(first, "_path", "") or "?")
    usable = [dist for dist in found[1:] if _supports(dist.metadata.get("Requires-Python") or "")]
    running = "%d.%d.%d" % tuple(sys.version_info[:3])
    if usable:
        return "psycopg %s at %s (Requires-Python %s) shadows the runtime's psycopg %s at %s on Python %s" % (
            first.version,
            where,
            first.metadata.get("Requires-Python"),
            usable[0].version,
            str(getattr(usable[0], "_path", "") or "?"),
            running,
        )
    return "psycopg %s at %s requires Python %s and this runtime (Python %s) has no usable psycopg" % (
        first.version,
        where,
        first.metadata.get("Requires-Python"),
        running,
    )


def _supports(requires: str) -> bool:
    found = re.fullmatch(r">=\s*(\d+)\.(\d+)(?:\.\d+)?", requires.replace(" ", ""))
    if found is None:
        return True
    return sys.version_info[:2] >= (int(found.group(1)), int(found.group(2)))
