"""PostgreSQL 9.3 schema helper. Opt-in via CBCS_PG93_DSN. The parent never imports a driver."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import textwrap

import pytest

from app.features.form_builder.engine.data.connections import Connection
from app.features.form_builder.engine.data.schema_cache import (
    install_schema_reader,
    postgres_tester,
    probe_select,
    refresh,
    set_schema_runner,
)
from app.features.form_builder.qtside.schema_runner import register_schema_runner, set_helper_command, set_helper_timeouts

pytestmark = pytest.mark.pg93

_SETUP = textwrap.dedent(
    """
    import os
    driver = os.environ["CBCS_FB_SCHEMA_DRIVER"]
    fields = {}
    for part in os.environ["CBCS_PG93_DSN"].split():
        if "=" in part:
            key, value = part.split("=", 1)
            fields[key] = value
    if driver == "psycopg":
        import psycopg
        connection = psycopg.connect(os.environ["CBCS_PG93_DSN"])
    else:
        import pg8000.dbapi
        connection = pg8000.dbapi.connect(
            user=fields["user"],
            password=fields.get("password") or "",
            host=fields.get("host") or "127.0.0.1",
            port=int(fields.get("port") or "5432"),
            database=fields.get("dbname") or fields.get("database") or "cbcs",
        )
    cursor = connection.cursor()
    cursor.execute("DROP TABLE IF EXISTS invoice_lines")
    cursor.execute("DROP TABLE IF EXISTS invoices")
    cursor.execute("DROP TABLE IF EXISTS customers")
    cursor.execute(
        "CREATE TABLE customers (id integer PRIMARY KEY, name text NOT NULL, email text UNIQUE)"
    )
    cursor.execute(
        "CREATE TABLE invoices (id integer PRIMARY KEY, customer_id integer REFERENCES customers (id))"
    )
    cursor.execute("INSERT INTO customers (id, name, email) VALUES (1, 'Acme', 'acme@example.com')")
    cursor.execute("INSERT INTO customers (id, name, email) VALUES (2, 'Northwind', 'north@example.com')")
    cursor.execute("INSERT INTO invoices (id, customer_id) VALUES (1, 1)")
    connection.commit()
    cursor.close()
    connection.close()
    """
)


@pytest.fixture
def pg93_dsn() -> str:
    raw = os.environ.get("CBCS_PG93_DSN", "").strip()
    if not raw:
        pytest.skip("set CBCS_PG93_DSN to run PostgreSQL 9.3 tests")
    return raw


@pytest.fixture
def fields(pg93_dsn: str) -> dict:
    found = {}
    for part in pg93_dsn.split():
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        found[key] = value
    return found


@pytest.fixture
def runner():
    register_schema_runner()
    set_helper_command(None)
    set_helper_timeouts(10, 20)
    try:
        yield
    finally:
        from app.features.form_builder.engine.data.schema_cache import cancel_schema_work

        cancel_schema_work()
        set_schema_runner(None)
        set_helper_timeouts(10, 20)


@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_schema_and_test_leave_the_driver_out_of_the_editor(tmp_path, fields, driver, runner) -> None:
    del runner
    _setup(driver)
    os.environ["CBCS_FB_SCHEMA_DRIVER"] = driver
    install_schema_reader(str(tmp_path))
    connection = _connection(fields)
    try:
        with _drivers_blocked():
            outcome = refresh(str(tmp_path), connection, lambda _item: fields["password"])
            result = postgres_tester(connection, lambda: fields["password"])
            probed = probe_select(
                str(tmp_path),
                connection,
                "SELECT id, name FROM customers",
                lambda _item: fields["password"],
            )
            again = postgres_tester(connection, lambda: fields["password"])
        assert outcome.ok and outcome.schema is not None
        tables = {table.name: table for table in outcome.schema.tables}
        assert tables["customers"].key == "id"
        assert tables["customers"].rows == 2
        link = next(column for column in tables["invoices"].columns if column.name == "customer_id")
        assert link.references is not None
        assert link.references.table == "customers"
        assert result == {
            "ok": True,
            "server": outcome.schema.server,
            "tables": len(outcome.schema.tables),
            "driver": driver,
        }
        assert probed.ok
        assert [column.name for column in probed.columns] == ["id", "name"]
        assert again["ok"] is True
        assert _count(driver) == 2
    finally:
        os.environ.pop("CBCS_FB_SCHEMA_DRIVER", None)


@pytest.mark.parametrize("driver", ["psycopg", "pg8000"])
def test_auth_unreachable_and_missing_database(tmp_path, fields, driver, runner) -> None:
    del runner
    os.environ["CBCS_FB_SCHEMA_DRIVER"] = driver
    install_schema_reader(str(tmp_path))
    try:
        # The helper reply drops the driver error, so prove in a child that the
        # server itself rejects this password before trusting the "auth" kind.
        assert _server_rejection(driver, "not-the-password").startswith(driver)
        auth = postgres_tester(_connection(fields), lambda: "not-the-password")
        assert auth["kind"] == "auth", auth
        missed = postgres_tester(_connection(fields, database="cbcs_missing"), lambda: fields["password"])
        assert missed["kind"] == "no_database"
        down = postgres_tester(_connection(fields, host="127.0.0.1", port=1), lambda: fields["password"])
        assert down["kind"] == "unreachable"
    finally:
        os.environ.pop("CBCS_FB_SCHEMA_DRIVER", None)


class _DriverImportBlocked(ImportError):
    pass


class _BlockDrivers:
    """Fails any editor-process import of a PostgreSQL driver, whatever other tests imported."""

    def find_spec(self, name, path=None, target=None):  # noqa: ANN001
        if name.split(".")[0] in ("psycopg", "pg8000"):
            raise _DriverImportBlocked("the editor process imported %s" % name)
        return None


@contextlib.contextmanager
def _drivers_blocked():
    hidden = {name: module for name, module in sys.modules.items() if name.split(".")[0] in ("psycopg", "pg8000")}
    for name in hidden:
        del sys.modules[name]
    blocker = _BlockDrivers()
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        sys.meta_path.remove(blocker)
        sys.modules.update(hidden)


def _connection(fields: dict, **overrides) -> Connection:
    port = int(fields.get("port") or "5432")
    values = {
        "host": fields.get("host") or "127.0.0.1",
        "port": None if port == 5432 else port,
        "database": fields.get("dbname") or fields.get("database") or "cbcs",
        "user": fields["user"],
    }
    values.update(overrides)
    return Connection("office", "Office", "postgres", password="ask", **values)


def _setup(driver: str) -> None:
    env = dict(os.environ)
    env["CBCS_FB_SCHEMA_DRIVER"] = driver
    env["CBCS_FB_SCHEMA_SCRIPT"] = _SETUP
    subprocess.check_call(
        [sys.executable, "-c", "import os;exec(os.environ['CBCS_FB_SCHEMA_SCRIPT'])"],
        env=env,
    )


_REJECT = textwrap.dedent(
    """
    import os
    from tests.form_builder.engine.pg93_support import server_auth_rejection
    driver = os.environ["CBCS_FB_SCHEMA_DRIVER"]
    fields = {}
    for part in os.environ["CBCS_PG93_DSN"].split():
        if "=" in part:
            key, value = part.split("=", 1)
            fields[key] = value
    wrong = os.environ["CBCS_FB_WRONG_PASSWORD"]
    try:
        if driver == "psycopg":
            import psycopg
            psycopg.connect(
                host=fields.get("host") or "127.0.0.1",
                port=int(fields.get("port") or "5432"),
                dbname=fields.get("dbname") or fields.get("database") or "cbcs",
                user=fields["user"],
                password=wrong,
                connect_timeout=5,
            ).close()
        else:
            import pg8000.dbapi
            pg8000.dbapi.connect(
                user=fields["user"],
                password=wrong,
                host=fields.get("host") or "127.0.0.1",
                port=int(fields.get("port") or "5432"),
                database=fields.get("dbname") or fields.get("database") or "cbcs",
                timeout=5,
            ).close()
    except Exception as exc:
        print(server_auth_rejection(exc, driver))
    else:
        raise SystemExit("the server accepted a wrong password; pg_hba is not password-only")
    """
)


def _server_rejection(driver: str, wrong: str) -> str:
    env = dict(os.environ)
    env["CBCS_FB_SCHEMA_DRIVER"] = driver
    env["CBCS_FB_SCHEMA_SCRIPT"] = _REJECT
    env["CBCS_FB_WRONG_PASSWORD"] = wrong
    return subprocess.check_output(
        [sys.executable, "-c", "import os;exec(os.environ['CBCS_FB_SCHEMA_SCRIPT'])"],
        env=env,
        text=True,
    ).strip()


def _count(driver: str) -> int:
    script = textwrap.dedent(
        """
        import os
        driver = os.environ["CBCS_FB_SCHEMA_DRIVER"]
        fields = {}
        for part in os.environ["CBCS_PG93_DSN"].split():
            if "=" in part:
                key, value = part.split("=", 1)
                fields[key] = value
        if driver == "psycopg":
            import psycopg
            connection = psycopg.connect(os.environ["CBCS_PG93_DSN"])
        else:
            import pg8000.dbapi
            connection = pg8000.dbapi.connect(
                user=fields["user"],
                password=fields.get("password") or "",
                host=fields.get("host") or "127.0.0.1",
                port=int(fields.get("port") or "5432"),
                database=fields.get("dbname") or fields.get("database") or "cbcs",
            )
        cursor = connection.cursor()
        cursor.execute("SELECT count(*) FROM customers")
        row = cursor.fetchone()
        print(row[0])
        cursor.close()
        connection.close()
        """
    )
    env = dict(os.environ)
    env["CBCS_FB_SCHEMA_DRIVER"] = driver
    env["CBCS_FB_SCHEMA_SCRIPT"] = script
    out = subprocess.check_output(
        [sys.executable, "-c", "import os;exec(os.environ['CBCS_FB_SCHEMA_SCRIPT'])"],
        env=env,
        text=True,
    )
    return int(out.strip().splitlines()[-1])
