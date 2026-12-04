#!/usr/bin/env python3
"""Run the test suite through the FreeCAD AppRun runtime.

Usage:
    python3 run_tests.py -v
    python3 run_tests.py -v tests/unit/
    python3 run_tests.py -v -k test_project_service
    CBCS_PYTEST_WORKERS=4 python3 run_tests.py -q tests/unit

To run the demoted performance smokes (excluded from the default invocation):

    python3 run_tests.py -m performance tests/integration/performance/

Pytest args inherit `[tool.pytest.ini_options]` from pyproject.toml. This launcher
also prepends ``--import-mode=importlib`` when the caller did not set
``--import-mode``, so duplicate test module basenames under tests/ collect
correctly even if config discovery differs. When ``CBCS_PYTEST_WORKERS`` is set
to a non-zero value and the caller did not provide explicit xdist worker flags,
the launcher also prepends ``-n <value>``. The launcher also injects
``-m "not performance"`` unless the caller already passed ``-m`` or selected a
path under ``tests/integration/performance/``. ``vendor_pgtest`` is added to
``sys.path`` only when the pytest arguments select the ``pg93`` marker, and
after site-packages when it would shadow a driver the runtime ships
(``testing/pgtest_vendor.py``).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import dev_launch_editor
from app.run.runtime_launch import sanitize_apprun_child_env
from testing.legacy_finder_shim import SHIM_SOURCE

APPRUN = (
    os.environ.get("CBCS_APPRUN", "").strip()
    or os.environ.get("FREECAD_APPRUN", "").strip()
    or "/opt/freecad/AppRun"
)
PYTEST_WORKERS_ENV_VAR = "CBCS_PYTEST_WORKERS"


def _pytest_argv() -> list[str]:
    """Return pytest CLI args, defaulting to importlib mode unless already set."""
    args = list(sys.argv[1:])
    worker_count = _configured_pytest_workers()
    if worker_count is not None and not _has_parallelism_arg(args):
        args = ["-n", worker_count, *args]
    if not _has_import_mode_arg(args):
        args = ["--import-mode=importlib", *args]
    if not _has_marker_arg(args) and not _selects_performance_path(args):
        args = ["-m", "not performance", *args]
    return args


def _configured_pytest_workers() -> str | None:
    raw_value = os.environ.get(PYTEST_WORKERS_ENV_VAR)
    if raw_value is None:
        return None
    value = raw_value.strip()
    if not value or value == "0":
        return None
    return value


def _has_import_mode_arg(args: list[str]) -> bool:
    return any(arg == "--import-mode" or arg.startswith("--import-mode=") for arg in args)


def _has_parallelism_arg(args: list[str]) -> bool:
    for arg in args:
        if arg == "-n" or arg == "--numprocesses":
            return True
        if arg.startswith("--numprocesses="):
            return True
        if arg.startswith("-n") and len(arg) > 2:
            return True
    return False


def _has_marker_arg(args: list[str]) -> bool:
    for arg in args:
        if arg == "-m":
            return True
        if arg.startswith("-m") and len(arg) > 2:
            return True
    return False


def _selects_performance_path(args: list[str]) -> bool:
    return any("tests/integration/performance" in arg for arg in args)


def _marker_expressions(args: list[str]) -> list[str]:
    found: list[str] = []
    pending = False
    for arg in args:
        if pending:
            found.append(arg)
            pending = False
            continue
        if arg == "-m":
            pending = True
            continue
        if arg.startswith("-m") and len(arg) > 2:
            found.append(arg[2:])
    return found


def _selects_pg93_marker(args: list[str]) -> bool:
    """True when a ``-m`` expression names pg93 and does not only exclude it."""

    for expression in _marker_expressions(args):
        stripped = re.sub(r"\bnot\s+pg93\b", " ", expression)
        if re.search(r"\bpg93\b", stripped):
            return True
    return False


def _pg93_path_insert(repo_root: Path, args: list[str]) -> str:
    if not _selects_pg93_marker(args):
        return ""
    root = dev_launch_editor.resolve_artifacts_dir(repo_root) / "vendor_pgtest"
    # Decided inside AppRun: a vendored wheel this Python cannot use must not
    # shadow the runtime's own driver (psycopg 3.3 over the 3.9 AppRun's 3.2).
    return "__import__('testing.pgtest_vendor').pgtest_vendor.place_vendor(%r);" % str(root)


def _pythonpath_entries() -> list[str]:
    raw = os.environ.get("PYTHONPATH", "")
    entries: list[str] = []
    for part in raw.split(os.pathsep):
        text = part.strip()
        if text:
            entries.append(str(Path(text).expanduser()))
    return entries


def main() -> int:
    app_run_path = Path(APPRUN)
    if not app_run_path.is_file():
        print(
            f"ERROR: FreeCAD AppRun not found at {APPRUN}\n"
            "Set CBCS_APPRUN to override the path.",
            file=sys.stderr,
        )
        return 1

    repo_root = Path(__file__).resolve().parent
    dev_launch_editor.ensure_vendor_symlink(
        repo_root,
        dev_launch_editor.resolve_artifacts_dir(repo_root),
        app_run_path=app_run_path,
    )
    repo_root_str = str(repo_root)
    vendor_root = str((repo_root / "vendor").resolve())
    pytest_argv = _pytest_argv()
    pytest_args = repr(pytest_argv)
    pg93_insert = _pg93_path_insert(repo_root, pytest_argv)
    # FreeCAD clears PYTHONPATH before the -c payload runs. Reapply the
    # parent's entries ahead of vendor so a runtime tree-sitter site wins.
    runtime_site_inserts = "".join(
        f"sys.path.insert(0, {entry!r});" for entry in reversed(_pythonpath_entries())
    )

    # The shim lets pytest's importlib mode import conftest files under
    # FreeCAD's meta-path finders that lack ``find_spec``.
    payload = (
        SHIM_SOURCE
        + "import sys, os;"
        f"sys.path.insert(0, {repo_root_str!r});"
        f"sys.path.insert(0, {vendor_root!r});"
        f"{pg93_insert}"
        f"{runtime_site_inserts}"
        f"rc = int(__import__('pytest').main({pytest_args}));"
        "sys.stdout.flush(); sys.stderr.flush();"
        "os._exit(rc)"
    )

    env = sanitize_apprun_child_env()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.setdefault("CBCS_SYNC_PROJECT_OPEN", "1")
    env.setdefault("CBCS_DISABLE_BACKGROUND_RUNTIME", "1")

    result = subprocess.run([str(app_run_path), "-c", payload], cwd=str(repo_root), env=env)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
