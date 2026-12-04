#!/usr/bin/env python3
"""Run the form-builder quality gates and print a status table.

Each gate ends in one status (see testing/validation_outcomes.py): pass, fail,
timeout, crash, missing, budget, warnings, unverified or skip. Only pass and a
deliberate skip (--quick, opt-in gates) leave the summary at PASS. A gate that
cannot run on this machine is unverified, never pass.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from testing import validation_outcomes as vo  # noqa: E402
from testing.legacy_finder_shim import SHIM_SOURCE  # noqa: E402
FEATURE_DIR = REPO_ROOT / "app" / "features" / "form_builder"
TESTS_DIR = REPO_ROOT / "tests" / "form_builder"
PY311_DEFAULT = "/Applications/FreeCAD.app/Contents/Resources/bin/python"
PY39_DEFAULT = "~/opt/freecad/AppRun"

# ``--quick`` drops the two gates whose startup dominates a local edit loop.
QUICK_SKIP = frozenset({"unit-py39-pyside6", "pyright"})
# The repo fast shard is minutes, so the default table lists it and does not run it.
FULL_ONLY = frozenset({"fast-shard-regression"})
# n=15 across 300, 600 and 1000 widgets. The default table lists it and does not run it.
OPT_IN = frozenset({"speed", "pg93"})
PERF_GATE_TIMEOUT_SECONDS = 30

UNIT_MARKER = "not oracle and not perf and not performance and not soak and not pg93"
# Form-builder tests that live with the shell and feature unit suites. The
# fast shard needs /opt/freecad/AppRun, so these would otherwise never run here.
TEST_PATHS = (
    "tests/form_builder",
    "tests/unit/features/form_builder",
    "tests/unit/shell/test_form_package_dialog.py",
    "tests/unit/shell/test_form_run_routing.py",
    "tests/unit/shell/test_form_status_sentence.py",
    "tests/unit/shell/test_form_tab_shell_keys.py",
    "tests/unit/tools/test_form_builder_parity.py",
)
# The unit lane takes about 940 s when the machine load is near 40.
PYTEST_TIMEOUT_SECONDS = 1500
FAST_SHARD_TIMEOUT_SECONDS = 400
COMMAND_TIMEOUT_SECONDS = 180

_COUNT_RE = re.compile(
    r"(\d+)\s+(passed|failed|skipped|errors|error|deselected|xfailed|xpassed)"
)


@dataclass(frozen=True)
class GateResult:
    name: str
    status: str
    seconds: float
    detail: str
    log: str = ""


@dataclass(frozen=True)
class CommandResult:
    code: int
    seconds: float
    stdout: str
    stderr: str
    timed_out: bool = False
    # A pytest shard that exited without a summary line. Set by the sharded runner.
    crashed: bool = False


def main(argv: Sequence[str] | None = None) -> int:
    global _EXPLICIT_ONLY, _UNIT_WORKERS
    parser = _parser()
    args = parser.parse_args(argv)
    _EXPLICIT_ONLY = frozenset(args.only or ())
    _UNIT_WORKERS = _resolve_workers(args.workers)
    _apply_cloud_env()
    unknown = [name for name in (args.only or []) if name not in _GATE_RUNNERS]
    if unknown:
        known = ", ".join(_GATE_RUNNERS)
        print(
            "unknown gate %s; known gates: %s" % (", ".join(unknown), known),
            file=sys.stderr,
        )
        return 2

    plan = _plan(run_quick=args.quick, run_full=args.full, only=args.only)
    results: list[GateResult] = []
    for name, skip_reason in plan:
        if skip_reason is not None:
            results.append(GateResult(name, "skip", 0.0, skip_reason))
            continue
        print("running %s" % name, file=sys.stderr, flush=True)
        started = time.monotonic()
        try:
            result = _GATE_RUNNERS[name]()
        except Exception as exc:  # noqa: BLE001 — one gate must not hide the rest of the table
            result = GateResult(name, vo.CRASH, time.monotonic() - started, "runner error: %s" % exc)
        results.append(result)

    print(_format_table(results))
    _print_failure_logs(results)
    if args.json:
        _write_json(Path(args.json), results)
    return _summarize(results)


def _summarize(results: Sequence[GateResult]) -> int:
    """Print the one-line verdict and return the exit code.

    1 for fail, timeout, crash, missing and budget. 3 when nothing failed but a
    gate was unverified or raised warning signals. PASS needs every gate that
    ran to pass.
    """
    hard = (vo.FAIL, vo.TIMEOUT, vo.CRASH, vo.MISSING, vo.BUDGET)
    soft = (vo.UNVERIFIED, vo.WARNINGS)
    skipped = [item.name for item in results if item.status == vo.SKIP]
    for group, label, code in ((hard, "FAIL", 1), (soft, "NOT VERIFIED", 3)):
        hits = [item for item in results if item.status in group]
        if hits:
            print("form-builder checks: %s (%s)" % (label, ", ".join("%s=%s" % (i.name, i.status) for i in hits)))
            return code
    if not any(item.status == vo.PASS for item in results):
        print("form-builder checks: NOT VERIFIED (no gate passed)")
        return 3
    note = " (not run: %s)" % ", ".join(skipped) if skipped else ""
    print("form-builder checks: PASS%s" % note)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Skip unit-py39-pyside6 and pyright. Does nothing when --only is set.",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Also run fast-shard-regression. Does nothing when --only is set.",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        metavar="GATE",
        help="Run these gates only. Names: %s." % ", ".join(_gate_names()),
    )
    parser.add_argument(
        "--json",
        metavar="PATH",
        help="Write the same rows as JSON for another program.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Parallel pytest shards for unit gates (default: CBCS_FB_WORKERS or min(4, cpu_count)). Pass 1 for sequential.",
    )
    return parser


def _gate_names() -> tuple[str, ...]:
    return tuple(_GATE_RUNNERS)


def _plan(
    *,
    run_quick: bool,
    run_full: bool,
    only: list[str] | None,
) -> list[tuple[str, str | None]]:
    if only:
        return [(name, None) for name in only]
    rows: list[tuple[str, str | None]] = []
    for name in _GATE_RUNNERS:
        if name in OPT_IN:
            rows.append((name, "skipped: opt-in --only %s" % name))
            continue
        if name in FULL_ONLY and not run_full:
            rows.append((name, "skipped: opt-in --full"))
            continue
        if run_quick and name in QUICK_SKIP:
            rows.append((name, "skipped: --quick"))
            continue
        rows.append((name, None))
    return rows


def _format_table(results: Sequence[GateResult]) -> str:
    rows = [
        (item.name, item.status, "%.2f" % item.seconds, " ".join(item.detail.split()))
        for item in results
    ]
    header = ("gate", "status", "seconds", "detail")
    widths = [
        max([len(header[index])] + [len(row[index]) for row in rows])
        for index in range(3)
    ]

    def line(cols: tuple[str, str, str, str]) -> str:
        padded = [cols[index].ljust(widths[index]) for index in range(3)]
        return "  ".join(padded + [cols[3]])

    rule = "  ".join("-" * width for width in widths)
    body = [line(header), rule, *(line(row) for row in rows)]
    return "\n".join(body)


def _print_failure_logs(results: Sequence[GateResult]) -> None:
    for item in results:
        if item.status in vo.GREEN or not item.log.strip():
            continue
        print()
        print("--- %s ---" % item.name)
        print(item.log.rstrip())


def _write_json(path: Path, results: Sequence[GateResult]) -> None:
    payload = {
        "ok": all(item.status in vo.GREEN for item in results)
        and any(item.status == vo.PASS for item in results),
        "overall": vo.overall(item.status for item in results),
        "gates": [
            {
                "gate": item.name,
                "status": item.status,
                "seconds": round(item.seconds, 2),
                "detail": " ".join(item.detail.split()),
                **(
                    {"log_tail": _tail(item.log, limit=80)}
                    if item.status not in vo.GREEN and item.log.strip()
                    else {}
                ),
            }
            for item in results
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


# Cloud images export the short names. Local runs use the longer ones.
_RUNTIME_ALIASES = {
    "CBCS_FORM_BUILDER_PY311": ("CBCS_FB_PY311",),
    "CBCS_FORM_BUILDER_PY39": ("CBCS_FB_PY39",),
}
_CLOUD_ENV_PATH = Path("/etc/cbcs-cloud.env")
# Gates named with --only. A missing interpreter fails these instead of skipping.
_EXPLICIT_ONLY: frozenset[str] = frozenset()
_UNIT_WORKERS: int = 1
_CLOUD_PY311 = Path("/usr/local/bin/cbcs-fb-python")


def _resolve_workers(cli_value: int | None) -> int:
    if cli_value is not None:
        return max(1, int(cli_value))
    env_raw = os.environ.get("CBCS_FB_WORKERS", "").strip()
    if env_raw:
        try:
            return max(1, int(env_raw))
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 1))


def _discover_unit_shards(workers: int) -> list[tuple[str, ...]]:
    """Partition TEST_PATHS test files into *workers* size-balanced shards."""
    files: list[tuple[int, str]] = []
    for raw in TEST_PATHS:
        target = REPO_ROOT / raw
        if target.is_file():
            files.append((target.stat().st_size, raw))
        elif target.is_dir():
            for path in sorted(target.rglob("test_*.py")):
                rel = path.relative_to(REPO_ROOT).as_posix()
                files.append((path.stat().st_size, rel))
    if workers <= 1 or len(files) <= 1:
        return [tuple(TEST_PATHS)]
    # Greedy longest-processing-time-first packing by file size.
    files.sort(key=lambda item: (-item[0], item[1]))
    shard_count = min(workers, len(files))
    loads = [0] * shard_count
    buckets: list[list[str]] = [[] for _ in range(shard_count)]
    for size, rel in files:
        lightest = min(range(shard_count), key=loads.__getitem__)
        buckets[lightest].append(rel)
        loads[lightest] += size
    return [tuple(sorted(bucket)) for bucket in buckets if bucket]


def _read_cloud_env(path: Path = _CLOUD_ENV_PATH) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _apply_cloud_env() -> None:
    for key, value in _read_cloud_env().items():
        if value:
            os.environ.setdefault(key, value)


def _runtime(env_name: str, default: str) -> Path:
    names = (env_name,) + _RUNTIME_ALIASES.get(env_name, ())
    for name in names:
        raw = os.environ.get(name, "").strip()
        if raw:
            return Path(raw).expanduser()
    if env_name == "CBCS_FORM_BUILDER_PY311" and _is_runtime(_CLOUD_PY311):
        return _CLOUD_PY311
    return Path(default).expanduser()


def _missing_runtime(name: str, seconds: float, path: object) -> GateResult:
    # A gate nobody could run verifies nothing, so it is never a pass or a quiet skip.
    return _unverified(name, "runtime not found at %s" % path, seconds)


def _is_runtime(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _package_ready() -> bool:
    return FEATURE_DIR.is_dir() and any(FEATURE_DIR.rglob("*.py"))


def _skip(name: str, detail: str, seconds: float = 0.0) -> GateResult:
    return GateResult(name, "skip", seconds, detail)


def _fail(name: str, seconds: float, detail: str, log: str = "") -> GateResult:
    return GateResult(name, "fail", seconds, detail, log)


def _pass(name: str, seconds: float, detail: str) -> GateResult:
    return GateResult(name, "pass", seconds, detail)


def _unverified(name: str, detail: str, seconds: float = 0.0, log: str = "") -> GateResult:
    return GateResult(name, vo.UNVERIFIED, seconds, "unverified: %s" % detail, log)


def _gate_floor(name: str) -> dict[str, int] | None:
    return vo.load_floors().get(name)


def _missing_test_paths(paths: Sequence[str] = ()) -> list[str]:
    return [raw for raw in (paths or TEST_PATHS) if not (REPO_ROOT / raw).exists()]


def _judge_command(name: str, result: CommandResult, ok_detail: str, fail_detail: str) -> GateResult:
    """Status for a non-pytest command: exit 0 passes, anything else is classified."""
    if result.timed_out:
        return GateResult(name, vo.TIMEOUT, result.seconds, "timed out after %.0fs" % result.seconds, _command_log(result))
    if result.code == 127:
        return _unverified(name, (result.stderr.strip().splitlines() or ["command not found"])[-1], result.seconds)
    if result.code < 0 or result.code >= 128:
        return GateResult(name, vo.CRASH, result.seconds, "%s: killed by signal (exit %d)" % (fail_detail, result.code), _command_log(result))
    if result.code == 0:
        return _pass(name, result.seconds, ok_detail)
    return _fail(name, result.seconds, fail_detail, _command_log(result))


def _vendor_candidates(dirname: str) -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get("CBCS_ARTIFACTS_DIR", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser() / dirname)
    link = REPO_ROOT / "vendor"
    if link.is_symlink():
        target = Path(os.readlink(link))
        if not target.is_absolute():
            target = link.parent / target
        candidates.append(target.parent / dirname)
    elif link.is_dir() and dirname == "vendor":
        candidates.append(link)
    artifacts_name = "ChoreBoyCodeStudio_artifacts"
    candidates.append(REPO_ROOT.parent / artifacts_name / dirname)
    candidates.append(REPO_ROOT.parent.parent / artifacts_name / dirname)
    candidates.append(Path.home() / "cbcs_artifacts" / dirname)
    return candidates


def _has_pytest(path: Path) -> bool:
    return (path / "pytest" / "__init__.py").is_file()


def _pytest_vendor(profile: str) -> Path | None:
    # pytest is pure Python, so a py39 tree can serve the py311 interpreter
    # when the matching native tree is not on this machine.
    order = ["vendor_" + profile]
    for fallback in ("vendor_py311", "vendor_py39", "vendor"):
        if fallback not in order:
            order.append(fallback)
    seen: set[Path] = set()
    for dirname in order:
        for candidate in _vendor_candidates(dirname):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if _has_pytest(candidate):
                return candidate
    return None


def _qt_tool(name: str) -> Path | None:
    """uic or rcc next to the FreeCAD Qt install.

    Darwin keeps the tools under the app bundle. Linux FreeCAD 1.1 keeps them
    under qt6, sometimes in bin or libexec.
    """
    candidates = [
        Path("/Applications/FreeCAD.app/Contents/Resources/lib/qt6") / name,
    ]
    root = Path("/opt/freecad-1.1/usr/lib/qt6")
    for relative in (name, os.path.join("bin", name), os.path.join("libexec", name)):
        candidates.append(root / relative)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _resolved_qt_tool(name: str) -> Path | None:
    raw = os.environ.get("CBCS_FB_" + name.upper(), "").strip()
    if raw:
        path = Path(raw).expanduser()
        return path if path.is_file() else None
    published = Path("/usr/local/bin") / ("cbcs-fb-" + name)
    if published.is_file():
        return published
    return _qt_tool(name)


def _child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("VIRTUAL_ENV_PROMPT", None)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["CBCS_DISABLE_BACKGROUND_RUNTIME"] = "1"
    env["CBCS_SYNC_PROJECT_OPEN"] = "1"
    env["CBCS_QT_API"] = "pyside6"
    for tool in ("uic", "rcc"):
        found = _resolved_qt_tool(tool)
        if found is not None:
            env.setdefault("CBCS_FB_" + tool.upper(), str(found))
    env["CBCS_FB_REQUIRE_ORACLE"] = "1"
    if not env.get("CBCS_UIC") and env.get("CBCS_FB_UIC"):
        env["CBCS_UIC"] = env["CBCS_FB_UIC"]
    # Captured children block-buffer stdout. os._exit would drop pytest's summary.
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def _run_command(
    command: Sequence[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    input_text: str | None = None,
) -> CommandResult:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            list(command),
            cwd=str(REPO_ROOT),
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return CommandResult(
            code=124,
            seconds=time.monotonic() - started,
            stdout=stdout,
            stderr=stderr,
            timed_out=True,
        )
    except FileNotFoundError as exc:
        return CommandResult(
            code=127,
            seconds=time.monotonic() - started,
            stdout="",
            stderr="command not found: %s" % (exc.filename or command[0]),
        )
    return CommandResult(
        code=completed.returncode,
        seconds=time.monotonic() - started,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _tail(text: str, limit: int = 40) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join(lines[-limit:])


def _pytest_failure_excerpt(text: str, limit: int = 160) -> str:
    """Keep FAILURES and short-summary lines without letting deprecation warnings push them out."""
    lines = [line for line in text.splitlines() if line.strip()]
    keep: list[str] = []
    in_warnings = False
    for line in lines:
        if "warnings summary" in line and line.startswith("="):
            in_warnings = True
            continue
        if in_warnings and (line.startswith("=") or line.startswith("-- Docs:")):
            if line.startswith("="):
                in_warnings = False
                keep.append(line)
            continue
        if not in_warnings:
            keep.append(line)
    if not keep:
        keep = lines
    if len(keep) <= limit:
        return "\n".join(keep)
    return "\n".join(keep[-limit:])


def _command_log(result: CommandResult) -> str:
    parts: list[str] = []
    if result.stdout.strip():
        parts.append(_pytest_failure_excerpt(result.stdout))
    if result.stderr.strip():
        parts.append(_tail(result.stderr))
    return "\n".join(parts)


def _pytest_counts(text: str) -> tuple[str, dict[str, int]]:
    last = ""
    counts: dict[str, int] = {}
    for line in text.splitlines():
        found = _COUNT_RE.findall(line)
        if not found:
            continue
        if " in " not in line and "no tests ran" not in line:
            continue
        last = " ".join(line.split())
        counts = {}
        for raw_count, raw_name in found:
            name = "error" if raw_name in {"error", "errors"} else raw_name
            counts[name] = counts.get(name, 0) + int(raw_count)
    return last, counts


def _pytest_payload(
    vendor: Path,
    marker: str,
    *,
    vendor_first: bool,
    pin_vendor: bool = False,
    extra_paths: Sequence[Path] = (),
    test_paths: Sequence[str] = TEST_PATHS,
) -> str:
    # os._exit skips the Shiboken destructor, which segfaults if Python
    # wrappers outlive Qt. Flush first so a captured pipe keeps the summary.
    args = ["-q", "--tb=line", *test_paths, "-m", marker]
    if vendor_first:
        path_setup = "sys.path.insert(0, {repo!r});sys.path.insert(0, {vendor!r});"
    else:
        # A mismatched vendor tree stays behind the interpreter's site-packages
        # so a py39 extension does not shadow PySide6.
        path_setup = "sys.path.insert(0, {repo!r});sys.path.append({vendor!r});"
    # The repo vendor symlink follows the last AppRun. A PySide6 run points it
    # at vendor_py311, whose jedi uses ``str | None`` and cannot import on 3.9.
    # Pin the selected tree before pytest imports the intelligence stack.
    pin = ""
    if pin_vendor:
        pin = (
            "from pathlib import Path as _PinPath\n"
            "import app.bootstrap.vendor_paths as _vp\n"
            "def _pin_vendor(app_root=None):\n"
            " t={vendor!r}\n"
            " if t not in sys.path:\n"
            "  sys.path.insert(0, t)\n"
            " return _PinPath(t)\n"
            "_vp.ensure_vendor_path_on_sys_path=_pin_vendor\n"
        )
    # Paths are rendered before ``str.format`` so a brace in a path cannot rewrite the payload.
    # testing/pgtest_vendor.py decides inside the runtime whether a tree may go
    # first or must stay behind site-packages so it cannot shadow the runtime's
    # own driver. It also fixes PYTHONPATH for child interpreters.
    extra = "".join(
        "__import__('testing.pgtest_vendor').pgtest_vendor.place_vendor(%r);" % str(path) for path in extra_paths
    )
    # FreeCAD 1.0 installs a meta-path finder without find_spec. Pytest's
    # importlib mode calls find_spec directly, so give those finders the
    # legacy find_module wrapper before collection starts.
    payload = (
        SHIM_SOURCE
        + path_setup
        + extra
        + pin
        + "os.chdir({repo!r})\n"
        "code=int(__import__('pytest').main({args!r}))\n"
        "sys.stdout.flush();sys.stderr.flush()\n"
        "os._exit(code)\n"
    ).format(repo=str(REPO_ROOT), vendor=str(vendor), args=args)
    return _apprun_safe(payload)


def _longest_slash_free(code: str) -> int:
    return max(len(part.encode("utf-8")) for part in code.split("/"))


def _apprun_safe(code: str) -> str:
    """Keep each slash-free run in an AppRun ``-c`` payload under 200 bytes.

    FreeCAD 1.1 calls ``filesystem::status`` on the argument. A run longer
    than NAME_MAX aborts with "File name too long". A quoted slash is a
    no-op statement, inserted at the indent of the next line.
    """
    if _longest_slash_free(code) <= 200:
        return code
    output: list[str] = []
    pending = 0
    for line in code.splitlines(keepends=True):
        leading = len(line.split("/", 1)[0].encode("utf-8"))
        if output and line.strip() and pending + leading > 180:
            indent = line[: len(line) - len(line.lstrip(" "))]
            output.append(indent + "'/'\n")
            pending = len("'\n".encode("utf-8"))
        output.append(line)
        if "/" in line:
            pending = len(line.rsplit("/", 1)[1].encode("utf-8"))
        else:
            pending += len(line.encode("utf-8"))
    text = "".join(output)
    longest = _longest_slash_free(text)
    if longest > 200:
        raise ValueError("AppRun -c payload has a slash-free run of %s bytes" % longest)
    return text


def _pytest_in_runtime(
    runtime: Path,
    profile: str,
    marker: str,
    timeout: float = PYTEST_TIMEOUT_SECONDS,
    pin_vendor: bool = False,
    extra_paths: Sequence[Path] = (),
    extra_env: dict[str, str] | None = None,
    test_paths: Sequence[str] = TEST_PATHS,
) -> CommandResult:
    if not _is_runtime(runtime):
        return CommandResult(code=127, seconds=0.0, stdout="", stderr="runtime missing: %s" % runtime)
    vendor = _pytest_vendor(profile)
    if vendor is None:
        return CommandResult(
            code=127,
            seconds=0.0,
            stdout="",
            stderr="pytest not found for vendor_%s or vendor/" % profile,
        )
    vendor_first = vendor.name == "vendor_" + profile
    pythonpath = (
        os.pathsep.join([str(vendor), str(REPO_ROOT)])
        if vendor_first
        else str(REPO_ROOT)
    )
    if extra_paths:
        # Child processes the tests start (the schema helper) need these too.
        pythonpath = os.pathsep.join([pythonpath] + [str(path) for path in extra_paths])
    env = _child_env({"PYTHONPATH": pythonpath})
    if extra_env:
        env.update(extra_env)
    return _run_command(
        [
            str(runtime),
            "-c",
            _pytest_payload(
                vendor,
                marker,
                vendor_first=vendor_first,
                pin_vendor=pin_vendor and vendor_first,
                extra_paths=extra_paths,
                test_paths=test_paths,
            ),
        ],
        env=env,
        timeout=timeout,
    )


def _sharded_pytest_in_runtime(
    runtime: Path,
    profile: str,
    marker: str,
    *,
    workers: int,
    timeout: float = PYTEST_TIMEOUT_SECONDS,
    pin_vendor: bool = False,
) -> CommandResult:
    if workers <= 1 or not _is_runtime(runtime):
        return _pytest_in_runtime(runtime, profile, marker, timeout=timeout, pin_vendor=pin_vendor)
    shards = _discover_unit_shards(workers)
    if len(shards) <= 1:
        return _pytest_in_runtime(runtime, profile, marker, timeout=timeout, pin_vendor=pin_vendor)

    started = time.monotonic()

    def _run_shard(index: int, paths: tuple[str, ...]) -> tuple[int, CommandResult]:
        shard_tmp = tempfile.mkdtemp(prefix="cbcs_fb_shard_%d_" % index)
        try:
            res = _pytest_in_runtime(
                runtime,
                profile,
                marker,
                timeout=timeout,
                pin_vendor=pin_vendor,
                extra_env={"TMPDIR": shard_tmp},
                test_paths=paths,
            )
            return index, res
        finally:
            shutil.rmtree(shard_tmp, ignore_errors=True)

    with ThreadPoolExecutor(max_workers=len(shards)) as pool:
        futures = [pool.submit(_run_shard, idx, shard) for idx, shard in enumerate(shards)]
        results = [fut.result() for fut in futures]

    elapsed = time.monotonic() - started
    totals: dict[str, int] = {}
    failing_logs: list[str] = []
    any_timeout = False
    any_crash = False
    warned: list[str] = []
    exit_code = 0
    for idx, res in results:
        if res.timed_out:
            any_timeout = True
        if res.code not in (0, 5):
            shard_text = res.stdout + "\n" + res.stderr
            if vo.killed_by_test_timeout(shard_text):
                any_timeout = True
            elif not res.timed_out and not _pytest_counts(shard_text)[0]:
                any_crash = True
            if exit_code == 0:
                exit_code = res.code
            failing_logs.append("=== shard %d (exit %d, %.1fs) ===\n%s" % (idx + 1, res.code, res.seconds, _command_log(res)))
        _line, counts = _pytest_counts(res.stdout + "\n" + res.stderr)
        warned.extend(vo.product_warnings(res.stdout + "\n" + res.stderr))
        for key, value in counts.items():
            totals[key] = totals.get(key, 0) + value

    order = ("failed", "error", "passed", "skipped", "deselected", "xfailed", "xpassed")
    summary_parts = ["%d %s" % (totals[k], k) for k in order if totals.get(k, 0) > 0]
    summary_line = (
        "%s in %.2fs (%d shards)" % (", ".join(summary_parts), elapsed, len(shards))
        if summary_parts
        else "no tests ran in %.2fs" % elapsed
    )
    if exit_code == 0 and totals.get("passed", 0) == 0 and totals.get("failed", 0) == 0:
        exit_code = 5
    stdout = "\n".join(failing_logs + sorted(set(warned)) + [summary_line])
    return CommandResult(
        code=exit_code,
        seconds=elapsed,
        stdout=stdout,
        stderr="",
        timed_out=any_timeout,
        crashed=any_crash,
    )


def _py311_pytest(marker: str, timeout: float | None = None, *, shard: bool = False) -> CommandResult:
    runtime = _runtime("CBCS_FORM_BUILDER_PY311", PY311_DEFAULT)
    limit = PYTEST_TIMEOUT_SECONDS if timeout is None else timeout
    if shard:
        return _sharded_pytest_in_runtime(runtime, "py311", marker, workers=_UNIT_WORKERS, timeout=limit)
    return _pytest_in_runtime(runtime, "py311", marker, timeout=limit)


def _py39_pytest(marker: str, *, shard: bool = False) -> CommandResult:
    runtime = _runtime("CBCS_FORM_BUILDER_PY39", PY39_DEFAULT)
    if shard:
        return _sharded_pytest_in_runtime(runtime, "py39", marker, workers=_UNIT_WORKERS, pin_vendor=True)
    return _pytest_in_runtime(runtime, "py39", marker, pin_vendor=True)


def _judge_pytest(name: str, result: CommandResult, *, require_pass: bool) -> GateResult:
    """Classify one pytest run. ``require_pass`` False lets "no tests" be a deliberate skip."""
    if result.code == 127 and (result.stderr.strip().startswith("runtime missing:")):
        return _missing_runtime(name, result.seconds, result.stderr.strip().split(":", 1)[1].strip())
    if result.crashed:
        return GateResult(name, vo.CRASH, result.seconds, "a pytest shard exited without a summary", _command_log(result))
    status, detail = vo.classify_pytest(
        result.code,
        result.stdout + "\n" + result.stderr,
        timed_out=result.timed_out,
        floor=_gate_floor(name),
        stderr=result.stderr,
    )
    if status == vo.MISSING and not require_pass and result.code == 5:
        return _skip(name, "skipped: no tests", result.seconds)
    if status == vo.PASS:
        return _pass(name, result.seconds, detail)
    log = _command_log(result)
    if status == vo.UNVERIFIED:
        return _unverified(name, detail, result.seconds, log)
    return GateResult(name, status, result.seconds, detail, log)


def gate_unit_py311() -> GateResult:
    absent = _missing_test_paths()
    if absent:
        return GateResult("unit-py311", vo.MISSING, 0.0, "test paths no longer exist: %s" % ", ".join(absent))
    return _note_vendor_fallback(
        _judge_pytest("unit-py311", _py311_pytest(UNIT_MARKER, shard=True), require_pass=True),
        "py311",
    )


def _note_vendor_fallback(result: GateResult, profile: str) -> GateResult:
    if result.status != "pass":
        return result
    vendor = _pytest_vendor(profile)
    if vendor is None or vendor.name == "vendor_" + profile:
        return result
    return GateResult(
        result.name,
        result.status,
        result.seconds,
        "%s; pytest from %s" % (result.detail, vendor.name),
        result.log,
    )


def _py39_skip_reason(runtime: Path) -> str | None:
    """Why the 3.9 lane cannot run, or None when the interpreter can import PySide6.

    The interpreter is probed, not its launcher text: a hybrid AppRun script may
    mention ``freecadcmd`` and still run ``-c`` fine. Tests that need a real
    ``python`` executable (for ``--json`` tools) skip themselves.
    """
    if not _is_runtime(runtime):
        return "skipped: no Python 3.9 runtime at %s" % runtime
    probe = _run_command([str(runtime), "-c", "import PySide6"], timeout=60)
    if probe.code != 0:
        tail = (probe.stderr or probe.stdout or "import failed").strip().splitlines()
        detail = tail[-1] if tail else "import failed"
        return "skipped: %s has no PySide6 (%s)" % (runtime, detail[:200])
    return None


def gate_unit_py39() -> GateResult:
    runtime = _runtime("CBCS_FORM_BUILDER_PY39", PY39_DEFAULT)
    if not _is_runtime(runtime):
        return _missing_runtime("unit-py39-pyside6", 0.0, runtime)
    absent = _missing_test_paths()
    if absent:
        return GateResult("unit-py39-pyside6", vo.MISSING, 0.0, "test paths no longer exist: %s" % ", ".join(absent))
    reason = _py39_skip_reason(runtime)
    if reason is not None:
        return _unverified("unit-py39-pyside6", reason.replace("skipped: ", ""))
    return _judge_pytest("unit-py39-pyside6", _py39_pytest(UNIT_MARKER, shard=True), require_pass=True)


def gate_syntax_py39() -> GateResult:
    name = "syntax-py39"
    if not _package_ready():
        return GateResult(name, vo.MISSING, 0.0, "app/features/form_builder has no python files")
    apprun = _runtime("CBCS_FORM_BUILDER_PY39", PY39_DEFAULT)
    if not _is_runtime(apprun):
        return _missing_runtime(name, 0.0, apprun)
    reason = _py39_skip_reason(apprun)
    if reason is not None:
        return _unverified(name, reason.replace("skipped: ", ""))
    program = _syntax_program(FEATURE_DIR, TESTS_DIR / "corpus")
    script = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
    script.write(program)
    script.close()
    try:
        result = _run_command(
            [str(apprun), script.name],
            env=_child_env(),
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    finally:
        os.unlink(script.name)
    detail = "compiled feature sources and generated corpus output"
    for line in result.stdout.splitlines():
        if line.startswith("cbcs-syntax-py39:"):
            detail = line.split(":", 1)[1].strip()
    return _judge_command(name, result, detail, "syntax error")


def _syntax_program(root: Path, corpus: Path) -> str:
    # Runs inside the 3.9 AppRun process. Keep the program free of 3.10 syntax.
    lines = [
        "import pathlib, sys, tempfile",
        "sys.path.insert(0, %s)" % repr(str(REPO_ROOT)),
        "root = pathlib.Path(%s)" % repr(str(root)),
        "corpus = pathlib.Path(%s)" % repr(str(corpus)),
        "errors = []",
        "files = sorted(path for path in root.rglob('*.py') if path.is_file())",
        "for path in files:",
        "    text = path.read_text(encoding='utf-8')",
        "    try:",
        "        compile(text, str(path), 'exec')",
        "    except SyntaxError as exc:",
        "        errors.append('%s:%s: %s' % (path, exc.lineno, exc.msg))",
        "from app.features.form_builder.engine.codegen.api import generate_form_module",
        "from app.features.form_builder.engine.codegen.resources import (",
        "    compile_resource_tree, read_qrc, render_rc_module,",
        ")",
        "from app.features.form_builder.engine.ids import IdAllocator",
        "from app.features.form_builder.engine.project.forms import FormScope",
        "from app.features.form_builder.engine.ui4.reader import UiReadError, read_ui",
        "outputs = []",
        "for path in sorted(corpus.rglob('*.ui')):",
        "    data = path.read_bytes()",
        "    try:",
        "        xml = data.decode('utf-8')",
        "    except UnicodeDecodeError:",
        "        xml = data.decode('latin-1')",
        "    try:",
        "        read = read_ui(xml, allocator=IdAllocator())",
        "        scope = FormScope(",
        "            kind='project',",
        "            ui_path=str(path),",
        "            project_root=str(path.parent),",
        "            generated_path=str(path.with_name('ui_%s.py' % path.stem)),",
        "            window_path=str(path.with_name('%s_window.py' % path.stem)),",
        "            module_name='ui_' + path.stem,",
        "        )",
        "        generated = generate_form_module(",
        "            read.document, scope=scope, source_bytes=data,",
        "        )",
        "    except UiReadError:",
        "        continue",
        "    except Exception as exc:",
        "        errors.append('%s: %s: %s' % (path, type(exc).__name__, exc))",
        "        continue",
        "    if generated.text:",
        "        outputs.append((str(path), generated.text))",
        "def _read_beside(base, rel):",
        "    target = base / rel",
        "    if not target.is_file():",
        "        raise FileNotFoundError(rel)",
        "    return target.read_bytes()",
        "for path in sorted(corpus.rglob('*.qrc')):",
        "    try:",
        "        document = read_qrc(path.read_text(encoding='utf-8'))",
        "        tree, _diags = compile_resource_tree(",
        "            document,",
        "            read_file=lambda rel, base=path.parent: _read_beside(base, rel),",
        "        )",
        "        rendered = render_rc_module(tree, qrc_file_name=path.name)",
        "    except Exception as exc:",
        "        errors.append('%s: %s: %s' % (path, type(exc).__name__, exc))",
        "        continue",
        "    outputs.append((str(path), rendered))",
        "folder = pathlib.Path(tempfile.mkdtemp(prefix='fb-syntax-'))",
        "for index, pair in enumerate(outputs):",
        "    source, text = pair",
        "    out = folder / ('gen_%04d.py' % index)",
        "    out.write_text(text, encoding='utf-8')",
        "    try:",
        "        compile(text, str(out), 'exec')",
        "    except SyntaxError as exc:",
        "        errors.append('%s -> %s:%s: %s' % (source, out.name, exc.lineno, exc.msg))",
        "if errors:",
        "    sys.stderr.write('\\n'.join(errors) + '\\n')",
        "    raise SystemExit(1)",
        "sys.stdout.write(",
        "    'cbcs-syntax-py39: compiled %d files and %d generated outputs\\n'",
        "    % (len(files), len(outputs))",
        ")",
    ]
    return "\n".join(lines) + "\n"


def _resolve_npx() -> str:
    found = shutil.which("npx")
    if found:
        return found
    for candidate in (Path("/usr/local/bin/npx"), Path("/usr/bin/npx")):
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return "npx"


def gate_pyright() -> GateResult:
    name = "pyright"
    if not _package_ready():
        return GateResult(name, vo.MISSING, 0.0, "app/features/form_builder has no python files")
    python = str(_runtime("CBCS_FORM_BUILDER_PY311", PY311_DEFAULT))
    npx = _resolve_npx()
    commands = (
        [npx, "pyright", "--pythonpath", python, "app/features/form_builder"],
        [
            npx,
            "pyright@1.1.410",
            "--pythonpath",
            python,
            "-p",
            "pyrightconfig.tests.json",
            "tests/form_builder",
        ],
    )
    started = time.monotonic()
    details: list[str] = []
    logs: list[str] = []
    env = os.environ.copy()
    env.setdefault("npm_config_yes", "true")
    # A non-login shell can have PATH=/usr/bin:/bin. npx's shebang needs node.
    local_bin = "/usr/local/bin"
    parts = [part for part in env.get("PATH", "").split(os.pathsep) if part]
    if local_bin not in parts:
        env["PATH"] = os.pathsep.join([local_bin, *parts])
    for command in commands:
        result = _run_command(command, env=env, timeout=COMMAND_TIMEOUT_SECONDS)
        label = " ".join(command)
        if result.code != 0 or result.timed_out:
            logs.append("$ " + label)
            logs.append(_command_log(result))
            judged = _judge_command(name, result, "", "pyright exit %s: %s" % (result.code, label))
            return GateResult(name, judged.status, time.monotonic() - started, judged.detail, "\n".join(logs))
        line = _pyright_summary(result.stdout + "\n" + result.stderr)
        details.append(line or label)
    return _pass(name, time.monotonic() - started, "; ".join(details))


def _pyright_summary(text: str) -> str:
    for line in reversed(text.splitlines()):
        stripped = " ".join(line.split())
        if "error" in stripped and "warning" in stripped:
            return stripped
    return ""


def gate_dune() -> GateResult:
    name = "dune"
    result = _run_command(
        [sys.executable, "-m", "tools.dune.check"],
        timeout=COMMAND_TIMEOUT_SECONDS,
    )
    lines = result.stdout.strip().splitlines()
    return _judge_command(name, result, lines[-1] if lines else "dune check ok", "dune check failed")


def gate_fast_shard() -> GateResult:
    name = "fast-shard-regression"
    result = _run_command(
        [sys.executable, str(REPO_ROOT / "testing" / "run_test_shard.py"), "fast"],
        timeout=FAST_SHARD_TIMEOUT_SECONDS,
    )
    text = result.stdout + "\n" + result.stderr
    # The shard is two pytest sessions. Add them so the floor sees every test.
    totals: dict[str, int] = {}
    for line in text.splitlines():
        found, counts = _pytest_counts(line)
        if found:
            for key, value in counts.items():
                totals[key] = totals.get(key, 0) + value
    if totals and not result.timed_out and result.code == 0:
        summary = ", ".join("%d %s" % (totals[k], k) for k in sorted(totals))
        text = text + "\n" + summary + " in 0.0s"
    status, detail = vo.classify_pytest(
        result.code, text, timed_out=result.timed_out, floor=_gate_floor(name), stderr=result.stderr
    )
    if status == vo.PASS:
        return _pass(name, result.seconds, detail)
    if status == vo.UNVERIFIED:
        return _unverified(name, detail, result.seconds, _command_log(result))
    return GateResult(name, status, result.seconds, detail, _command_log(result))


def gate_oracle() -> GateResult:
    missing = [name for name in ("uic", "rcc") if _resolved_qt_tool(name) is None]
    if missing:
        return _unverified("oracle", "missing Qt tool: %s" % ", ".join(missing))
    return _judge_pytest("oracle", _py311_pytest("oracle"), require_pass=True)


def gate_perf() -> GateResult:
    # Mac profile, 5 samples. The n=15 harness is the opt-in speed gate.
    before = _format_load()
    judged = _judge_pytest(
        "perf",
        _py311_pytest("perf", timeout=PERF_GATE_TIMEOUT_SECONDS),
        require_pass=True,
    )
    after = _format_load()
    detail = "%s; loadavg 1m/5m/15m start %s end %s" % (judged.detail, before, after)
    return GateResult(judged.name, judged.status, judged.seconds, detail, judged.log)


def _resolve_docker() -> str | None:
    found = shutil.which("docker")
    if found:
        return found
    for candidate in ("/usr/bin/docker", "/usr/local/bin/docker"):
        if os.access(candidate, os.X_OK):
            return candidate
    return None


def _docker_unavailable() -> str | None:
    docker = _resolve_docker()
    if docker is None:
        return "docker unavailable: docker is not installed"
    probe = _run_command([docker, "info"], timeout=30)
    if probe.code != 0:
        text = (probe.stderr or probe.stdout or "docker info failed").strip()
        line = text.splitlines()[-1] if text else "docker info failed"
        return "docker unavailable: %s" % line[:300]
    return None


def _pgtest_vendor() -> Path:
    for candidate in _vendor_candidates("vendor_pgtest"):
        if candidate.is_dir():
            return candidate
    return REPO_ROOT.parent / "ChoreBoyCodeStudio_artifacts" / "vendor_pgtest"


# The 9.3 server logs this for every login it rejects. The gate counts it.
_PG93_REJECTED = "password authentication failed for user"


def _pg93_secret_env(password: str) -> dict[str, str]:
    """Docker reads ``-e NAME`` from this env, so the password is never on an argv."""

    env = os.environ.copy()
    env["POSTGRES_PASSWORD"] = password
    env["PGPASSWORD"] = password
    return env


def _wait_pg_isready(container: str, docker: str, env: dict[str, str]) -> str | None:
    """Wait until the entrypoint has created the database and restarted on TCP.

    ``pg_isready`` succeeds on the temporary server initdb starts, before
    ``POSTGRES_DB`` exists. That server listens on the socket only, so a
    password login over TCP to that database is the ready check.
    """

    deadline = time.monotonic() + 90
    last = ""
    while time.monotonic() < deadline:
        result = _run_command(
            [
                docker,
                "exec",
                "-e",
                "PGPASSWORD",
                container,
                "psql",
                "-w",
                "-h",
                "127.0.0.1",
                "-U",
                "cbcs",
                "-d",
                "cbcs",
                "-c",
                "SELECT 1",
            ],
            env=env,
            timeout=20,
        )
        if result.code == 0:
            return None
        last = (result.stdout + "\n" + result.stderr).strip()
        time.sleep(1)
    return "pg_isready did not succeed (%s)" % (last or "no output")


def _pg93_trust_refused(container: str, docker: str) -> str | None:
    """None when the server refuses a password-less login on the socket and on TCP.

    The auth cases only mean something when pg_hba has no ``trust`` line.
    """

    env = os.environ.copy()
    env.pop("PGPASSWORD", None)
    for host in ((), ("-h", "127.0.0.1")):
        result = _run_command(
            [docker, "exec", container, "psql", "-w", *host, "-U", "cbcs", "-d", "cbcs", "-c", "SELECT 1"],
            env=env,
            timeout=20,
        )
        where = "TCP" if host else "socket"
        if result.code == 0:
            return "the server accepted a login without a password over the %s; pg_hba must be md5-only" % where
        said = (result.stdout + "\n" + result.stderr).lower()
        if "password" not in said:
            return "password-less login over the %s failed for another reason: %s" % (where, said.strip()[:200])
    return None


def _pg93_server_facts(container: str, docker: str, env: dict[str, str]) -> tuple[str, int]:
    """The server version and how many logins the server has rejected so far."""

    version = _run_command(
        [
            docker,
            "exec",
            "-e",
            "PGPASSWORD",
            container,
            "psql",
            "-w",
            "-At",
            "-h",
            "127.0.0.1",
            "-U",
            "cbcs",
            "-d",
            "cbcs",
            "-c",
            "SHOW server_version",
        ],
        env=env,
        timeout=20,
    )
    logs = _run_command([docker, "logs", container], timeout=30)
    rejected = (logs.stdout + "\n" + logs.stderr).count(_PG93_REJECTED)
    return version.stdout.strip() or "unknown", rejected


# A login with SELECT only, for the permission-denied case
# (test_live_pg_restricted_role_permission_denied_recovers_transaction).
_PG93_READER = "cbcs_reader"


def _pg93_create_reader(container: str, docker: str, env: dict[str, str], password: str) -> str | None:
    """Create the restricted login. The SQL goes over stdin, so its password is on no argv."""

    result = _run_command(
        [
            docker,
            "exec",
            "-i",
            "-e",
            "PGPASSWORD",
            container,
            "psql",
            "-w",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "127.0.0.1",
            "-U",
            "cbcs",
            "-d",
            "cbcs",
            "-f",
            "-",
        ],
        env=env,
        timeout=30,
        input_text="CREATE ROLE %s LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '%s';\n"
        % (_PG93_READER, password),
    )
    if result.code != 0:
        said = (result.stdout + "\n" + result.stderr).replace(password, "***").strip()
        return "could not create the restricted role: %s" % said[:200]
    return None


def _redacted(result: GateResult, *secrets_: str) -> GateResult:
    detail = result.detail
    log = result.log
    for secret in secrets_:
        if secret:
            detail = detail.replace(secret, "***")
            log = log.replace(secret, "***")
    return GateResult(result.name, result.status, result.seconds, detail, log)


def _published_port(container: str, docker: str) -> str | None:
    result = _run_command([docker, "port", container, "5432"], timeout=20)
    if result.code != 0:
        return None
    text = result.stdout.strip().splitlines()
    if not text or ":" not in text[0]:
        return None
    return text[0].rsplit(":", 1)[-1].strip() or None


def gate_pg93() -> GateResult:
    """Start one labeled Postgres 9.3 container, run the pg93 tests, then remove that container.

    The server is md5-only (``initdb --auth=md5``, no ``trust`` line) with a
    password made for this run, so the wrong-password cases hit a real
    server rejection. The gate checks both: a password-less login is
    refused before the tests, and the server logged rejected logins after.
    A SELECT-only login with its own generated password backs the
    permission-denied case, so no pg93 case skips for a missing role.
    """

    name = "pg93"
    runtime = _runtime("CBCS_FORM_BUILDER_PY311", PY311_DEFAULT)
    if not _is_runtime(runtime):
        return _missing_runtime(name, 0.0, runtime)
    preset = os.environ.get("CBCS_PG93_DSN", "").strip()
    if preset:
        # The caller owns this database. Run the tests against it, start nothing.
        result = _pytest_in_runtime(
            runtime, "py311", "pg93", extra_paths=(_pgtest_vendor(),), extra_env={"CBCS_PG93_DSN": preset}
        )
        return _judge_pytest(name, result, require_pass=True)
    unavailable = _docker_unavailable()
    if unavailable is not None:
        return _unverified(name, "no pg93 database (%s); set CBCS_PG93_DSN or start docker" % unavailable)
    docker = _resolve_docker() or "docker"
    password = secrets.token_urlsafe(24)
    reader_password = secrets.token_urlsafe(24)
    secret_env = _pg93_secret_env(password)
    started = time.monotonic()
    container = ""
    try:
        launched = _run_command(
            [
                docker,
                "run",
                "--rm",
                "-d",
                "--label",
                "dev.lease=run",
                "--label",
                "dev.checkout=%s" % REPO_ROOT,
                "--label",
                "dev.owner=grok/m8.1",
                "--label",
                "dev.purpose=pg93 tests",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-e",
                "POSTGRES_PASSWORD",
                "-e",
                "POSTGRES_INITDB_ARGS=--auth=md5",
                "-e",
                "POSTGRES_USER=cbcs",
                "-e",
                "POSTGRES_DB=cbcs",
                "-p",
                "127.0.0.1::5432",
                "postgres:9.3",
            ],
            env=secret_env,
            timeout=180,
        )
        if launched.code != 0:
            return _fail(name, launched.seconds, "docker run failed", _command_log(launched))
        container = launched.stdout.strip().splitlines()[-1].strip() if launched.stdout.strip() else ""
        if not container:
            return _fail(name, launched.seconds, "docker run returned no container id", _command_log(launched))
        ready = _wait_pg_isready(container, docker, secret_env)
        if ready is not None:
            return _fail(name, time.monotonic() - started, ready)
        trusted = _pg93_trust_refused(container, docker)
        if trusted is not None:
            return _fail(name, time.monotonic() - started, trusted)
        reader = _pg93_create_reader(container, docker, secret_env, reader_password)
        if reader is not None:
            return _fail(name, time.monotonic() - started, reader)
        port = _published_port(container, docker)
        if port is None:
            return _fail(name, time.monotonic() - started, "docker port did not publish 5432")
        _version, rejected_before = _pg93_server_facts(container, docker, secret_env)
        dsn = "host=127.0.0.1 port=%s user=cbcs password=%s dbname=cbcs" % (port, password)
        result = _pytest_in_runtime(
            runtime,
            "py311",
            "pg93",
            extra_paths=(_pgtest_vendor(),),
            extra_env={
                "CBCS_PG93_DSN": dsn,
                "CBCS_PG_RESTRICTED_USER": _PG93_READER,
                "CBCS_PG_RESTRICTED_PASSWORD": reader_password,
            },
        )
        judged = _judge_pytest(name, result, require_pass=True)
        if judged.status != "pass":
            return _redacted(judged, password, reader_password)
        version, rejected_after = _pg93_server_facts(container, docker, secret_env)
        rejected = rejected_after - rejected_before
        if rejected <= 0:
            return _fail(
                name,
                judged.seconds,
                "%s; but the server logged no rejected login, so no auth case reached it" % judged.detail,
            )
        detail = "%s; PostgreSQL %s md5-only, %d logins rejected by the server" % (judged.detail, version, rejected)
        return _redacted(GateResult(name, judged.status, judged.seconds, detail, judged.log), password, reader_password)
    finally:
        if container:
            _run_command([docker, "rm", "-fv", container], timeout=60)


def gate_speed() -> GateResult:
    name = "speed"
    runtime = _runtime("CBCS_FORM_BUILDER_PY311", PY311_DEFAULT)
    if not _is_runtime(runtime):
        return _missing_runtime(name, 0.0, runtime)
    script = REPO_ROOT / "tools" / "form_builder_speed.py"
    with tempfile.TemporaryDirectory(prefix="cbcs_speed_") as tmp:
        report_path = Path(tmp) / "speed.json"
        result = _run_command(
            [str(runtime), str(script), "--profile", "mac", "--json", str(report_path)],
            env=_child_env({"PYTHONPATH": str(REPO_ROOT)}),
            timeout=180,
        )
        report = None
        if report_path.is_file():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except ValueError:
                report = None
    if result.timed_out or result.code in (127,) or result.code < 0 or result.code >= 128 or report is None:
        return _judge_command(name, result, "", "speed harness exit %s without a report" % result.code)
    status, detail = vo.classify_speed(report)
    if status == vo.PASS:
        return _pass(name, result.seconds, "full mac harness, 15 samples, forms 300/600/1000; %s" % detail)
    if status == vo.UNVERIFIED:
        return _unverified(name, detail, result.seconds, _command_log(result))
    return GateResult(name, status, result.seconds, detail, _command_log(result))


def _format_load() -> str:
    try:
        one, five, fifteen = os.getloadavg()
    except OSError:
        return "unavailable"
    return "%.2f/%.2f/%.2f" % (one, five, fifteen)


_GATE_RUNNERS: dict[str, Callable[[], GateResult]] = {
    "unit-py311": gate_unit_py311,
    "unit-py39-pyside6": gate_unit_py39,
    "syntax-py39": gate_syntax_py39,
    "pyright": gate_pyright,
    "dune": gate_dune,
    "fast-shard-regression": gate_fast_shard,
    "oracle": gate_oracle,
    "perf": gate_perf,
    "speed": gate_speed,
    "pg93": gate_pg93,
}


if __name__ == "__main__":
    raise SystemExit(main())
