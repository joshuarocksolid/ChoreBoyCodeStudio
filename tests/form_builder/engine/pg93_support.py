# pyright: reportMissingImports=false
"""Shared checks for the opt-in ``pg93`` suite.

``server_auth_rejection`` proves a failed login was the server's md5 rejection,
not a client-side error whose text happens to mention authentication.
``driver_runtime_skip_reason`` names the one known environment constraint:
the vendored psycopg wheel declares a newer ``Requires-Python`` than the
running interpreter (psycopg 3.3 on the Python 3.9 AppRun).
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


def driver_runtime_skip_reason(driver: str) -> Optional[str]:
    """Why ``driver`` cannot load on this interpreter, or None when it should load.

    Only a declared ``Requires-Python`` mismatch counts. A missing or broken
    install is not a reason here; the import fails and the test reports it.
    """

    if driver != "psycopg":
        return None
    try:
        from importlib.metadata import PackageNotFoundError, distribution
    except ImportError:
        return None
    try:
        dist = distribution("psycopg")
    except PackageNotFoundError:
        return None
    requires = (dist.metadata.get("Requires-Python") or "").replace(" ", "")
    found = re.fullmatch(r">=(\d+)\.(\d+)", requires)
    if found is None:
        return None
    needed = (int(found.group(1)), int(found.group(2)))
    if sys.version_info[:2] >= needed:
        return None
    return "psycopg %s requires Python %s; this runtime is Python %d.%d.%d" % (
        dist.version,
        requires,
        sys.version_info[0],
        sys.version_info[1],
        sys.version_info[2],
    )
