# pyright: reportMissingImports=false, reportAttributeAccessIssue=false
"""Program D database connection resilience, password retry, drop recovery, and schema qualification tests."""

from __future__ import annotations

import os
import sqlite3
import sys
import types
import uuid
from pathlib import Path
from typing import List

import pytest

from app.features.form_builder.engine.data.connections import Connection, ConnectionSet
from app.features.form_builder.engine.data.helper import catalog
from app.features.form_builder.engine.data.machine import MachineEntry, machine_path, save_machine
from app.features.form_builder.engine.data.schema import ROW_PROBE_LIMIT
from tests.form_builder.engine.pg93_support import server_auth_rejection


class _FakeAuthError(Exception):
    def __init__(self, message: str = "password authentication failed for user clerk") -> None:
        super().__init__(message)
        self.sqlstate = "28P01"


class _FakeTerminatedError(Exception):
    def __init__(self, message: str = "terminating connection due to administrator command") -> None:
        super().__init__(message)
        self.sqlstate = "57P01"


class _FakeCursor:
    def __init__(self, conn: "_FakeConn") -> None:
        self._conn = conn

    def execute(self, sql: str) -> None:
        if self._conn.fail_on_query and sql != "SET client_encoding TO 'UTF8'":
            self._conn.closed = True
            raise _FakeTerminatedError()

    def close(self) -> None:
        return None


class _FakeConn:
    def __init__(self, *, fail_on_query: bool = False, fail_on_rollback: bool = False) -> None:
        self.fail_on_query = fail_on_query
        self.fail_on_rollback = fail_on_rollback
        self.closed = False
        self.committed = 0
        self.rolled_back = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1
        if self.fail_on_rollback:
            raise RuntimeError("secondary rollback failure on dead socket")

    def close(self) -> None:
        self.closed = True


@pytest.mark.unit
def test_sqlite_sets_busy_timeout_and_foreign_keys(tmp_path: Path, connections_module) -> None:
    root = tmp_path / "app"
    db_path = root / "data" / "shop.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    seed = sqlite3.connect(str(db_path))
    try:
        seed.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        seed.commit()
    finally:
        seed.close()
    conn_spec = Connection("shop", "Shop", "sqlite", file="data/shop.db")
    module, _text = connections_module(root, ConnectionSet((conn_spec,)), "shop")
    try:
        conn = module.open_connection("shop")
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert int(fk) == 1
        assert int(bt) >= 5000
    finally:
        module.close_all()


@pytest.mark.unit
def test_wrong_password_is_not_cached_or_stored_and_retry_succeeds(
    tmp_path: Path, monkeypatch, connections_module
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    office = Connection(
        "office",
        "Office",
        "postgres",
        host="127.0.0.1",
        database="shop",
        user="clerk",
        password="machine",
    )
    module, _text = connections_module(root, ConnectionSet((office,)), "app")
    state = tmp_path / "state"
    module._state_root = lambda: str(state)
    module._CBCS_DRIVERS = ("psycopg",)

    attempts: List[str] = []
    live_conn = _FakeConn()
    fake_psycopg = types.ModuleType("psycopg")

    def _connect(**kwargs):
        pwd = kwargs.get("password", "")
        attempts.append(pwd)
        if pwd != "good-secret":
            raise _FakeAuthError()
        return live_conn

    fake_psycopg.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    answers = iter([("wrong-secret", True), ("good-secret", True)])
    module._ask_password = lambda *_args: next(answers)

    try:
        with pytest.raises(module.CbcsConnectionError):
            module.open_connection("office")
        assert attempts == ["wrong-secret"]
        assert "office" not in module._PASSWORDS
        assert module._machine_entry("office").get("password") is None

        opened = module.open_connection("office")
        assert opened is live_conn
        assert attempts == ["wrong-secret", "good-secret"]
        assert module._PASSWORDS["office"] == "good-secret"
        assert module._machine_entry("office").get("password") == "good-secret"
    finally:
        module.close_all()


@pytest.mark.unit
def test_stale_stored_machine_password_is_evicted_on_auth_failure(
    tmp_path: Path, monkeypatch, connections_module
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    office = Connection(
        "office",
        "Office",
        "postgres",
        host="127.0.0.1",
        database="shop",
        user="clerk",
        password="machine",
    )
    module, _text = connections_module(root, ConnectionSet((office,)), "app")
    state = tmp_path / "state"
    save_machine(
        machine_path(str(state), "app"),
        (("office", MachineEntry(host="127.0.0.1", password="rotated-old-password")),),
        project_root=str(root),
    )
    module._state_root = lambda: str(state)
    module._CBCS_DRIVERS = ("psycopg",)

    live_conn = _FakeConn()
    fake_psycopg = types.ModuleType("psycopg")

    def _connect(**kwargs):
        if kwargs.get("password") != "fresh-password":
            raise _FakeAuthError()
        return live_conn

    fake_psycopg.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    asked: List[tuple] = []

    def _ask(*args):
        asked.append(args)
        return ("fresh-password", True)

    module._ask_password = _ask
    try:
        with pytest.raises(module.CbcsConnectionError):
            module.open_connection("office")
        # Stale password cleared while preserving host override.
        entry_after_fail = module._machine_entry("office")
        assert entry_after_fail.get("host") == "127.0.0.1"
        assert "password" not in entry_after_fail
        assert "office" not in module._PASSWORDS

        opened = module.open_connection("office")
        assert opened is live_conn
        assert len(asked) == 1
        assert module._machine_entry("office").get("password") == "fresh-password"
    finally:
        module.close_all()


@pytest.mark.unit
def test_dropped_connection_in_work_does_not_mask_error_and_reconnects_cleanly(
    tmp_path: Path, monkeypatch, connections_module
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    office = Connection(
        "office",
        "Office",
        "postgres",
        host="127.0.0.1",
        database="shop",
        user="clerk",
        password="none",
    )
    module, _text = connections_module(root, ConnectionSet((office,)), "app")
    module._CBCS_DRIVERS = ("psycopg",)

    first_conn = _FakeConn(fail_on_query=True, fail_on_rollback=True)
    second_conn = _FakeConn(fail_on_query=False, fail_on_rollback=False)
    pool = iter([first_conn, second_conn])
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda **_kwargs: next(pool)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    try:
        # Original 57P01 error surfaces (not masked by rollback failure) and evicts dead conn.
        with pytest.raises(_FakeTerminatedError):
            with module.work("office") as conn:
                conn.cursor().execute("SELECT 1")
        assert "office" not in module._OPEN
        assert first_conn.closed is True

        # Next work() transparently opens a fresh healthy connection.
        with module.work("office") as conn:
            assert conn is second_conn
            conn.cursor().execute("SELECT 1")
        assert second_conn.committed >= 2
    finally:
        module.close_all()


@pytest.mark.unit
def test_closed_pg_connection_is_evicted_on_open_connection(
    tmp_path: Path, monkeypatch, connections_module
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    office = Connection(
        "office",
        "Office",
        "postgres",
        host="127.0.0.1",
        database="shop",
        user="clerk",
        password="none",
    )
    module, _text = connections_module(root, ConnectionSet((office,)), "app")
    module._CBCS_DRIVERS = ("psycopg",)

    first_conn = _FakeConn()
    second_conn = _FakeConn()
    pool = iter([first_conn, second_conn])
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda **_kwargs: next(pool)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    try:
        assert module.open_connection("office") is first_conn
        first_conn.closed = True
        assert module.open_connection("office") is second_conn
    finally:
        module.close_all()


@pytest.mark.unit
def test_catalog_read_postgres_qualifies_non_public_schema_row_probe() -> None:
    executed: List[str] = []

    class _Cur:
        def __init__(self) -> None:
            self._rows: List[tuple] = []

        def execute(self, sql: str, _params=None) -> None:
            executed.append(sql)
            if "LIMIT %d" % ROW_PROBE_LIMIT in sql:
                self._rows = [(7,)]
            elif "reltuples" in sql:
                self._rows = [(10, "work_orders", 0)]
            elif "format_type" in sql:
                self._rows = [("id", "integer", True, None)]
            elif "indisprimary" in sql:
                self._rows = [("id",)]
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

        def close(self) -> None:
            return None

    class _Db:
        def cursor(self) -> _Cur:
            return _Cur()

    schema = catalog.read_postgres(_Db(), "mfg_db", "2026-12-03T00:00:00Z", "PostgreSQL 18.6", "psycopg", "mfg")
    assert schema.tables[0].rows == 7
    probe_queries = [q for q in executed if "LIMIT %d" % ROW_PROBE_LIMIT in q]
    assert len(probe_queries) == 1
    assert '"mfg"."work_orders"' in probe_queries[0]


@pytest.mark.unit
def test_guard_sigpipe_ignores_sig_dfl_but_preserves_custom_handler(
    tmp_path: Path, monkeypatch, connections_module
) -> None:
    import signal

    sigpipe = getattr(signal, "SIGPIPE", None)
    if sigpipe is None:
        pytest.skip("SIGPIPE unavailable on this platform")
    root = tmp_path / "app"
    root.mkdir()
    office = Connection(
        "office",
        "Office",
        "postgres",
        host="127.0.0.1",
        database="shop",
        user="clerk",
        password="none",
    )
    module, _text = connections_module(root, ConnectionSet((office,)), "app")
    state: dict[str, object] = {"handler": signal.SIG_DFL}

    def fake_getsignal(sig):
        assert sig == sigpipe
        return state["handler"]

    def fake_signal(sig, handler):
        assert sig == sigpipe
        state["handler"] = handler
        return signal.SIG_DFL

    monkeypatch.setattr(signal, "getsignal", fake_getsignal)
    monkeypatch.setattr(signal, "signal", fake_signal)

    module._guard_sigpipe()
    assert state["handler"] == signal.SIG_IGN

    custom = lambda _signum, _frame: None
    state["handler"] = custom
    module._guard_sigpipe()
    assert state["handler"] is custom


# ---------------------------------------------------------------------------
# Live PostgreSQL resilience tests (run against PG 9.3.6 and PG 18.6 when DSN set)
# ---------------------------------------------------------------------------

def _pg_dsn() -> str:
    raw = os.environ.get("CBCS_PG93_DSN", "").strip()
    if not raw:
        pytest.skip("set CBCS_PG93_DSN to run live PostgreSQL resilience tests")
    return raw


def _parse_dsn(dsn: str) -> dict:
    found = {}
    for part in dsn.split():
        if "=" in part:
            k, v = part.split("=", 1)
            found[k] = v
    return found


def _import_pg_driver(driver: str) -> None:
    if driver == "psycopg":
        import psycopg  # noqa: F401
        return
    import pg8000.dbapi  # noqa: F401


@pytest.mark.pg93
@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_live_pg_wrong_password_then_retry_succeeds(tmp_path: Path, driver: str, connections_module) -> None:
    dsn = _parse_dsn(_pg_dsn())
    _import_pg_driver(driver)
    port = int(dsn.get("port") or "5432")
    conn = Connection(
        "office",
        "Office",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=dsn["user"],
        password="machine",
    )
    app_dir = tmp_path / driver
    app_dir.mkdir(parents=True, exist_ok=True)
    module, _text = connections_module(app_dir, ConnectionSet((conn,)), "pg_retry")
    state = tmp_path / ("state_" + driver)
    module._state_root = lambda: str(state)
    module._CBCS_DRIVERS = (driver,)

    answers = iter([("definitely-wrong-pw", True), (dsn["password"], True)])
    module._ask_password = lambda *_args: next(answers)

    try:
        with pytest.raises(module.CbcsConnectionError) as exc_info:
            module.open_connection("office")
        # The message carries the driver error; it must be the server's md5 rejection.
        server_auth_rejection(exc_info.value, driver)
        assert "definitely-wrong-pw" not in str(exc_info.value)
        assert "office" not in module._PASSWORDS
        assert module._machine_entry("office").get("password") is None

        with module.work("office") as live:
            cur = live.cursor()
            cur.execute("SELECT 42")
            assert int(cur.fetchone()[0]) == 42
        assert module._machine_entry("office").get("password") == dsn["password"]
    finally:
        module.close_all()


@pytest.mark.pg93
@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_live_pg_dropped_backend_recovers_on_next_work(tmp_path: Path, driver: str, connections_module) -> None:
    dsn = _parse_dsn(_pg_dsn())
    _import_pg_driver(driver)
    port = int(dsn.get("port") or "5432")
    conn_spec = Connection(
        "office",
        "Office",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=dsn["user"],
        password="none",
    )
    app_dir = tmp_path / driver
    app_dir.mkdir(parents=True, exist_ok=True)
    module, _text = connections_module(app_dir, ConnectionSet((conn_spec,)), "pg_drop")
    module._CBCS_DRIVERS = (driver,)
    module.set_password("office", dsn["password"])

    try:
        with module.work("office") as live:
            cur = live.cursor()
            cur.execute("SELECT pg_backend_pid()")
            victim_pid = int(cur.fetchone()[0])

        # Terminate the idle backend from a separate connection.
        if driver == "psycopg":
            import psycopg

            admin = psycopg.connect(
                host=dsn.get("host") or "127.0.0.1",
                port=port,
                dbname=dsn.get("dbname") or dsn.get("database") or "cbcs",
                user=dsn["user"],
                password=dsn["password"],
                autocommit=True,
            )
        else:
            import pg8000.dbapi as pg8000

            admin = pg8000.connect(
                host=dsn.get("host") or "127.0.0.1",
                port=port,
                database=dsn.get("dbname") or dsn.get("database") or "cbcs",
                user=dsn["user"],
                password=dsn["password"],
            )
            admin.autocommit = True
        try:
            acur = admin.cursor()
            acur.execute("SELECT pg_terminate_backend(%s)", (victim_pid,))
        finally:
            admin.close()

        # First call detects broken socket/termination, does NOT mask error, and evicts dead conn.
        with pytest.raises(Exception):
            with module.work("office") as dead:
                dead.cursor().execute("SELECT 1")
        assert "office" not in module._OPEN

        # Second call transparently reconnects to a new backend!
        with module.work("office") as fresh:
            cur = fresh.cursor()
            cur.execute("SELECT pg_backend_pid()")
            new_pid = int(cur.fetchone()[0])
            assert new_pid != victim_pid
    finally:
        module.close_all()


@pytest.mark.pg93
@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_live_pg_non_public_schema_introspection_and_crud(tmp_path: Path, driver: str, connections_module) -> None:
    dsn = _parse_dsn(_pg_dsn())
    _import_pg_driver(driver)
    port = int(dsn.get("port") or "5432")
    schema_name = "cbcs_s_%s" % uuid.uuid4().hex[:10]

    admin_spec = Connection(
        "admin",
        "Admin",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=dsn["user"],
        password="none",
    )
    scoped_spec = Connection(
        "scoped",
        "Scoped",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=dsn["user"],
        password="none",
        schema=schema_name,
    )
    app_dir = tmp_path / driver
    app_dir.mkdir(parents=True, exist_ok=True)
    module, _text = connections_module(app_dir, ConnectionSet((admin_spec, scoped_spec)), "pg_schema")
    module._CBCS_DRIVERS = (driver,)
    module.set_password("admin", dsn["password"])
    module.set_password("scoped", dsn["password"])

    try:
        with module.work("admin") as conn:
            cur = conn.cursor()
            cur.execute('CREATE SCHEMA "%s"' % schema_name)
            cur.execute(
                'CREATE TABLE "%s"."parts" (id SERIAL PRIMARY KEY, sku TEXT NOT NULL UNIQUE, qty INTEGER NOT NULL)'
                % schema_name
            )
            cur.execute('INSERT INTO "%s"."parts" (sku, qty) VALUES (\'P-1\', 10)' % schema_name)

        # Introspect non-public schema directly from default search_path (where reltuples == 0!).
        admin_conn = module.open_connection("admin")
        parsed = catalog.read_postgres(
            admin_conn, "scoped", "2026-12-03T00:00:00Z", catalog.server_version(admin_conn), driver, schema_name
        )
        assert [t.name for t in parsed.tables] == ["parts"]
        assert parsed.tables[0].rows == 1
        assert parsed.tables[0].key == "id"

        # Scoped connection sets search_path and queries unqualified table seamlessly.
        with module.work("scoped") as conn:
            cur = conn.cursor()
            cur.execute('SELECT sku, qty FROM "parts"')
            assert [tuple(row) for row in cur.fetchall()] == [("P-1", 10)]
    finally:
        try:
            with module.work("admin") as conn:
                conn.cursor().execute('DROP SCHEMA IF EXISTS "%s" CASCADE' % schema_name)
        except Exception:
            pass
        module.close_all()


@pytest.mark.pg93
@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_live_pg_restricted_role_permission_denied_recovers_transaction(
    tmp_path: Path, driver: str, connections_module
) -> None:
    dsn = _parse_dsn(_pg_dsn())
    ro_user = os.environ.get("CBCS_PG_RESTRICTED_USER", "").strip()
    ro_pass = os.environ.get("CBCS_PG_RESTRICTED_PASSWORD", "").strip()
    if not ro_user or not ro_pass:
        pytest.skip("set CBCS_PG_RESTRICTED_USER and CBCS_PG_RESTRICTED_PASSWORD for permission-denied test")
    _import_pg_driver(driver)
    port = int(dsn.get("port") or "5432")
    table = "t_perm_%s" % uuid.uuid4().hex[:10]

    admin_spec = Connection(
        "admin",
        "Admin",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=dsn["user"],
        password="none",
    )
    ro_spec = Connection(
        "reader",
        "Reader",
        "postgres",
        host=dsn.get("host") or "127.0.0.1",
        port=None if port == 5432 else port,
        database=dsn.get("dbname") or dsn.get("database") or "cbcs",
        user=ro_user,
        password="none",
    )
    app_dir = tmp_path / driver
    app_dir.mkdir(parents=True, exist_ok=True)
    module, _text = connections_module(app_dir, ConnectionSet((admin_spec, ro_spec)), "pg_perm")
    module._CBCS_DRIVERS = (driver,)
    module.set_password("admin", dsn["password"])
    module.set_password("reader", ro_pass)

    try:
        with module.work("admin") as conn:
            cur = conn.cursor()
            cur.execute('CREATE TABLE "%s" (id SERIAL PRIMARY KEY, label TEXT NOT NULL)' % table)
            cur.execute('INSERT INTO "%s" (label) VALUES (\'seed\')' % table)
            cur.execute('GRANT USAGE ON SCHEMA public TO "%s"' % ro_user)
            cur.execute('GRANT SELECT ON TABLE "%s" TO "%s"' % (table, ro_user))

        # Write attempt fails cleanly with permission denied (SQLSTATE 42501).
        with pytest.raises(Exception) as exc_info:
            with module.work("reader") as conn:
                conn.cursor().execute('INSERT INTO "%s" (label) VALUES (\'blocked\')' % table)
        assert "permission denied" in str(exc_info.value).lower() or "42501" in str(exc_info.value)

        # Because work() rolled back the aborted PG transaction, subsequent SELECT succeeds cleanly!
        with module.work("reader") as conn:
            cur = conn.cursor()
            cur.execute('SELECT label FROM "%s"' % table)
            assert [tuple(row) for row in cur.fetchall()] == [("seed",)]
    finally:
        try:
            with module.work("admin") as conn:
                conn.cursor().execute('DROP TABLE IF EXISTS "%s"' % table)
        except Exception:
            pass
        module.close_all()
