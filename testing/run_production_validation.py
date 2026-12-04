#!/usr/bin/env python3
"""Permanent production validation gate for ChoreBoy Code Studio.

Integrates existing repository tooling (`package.py`, `tools.dune.check`,
`testing/run_form_builder_checks.py`, `tools/form_builder_speed.py`) with live
ChoreBoy VM verification via `cbfarm-mcp-call`.

Classifications (never reports `pass` when an environment was not exercised):
  - pass           : executed and verified against acceptance assertions
  - fail           : executed and failed one or more assertions
  - timeout        : the command ran out of time
  - crash          : killed by a signal, or exited without a result
  - missing        : a suite collected nothing or fewer tests than its recorded floor
  - budget         : a speed row is over its absolute cap
  - warnings       : passed but product code emitted warnings (see validation_outcomes)
  - blocked        : could not execute (missing cbfarm lease, host, or tool)
  - unverified     : the runtime cannot run it (no pg93, no display, missing module)
  - unsupported    : like unverified; reported as not verified
  - not_applicable : the product intentionally does not support the check on this runtime
The overall result is `pass` only when every gate is `pass` or `not_applicable`.

Example usage:
  # Local static + reproducible cp39 package build check (marks VM lanes blocked)
  python3 testing/run_production_validation.py --local-gates --build-package

  # Full production validation against live cbfarm solo (V6.5) and exp (FC 1.1.1) leases
  python3 testing/run_production_validation.py \
      --local-gates --build-package \
      --solo-env <solo_env> --exp-env <exp_env> \
      --with-screenshots --output-dir /tmp/cbcs_prod_gate
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from testing import validation_outcomes as vo  # noqa: E402

# Overall verdicts, worst first. Only ``pass`` and ``not_applicable`` gates leave the result green.
_OVERALL_ORDER = (
    "crash", "timeout", "fail", "budget", "missing", "blocked", "unverified", "unsupported", "warnings",
)

DEFAULT_ARCHIVE_PASSWORD = b"rsd"
MAX_ARCHIVE_BYTES = 15 * 1024 * 1024
REQUIRED_HELPERS = (
    "run_editor.py",
    "run_runner.py",
    "run_plugin_host.py",
    "run_form_preview.py",
    "run_schema_helper.py",
)
REQUIRED_BUNDLED_PLUGINS = (
    "cbcs.dependency_audit",
    "cbcs.freecad_helpers",
    "cbcs.packaging_tools",
    "cbcs.pytest",
    "cbcs.python_diagnostics",
    "cbcs.python_tools",
    "cbcs.runtime_explainers",
    "cbcs.templates.standard",
)


@dataclass
class GateOutcome:
    gate_id: str
    category: str
    target: str
    status: str  # see the module docstring
    elapsed_s: float
    summary: str
    details: Dict[str, Any] = field(default_factory=dict)
    screenshots: List[str] = field(default_factory=list)


def _git_provenance() -> Dict[str, Any]:
    head = "unknown"
    branch = "unknown"
    dirty = False
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO_ROOT), text=True
        ).strip()
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(REPO_ROOT), text=True
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=str(REPO_ROOT), text=True
        ).strip()
        dirty = bool(status)
    except Exception:
        pass
    return {"head": head, "branch": branch, "dirty": dirty}


def _host_load() -> List[float]:
    if hasattr(os, "getloadavg"):
        try:
            return [round(x, 2) for x in os.getloadavg()]
        except OSError:
            pass
    return [0.0, 0.0, 0.0]


def _find_cbfarm_cli(explicit: Optional[str]) -> Optional[Path]:
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_cli = os.environ.get("CBCS_CBFARM_MCP_CALL", "").strip()
    if env_cli:
        candidates.append(Path(env_cli).expanduser())
    which = shutil.which("cbfarm-mcp-call")
    if which:
        candidates.append(Path(which))
    candidates.append(Path.home() / "Projects" / "cb_probes-main" / "harness" / "cbfarm-mcp-call")
    for cand in candidates:
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return cand
    return None


def _cbfarm_call(
    cli: Path,
    host: str,
    tool: str,
    payload: Dict[str, Any],
    *,
    allow_roots: Sequence[str] = (),
    save_dir: Optional[Path] = None,
    timeout_s: int = 240,
) -> subprocess.CompletedProcess:
    cmd = [str(cli), "--host", host]
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        cmd.extend(["--save-dir", str(save_dir)])
    for root in allow_roots:
        cmd.extend(["--allow-root", root])
    cmd.extend([tool, json.dumps(payload)])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)


def _cbfarm_sh(
    cli: Path,
    host: str,
    env_id: str,
    command: str,
    *,
    timeout_s: int = 180,
) -> subprocess.CompletedProcess:
    return _cbfarm_call(
        cli,
        host,
        "do",
        {"env": env_id, "machine": "net1", "verb": "sh", "command": command, "timeout_s": timeout_s},
        timeout_s=timeout_s + 30,
    )


def _cbfarm_push(
    cli: Path,
    host: str,
    env_id: str,
    local_paths: Sequence[Path],
    dest: str,
) -> None:
    roots = sorted({str(p.resolve().parent) for p in local_paths})
    res = _cbfarm_call(
        cli,
        host,
        "push",
        {"env": env_id, "machine": "net1", "local_path": [str(p.resolve()) for p in local_paths], "dest": dest},
        allow_roots=roots,
        timeout_s=120,
    )
    if res.returncode != 0:
        raise RuntimeError("cbfarm push failed: %s %s" % (res.stdout.strip(), res.stderr.strip()))


def _cbfarm_pull(
    cli: Path,
    host: str,
    env_id: str,
    remote_rel: str,
    local_dest: Path,
) -> Path:
    local_dest.parent.mkdir(parents=True, exist_ok=True)
    res = _cbfarm_call(
        cli,
        host,
        "pull",
        {"env": env_id, "machine": "net1", "path": remote_rel},
        save_dir=local_dest.parent,
        timeout_s=120,
    )
    if res.returncode != 0:
        raise RuntimeError("cbfarm pull %s failed: %s %s" % (remote_rel, res.stdout.strip(), res.stderr.strip()))
    match = re.search(r"pulled \d+ file\(s\) into ([^\n:]+):", res.stdout)
    src: Optional[Path] = None
    if match:
        cand = Path(match.group(1).strip()) / Path(remote_rel).name
        if cand.is_file():
            src = cand
    img_match = re.search(r"\[image saved: ([^\]]+)\]", res.stdout)
    if src is None and img_match:
        cand = Path(img_match.group(1).strip())
        if cand.is_file():
            src = cand
    if src is None:
        raise FileNotFoundError("pulled file not found in output: %s" % res.stdout.strip())
    shutil.copy2(str(src), str(local_dest))
    if img_match:
        auto_img = Path(img_match.group(1).strip())
        if auto_img.is_file() and auto_img.resolve() != local_dest.resolve():
            try:
                auto_img.unlink()
            except OSError:
                pass
    return local_dest


def _run_local_cmd(gate_id: str, cmd: Sequence[str], timeout_s: int = 180) -> GateOutcome:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except FileNotFoundError as exc:
        return GateOutcome(gate_id, "local", "host", "blocked", round(time.perf_counter() - t0, 2), str(exc))
    except subprocess.TimeoutExpired:
        return GateOutcome(
            gate_id,
            "local",
            "host",
            "timeout",
            round(time.perf_counter() - t0, 2),
            "timed out after %ds" % timeout_s,
        )
    elapsed = round(time.perf_counter() - t0, 2)
    tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:])
    return _local_outcome(gate_id, proc.returncode, elapsed, tail)


def _local_outcome(gate_id: str, returncode: int, elapsed: float, tail: str) -> GateOutcome:
    """Map a local command's exit code to a status.

    ``run_form_builder_checks.py`` exits 3 when nothing failed but a gate was
    unverified or raised warnings. Its own output says which, in ``tail``.
    """
    details = {"returncode": returncode, "tail": tail}
    if returncode == 0:
        return GateOutcome(gate_id, "local", "host", "pass", elapsed, "passed", {"tail": tail})
    if returncode == 3:
        status = "warnings" if "warnings" in tail and "unverified" not in tail else "unverified"
        return GateOutcome(gate_id, "local", "host", status, elapsed, "not verified (exit 3)", details)
    if returncode < 0 or returncode >= 128:
        return GateOutcome(gate_id, "local", "host", "crash", elapsed, "killed by signal (exit %d)" % returncode, details)
    return GateOutcome(gate_id, "local", "host", "fail", elapsed, "exit %d" % returncode, details)


def _is_elf64_x86_64(header: bytes) -> bool:
    return len(header) >= 20 and header[:4] == b"\x7fELF" and header[4] == 2 and header[5] == 1 and header[18:20] == b"\x3e\x00"


def _verify_package_zip(zip_path: Path) -> GateOutcome:
    t0 = time.perf_counter()
    if not zip_path.is_file():
        return GateOutcome("package.verify_cp39", "package", "linux-x86_64-cp39", "fail", 0.0, "zip missing: %s" % zip_path)
    size_bytes = zip_path.stat().st_size
    sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    issues: List[str] = []
    if size_bytes > MAX_ARCHIVE_BYTES:
        issues.append("archive %.2f MB exceeds %.2f MB budget" % (size_bytes / 1048576.0, MAX_ARCHIVE_BYTES / 1048576.0))
    elf_checked: Dict[str, bool] = {}
    found_helpers: List[str] = []
    found_plugins: Set[str] = set()
    has_cp39_binding = False
    has_cp311_binding = False
    with zipfile.ZipFile(str(zip_path), "r") as zf:
        names = zf.namelist()
        for helper in REQUIRED_HELPERS:
            if any(n.endswith("/payload/" + helper) or n.endswith("payload/" + helper) for n in names):
                found_helpers.append(helper)
            else:
                issues.append("missing packaged helper: %s" % helper)
        for name in names:
            parts = name.split("/")
            if "bundled_plugins" in parts:
                idx = parts.index("bundled_plugins")
                if idx + 1 < len(parts) and parts[idx + 1]:
                    found_plugins.add(parts[idx + 1])
            if name.endswith(".so") and "/vendor/tree_sitter" in name:
                if "cpython-39-x86_64-linux-gnu.so" in name:
                    has_cp39_binding = True
                if "cpython-311" in name:
                    has_cp311_binding = True
                try:
                    raw = zf.read(name, pwd=DEFAULT_ARCHIVE_PASSWORD)[:24]
                except RuntimeError:
                    raw = zf.read(name)[:24]
                ok_elf = _is_elf64_x86_64(raw)
                elf_key = Path(name).parent.name + "/" + Path(name).name
                elf_checked[elf_key] = ok_elf
                if not ok_elf:
                    issues.append("non-ELF64-x86_64 native binding: %s" % name)
    for req_plugin in REQUIRED_BUNDLED_PLUGINS:
        if req_plugin not in found_plugins:
            issues.append("missing bundled plugin: %s" % req_plugin)
    if not has_cp39_binding:
        issues.append("missing cp39 Linux tree_sitter binding")
    if has_cp311_binding:
        issues.append("unexpected cp311 binding shipped in cp39 ChoreBoy package")
    elapsed = round(time.perf_counter() - t0, 2)
    details = {
        "zip_path": str(zip_path),
        "size_mb": round(size_bytes / 1048576.0, 2),
        "sha256": sha256,
        "helpers_present": found_helpers,
        "bundled_plugins_count": len(found_plugins),
        "tree_sitter_elf64_checked": len(elf_checked),
        "issues": issues,
    }
    if issues:
        return GateOutcome(
            "package.verify_cp39",
            "package",
            "linux-x86_64-cp39",
            "fail",
            elapsed,
            "%d contract issue(s)" % len(issues),
            details,
        )
    return GateOutcome(
        "package.verify_cp39",
        "package",
        "linux-x86_64-cp39",
        "pass",
        elapsed,
        "%.2f MB, %d ELF64 bindings, %d bundled plugins, %d helpers"
        % (details["size_mb"], len(elf_checked), len(found_plugins), len(found_helpers)),
        details,
    )


def _build_package(output_dir: Path, version_tag: str) -> Tuple[Optional[Path], GateOutcome]:
    t0 = time.perf_counter()
    pkg_dir = output_dir / "dist_build"
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    pkg_dir.mkdir(parents=True, exist_ok=True)
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        from app.packaging.product_builder import build_product_artifact, default_artifacts_dir

        shared_artifacts = default_artifacts_dir(REPO_ROOT)
        for cache_name in ("vendor_py39", "vendor_cp39_cache"):
            src_cache = shared_artifacts / cache_name
            dst_cache = pkg_dir / cache_name
            if src_cache.exists() and not dst_cache.exists():
                dst_cache.symlink_to(src_cache)

        result = build_product_artifact(
            repo_root=REPO_ROOT,
            version=version_tag,
            artifacts_dir=pkg_dir,
            print_status=False,
        )
    except Exception as exc:
        return None, GateOutcome(
            "package.build_cp39",
            "package",
            "linux-x86_64-cp39",
            "fail",
            round(time.perf_counter() - t0, 2),
            "build_product_artifact failed: %s" % exc,
        )
    elapsed = round(time.perf_counter() - t0, 2)
    zip_path = Path(result.archive_path)
    if not zip_path.is_file():
        return None, GateOutcome(
            "package.build_cp39",
            "package",
            "linux-x86_64-cp39",
            "fail",
            elapsed,
            "build_product_artifact produced no zip archive",
        )
    return zip_path, GateOutcome(
        "package.build_cp39",
        "package",
        "linux-x86_64-cp39",
        "pass" if result.archive_within_budget else "fail",
        elapsed,
        "built %s (%.2f MB)" % (zip_path.name, result.archive_size_bytes / 1048576.0),
        {
            "zip_path": str(zip_path),
            "archive_size_bytes": result.archive_size_bytes,
            "archive_budget_bytes": result.archive_budget_bytes,
            "warnings": list(result.warnings),
        },
    )


_GUEST_GATE_SCRIPT = r'''#!/usr/bin/env python3
"""Self-contained guest smoke & E2E verification executed inside real ChoreBoy AppRun."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import List

TARGET = os.environ["CBCS_GATE_TARGET"]
PKG_ROOT = Path(os.environ["CBCS_GATE_PKG_ROOT"])
OUT_DIR = Path(os.environ["CBCS_GATE_OUT_DIR"])
WITH_SHOTS = os.environ.get("CBCS_GATE_SHOTS", "0") == "1"


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(f"/home/default/cbcs_prod_gate_{TARGET}")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    fake_home = work / "home"
    (fake_home / "Desktop").mkdir(parents=True, exist_ok=True)
    # Install under /home/default/FreeCAD/CBCS/ so ChoreBoy AppArmor permits .so mmap (mr)
    install_dir = Path(f"/home/default/FreeCAD/CBCS/_prod_gate_{TARGET}")
    if install_dir.exists():
        shutil.rmtree(install_dir)
    state_root = work / "state"
    state_root.mkdir(parents=True, exist_ok=True)

    apparmor_attr = ""
    try:
        apparmor_attr = Path("/proc/self/attr/current").read_text(encoding="utf-8").strip()
    except OSError:
        pass

    def _guest_load() -> List[float]:
        try:
            return [round(x, 2) for x in os.getloadavg()]
        except OSError:
            return []

    result = {
        "target": TARGET,
        "provenance": {
            "python": sys.version.split()[0],
            "executable": sys.executable,
            "apparmor_current": apparmor_attr,
            "cpus": os.cpu_count() or 1,
            "load_start": _guest_load(),
        },
        "checks": [],
        "screenshots": [],
    }

    def check(cid: str, fn) -> None:
        t0 = time.perf_counter()
        try:
            detail = fn()
            result["checks"].append({
                "id": cid,
                "status": "pass",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "detail": detail,
            })
        except Exception as exc:
            result["checks"].append({
                "id": cid,
                "status": "fail",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()[-1000:],
            })

    # 1. Fresh install via real installer/install.py
    def chk_install():
        inst_py = next(PKG_ROOT.rglob("installer/install.py"))
        pkg_dir = inst_py.parent.parent
        mod = _load_mod(inst_py, "cbcs_gate_installer")
        manifest = mod.load_package_manifest(pkg_dir)
        outcome = mod.perform_install(
            manifest=manifest,
            package_root=pkg_dir,
            install_dir=install_dir,
            home_roots=[fake_home],
        )
        assert outcome.ok, f"perform_install failed: {outcome}"
        marker = mod.read_installed_marker(install_dir, manifest.install_marker_filename)
        assert marker.get("package_id") == manifest.package_id
        return {
            "install_dir": str(install_dir),
            "version": marker.get("version"),
            "bundled_plugins": sorted(p.name for p in (install_dir / "bundled_plugins").iterdir() if p.is_dir()),
        }

    check("install_verification", chk_install)

    if str(install_dir) not in sys.path:
        sys.path.insert(0, str(install_dir))
    vdir = install_dir / "vendor"
    if vdir.is_dir() and str(vdir) not in sys.path:
        sys.path.append(str(vdir))

    # 2. Native dependencies & Qt runtime check (via real production tree-sitter loader)
    def chk_native_deps():
        from app.qt.qt_compat import QT_API
        from app.treesitter.loader import initialize_tree_sitter_runtime, language_module, tree_sitter_module
        import pyflakes
        import jedi
        import black
        import isort
        import dulwich
        ts_st = initialize_tree_sitter_runtime(install_dir)
        assert ts_st.is_available, f"tree-sitter unavailable: {ts_st.message}"
        ts_mod = tree_sitter_module()
        py_mod = language_module("python")
        assert ts_mod is not None and py_mod is not None
        parser = ts_mod.Parser(ts_mod.Language(py_mod.language()))
        tree = parser.parse(b"def total(qty, price):\n    return qty * price\n")
        assert tree.root_node.type == "module" and tree.root_node.child_count == 1
        info = {
            "qt_api": QT_API,
            "tree_sitter_source": ts_st.source,
            "tree_sitter_version": ts_st.version,
            "tree_sitter_languages": len(ts_st.available_language_keys),
            "jedi": getattr(jedi, "__version__", "?"),
            "black": getattr(black, "__version__", "?"),
        }
        if TARGET == "exp":
            import psycopg
            info["psycopg"] = getattr(psycopg, "__version__", "?")
        return info

    check("native_dependencies", chk_native_deps)

    # 3. Form Builder feature gating
    def chk_feature_gating():
        from app.features.form_builder.install import form_builder_enabled
        enabled = bool(form_builder_enabled())
        expected = (TARGET == "exp")
        assert enabled is expected, f"expected form_builder_enabled={expected} on {TARGET}, got {enabled}"
        return {"form_builder_enabled": enabled, "expected": expected}

    check("form_builder_feature_gating", chk_feature_gating)

    # 4. Live IDE workflow smoke on X11 :0
    os.environ.pop("CBCS_DISABLE_BACKGROUND_RUNTIME", None)
    os.environ["CBCS_SYNC_PROJECT_OPEN"] = "1"
    from app.qt.QtCore import QEventLoop, QTimer
    from app.qt.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication(["cbcs_prod_gate"])

    def pump(ms: int = 80) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        (getattr(loop, "exec", None) or loop.exec_)()

    def wait_until(pred, timeout_s: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            app.processEvents()
            if pred():
                return True
            pump(40)
        return bool(pred())

    proj_dir = work / "GateProject"
    ctx = {}

    def chk_ide_workflow():
        from app.project.project_service import create_blank_project
        from app.shell.main_window import MainWindow
        from app.intelligence.api_index import provide_api_index_member_items
        from app.editors.search_panel import find_in_files
        from app.run.run_service import RunService
        from app.plugins.runtime_manager import PluginRuntimeManager

        create_blank_project(proj_dir, project_name="GateProject")
        (proj_dir / "main.py").write_text(
            "import os\ndef calc(q, p):\n    return round(q * p * 1.06, 2)\nprint('GATE_TOTAL=' + str(calc(10, 12.5)), flush=True)\n",
            encoding="utf-8",
        )
        t_start = time.perf_counter()
        w = MainWindow(state_root=str(state_root))
        ctx["window"] = w
        w.resize(1280, 800)
        w.show()
        pump(200)
        startup_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        w._file_project_commands_workflow.open_project_by_path(str(proj_dir))
        assert wait_until(lambda: w._loaded_project is not None, timeout_s=10.0)
        assert w._editor_tab_factory.open_file_in_editor(str(proj_dir / "main.py"))
        pump(150)
        os_items = [it.insert_text for it in provide_api_index_member_items(module_name="os", member_prefix="", limit=100)]
        assert "getcwd" in os_items and "listdir" in os_items
        hits = find_in_files(str(proj_dir), "GATE_TOTAL")
        assert len(hits) == 1

        out_buf = []
        done = {"rc": None}
        rs = RunService(
            on_event=lambda ev: (
                out_buf.append(ev.text) if ev.event_type == "output" and ev.text else None,
                done.__setitem__("rc", ev.return_code) if ev.event_type == "exit" else None,
            )
        )
        rs.start_run(w._loaded_project, entry_file="main.py", mode="python_script")
        assert wait_until(lambda: done["rc"] is not None, timeout_s=15.0)
        assert done["rc"] == 0 and "GATE_TOTAL=132.5" in "".join(out_buf)

        pm = PluginRuntimeManager(state_root=str(state_root))
        try:
            pm.start()
            assert wait_until(lambda: pm.is_running(), timeout_s=15.0)
            fmt = pm.invoke_workflow_query(
                "cbcs.python_tools:formatter",
                {"source_text": "x=1+2\n", "file_path": str(proj_dir / "a.py"), "project_root": str(proj_dir)},
                timeout_seconds=15.0,
                activation_event="on_provider:formatter",
            )
            assert isinstance(fmt, dict) and fmt.get("formatted_text", "").strip() == "x = 1 + 2"
        finally:
            pm.stop()

        if WITH_SHOTS:
            shot = OUT_DIR / f"gate_{TARGET}_ide.png"
            w.grab().save(str(shot))
            result["screenshots"].append(shot.name)
        return {"startup_ms": startup_ms, "run_ok": True, "plugin_format_ok": True}

    check("ide_e2e_smoke", chk_ide_workflow)

    # 5. Exp-only: Form Builder + Generated Standalone App check (including visible detail lines!)
    if TARGET == "exp":
        def chk_exp_form_builder_and_generated_app():
            from app.features.form_builder.engine.codegen.api import generate_form_module
            from app.features.form_builder.engine.data.connections import Connection, ConnectionSet, save_connections
            from app.features.form_builder.engine.data.connections_module import render_connections_module
            from app.features.form_builder.engine.data.schema_sqlite import read_sqlite_file
            from app.features.form_builder.engine.ids import IdAllocator
            from app.features.form_builder.engine.project.forms import classify_form
            from app.features.form_builder.engine.project.from_table_plan import TableRequest, choice_for, plan_forms
            from app.features.form_builder.engine.ui4.reader import read_ui
            from app.features.form_builder.qtside.dialogs.table_apply import render_plans
            from app.packaging.packager import package_project

            (proj_dir / "data").mkdir(exist_ok=True)
            db_path = proj_dir / "data" / "gate.sqlite3"
            con = sqlite3.connect(str(db_path))
            con.executescript(
                "PRAGMA foreign_keys=ON;"
                "CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT NOT NULL);"
                "CREATE TABLE invoices(id INTEGER PRIMARY KEY, invoice_no TEXT NOT NULL UNIQUE, customer_id INTEGER NOT NULL REFERENCES customers(id));"
                "CREATE TABLE invoice_lines(id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL REFERENCES invoices(id), line_no INTEGER NOT NULL, sku TEXT NOT NULL, qty INTEGER NOT NULL);"
                "INSERT INTO customers VALUES(1,'Acme Barn');"
                "INSERT INTO invoices VALUES(1,'G-001',1);"
                "INSERT INTO invoice_lines VALUES(1,1,1,'SKU-1',5),(2,1,2,'SKU-2',12);"
            )
            con.commit()
            con.close()

            conns = ConnectionSet((Connection("gate_db", "Gate DB", "sqlite", file="data/gate.sqlite3"),))
            save_connections(proj_dir, conns)
            schema = read_sqlite_file(str(db_path), "gate_db", read_at="2026-12-03T00:00:00Z")
            inv_tbl = next(t for t in schema.tables if t.name == "invoices")
            choices = tuple(choice_for(col, inv_tbl) for col in inv_tbl.columns)
            req = TableRequest(
                connection="gate_db",
                table="invoices",
                columns=choices,
                make="both",
                lines_table="invoice_lines",
                stem="invoice",
                date_format="yyyy-MM-dd",
            )
            planned = plan_forms(req, schema)
            assert not planned.disabled_reason, f"plan disabled: {planned.disabled_reason}"
            rendered = render_plans(req, schema, str(proj_dir))
            forms_dir = proj_dir / "forms"
            forms_dir.mkdir(exist_ok=True)
            (forms_dir / "__init__.py").write_text("", encoding="utf-8")
            for stem, ui_text in rendered:
                (forms_dir / f"{stem}.ui").write_text(ui_text, encoding="utf-8")
            ui_path = forms_dir / "invoice.ui"
            assert ui_path.is_file(), f"invoice.ui not written: {[s for s, _ in rendered]}"

            for ui_f in sorted(forms_dir.glob("*.ui")):
                raw_bytes = ui_f.read_bytes()
                doc = read_ui(raw_bytes.decode("utf-8"), allocator=IdAllocator()).document
                scope = classify_form(str(ui_f), project_root=str(proj_dir))
                gen = generate_form_module(doc, scope=scope, source_bytes=raw_bytes)
                assert gen.text and scope.generated_path, f"codegen failed for {ui_f.name}"
                ast.parse(gen.text)
                Path(scope.generated_path).write_text(gen.text, encoding="utf-8")
            (proj_dir / "cbcs_connections.py").write_text(
                render_connections_module(conns, project_slug="gate_project"), encoding="utf-8"
            )

            w = ctx["window"]
            assert w._editor_tab_factory.open_file_in_editor(str(ui_path))
            pump(200)
            assert w.findChild(QWidget, "formBuilder.canvas") is not None
            if WITH_SHOTS:
                shot = OUT_DIR / "gate_exp_form_builder.png"
                w.grab().save(str(shot))
                result["screenshots"].append(shot.name)

            (proj_dir / "run_app.py").write_text(
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "from PySide6.QtCore import QEventLoop, QTimer\n"
                "from PySide6.QtWidgets import QApplication, QMessageBox, QWidget\n"
                "HERE = Path(__file__).resolve().parent\n"
                "sys.path.insert(0, str(HERE))\n"
                "import cbcs_connections as conns\n"
                "from forms import ui_invoice\n"
                "app = QApplication([])\n"
                "conns._CBCS_PROJECT_ROOT = str(HERE)\n"
                "QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)\n"
                "QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Discard)\n"
                "cls = next(getattr(ui_invoice, n) for n in dir(ui_invoice) if n.startswith('Ui_'))\n"
                "win = QWidget(); ui = cls(); ui.setupUi(win); win.resize(840, 560); win.show()\n"
                "loop = QEventLoop(); QTimer.singleShot(200, loop.quit); loop.exec()\n"
                "m = ui.invoice_linesView.model()\n"
                "rep = {'rows': m.rowCount(), 'row0_height': ui.invoice_linesView.rowHeight(0), 'inv': ui.invoice_no.text()}\n"
                "Path(os.environ['CBCS_GATE_APP_REP']).write_text(json.dumps(rep), encoding='utf-8')\n"
                "conns.close_all(); os._exit(0)\n",
                encoding="utf-8",
            )
            pkg_out = work / "gen_pkg"
            pkg_out.mkdir(exist_ok=True)
            pres = package_project(project_root=str(proj_dir), project_name="GateInvoice", entry_file="run_app.py", output_dir=str(pkg_out))
            issues = [getattr(i, "issue_id", str(i)) for i in getattr(getattr(pres.validation, "issue_report", None), "issues", ())] if pres.validation else []
            assert pres.success, f"package_project failed: {pres.error} issues={issues}"
            p_main = next(Path(pres.artifact_root).rglob("run_app.py"))
            rep_path = work / "gen_app_rep.json"
            env = dict(os.environ, DISPLAY=":0", CBCS_GATE_APP_REP=str(rep_path), CBCS_GATE_MAIN=str(p_main))
            proc = subprocess.run(
                ["/opt/freecad/AppRun", "-c", "import os,runpy;runpy.run_path(os.environ['CBCS_GATE_MAIN'],run_name='__main__')"],
                cwd=str(p_main.parent),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert proc.returncode == 0 and rep_path.is_file(), f"standalone rc={proc.returncode} err={proc.stderr}"
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            assert rep["inv"] == "G-001" and rep["rows"] == 2 and rep["row0_height"] > 0, f"bad standalone state: {rep}"
            return rep

        check("form_builder_and_generated_app", chk_exp_form_builder_and_generated_app)
    else:
        result["checks"].append({
            "id": "form_builder_and_generated_app",
            "status": "not_applicable",
            "elapsed_ms": 0.0,
            "detail": {"reason": "Form Builder requires PySide6 (FreeCAD 1.1+); intentionally disabled on ChoreBoy V6.5 PySide2"},
        })

    if "window" in ctx:
        try:
            if TARGET == "exp":
                from app.features.form_builder.qtside.preview.pool import PreviewPool
                PreviewPool.reset_shared()
        except Exception:
            pass
        try:
            ctx["window"].close()
            pump(100)
        except Exception:
            pass

    result["provenance"]["load_end"] = _guest_load()
    (OUT_DIR / f"guest_gate_{TARGET}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(install_dir, ignore_errors=True)
    failed = [c for c in result["checks"] if c["status"] == "fail"]
    print(f"GUEST_GATE_{TARGET.upper()} total={len(result['checks'])} failed={len(failed)}", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    rc = 1
    try:
        rc = main()
    except Exception:
        traceback.print_exc()
        rc = 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)
'''


def _speed_status(report: Dict[str, Any]) -> Tuple[str, str]:
    """Speed rows over their caps are `budget`; unmeasured rows are `unverified`."""
    return vo.classify_speed(report)


def _overall(counts: Dict[str, int]) -> str:
    for status in _OVERALL_ORDER:
        if counts.get(status, 0) > 0:
            return status
    if counts.get("pass", 0) == 0:
        return "unverified"
    return "pass"


def _run_remote_target_gate(
    *,
    target: str,
    env_id: Optional[str],
    cli: Optional[Path],
    host: str,
    zip_path: Optional[Path],
    output_dir: Path,
    with_screenshots: bool,
    with_speed: bool,
) -> List[GateOutcome]:
    gate_prefix = "target.%s" % target
    if not env_id:
        return [
            GateOutcome(
                gate_prefix,
                "target",
                target,
                "blocked",
                0.0,
                "no --%s-env cbfarm lease supplied; target was not exercised" % target,
            )
        ]
    if cli is None:
        return [
            GateOutcome(
                gate_prefix,
                "target",
                target,
                "blocked",
                0.0,
                "cbfarm-mcp-call not found; set CBCS_CBFARM_MCP_CALL or --cbfarm-cli",
            )
        ]
    if zip_path is None or not zip_path.is_file():
        return [
            GateOutcome(
                gate_prefix,
                "target",
                target,
                "blocked",
                0.0,
                "no package zip available; pass --build-package or --package-zip",
            )
        ]

    t0 = time.perf_counter()
    outcomes: List[GateOutcome] = []
    with tempfile.TemporaryDirectory(prefix="cbcs_gate_") as tmp:
        script_path = Path(tmp) / "guest_gate.py"
        script_path.write_text(_GUEST_GATE_SCRIPT, encoding="utf-8")
        try:
            _cbfarm_push(cli, host, env_id, [script_path], "cbcs_prod_gate")
            _cbfarm_push(cli, host, env_id, [zip_path], "cbcs_prod_gate_zip")
        except Exception as exc:
            return [GateOutcome(gate_prefix, "target", target, "blocked", round(time.perf_counter() - t0, 2), str(exc))]

        remote_zip = "/mnt/cbprobe/incoming/cbcs_prod_gate_zip/%s" % zip_path.name
        shots_flag = "1" if with_screenshots else "0"
        cmd = (
            "set -e\n"
            "rm -rf /tmp/cbcs_gate_pkg /tmp/cbcs_gate_out /mnt/cbprobe/prod_gate_pull\n"
            "mkdir -p /tmp/cbcs_gate_pkg /tmp/cbcs_gate_out /mnt/cbprobe/prod_gate_pull\n"
            "unzip -P rsd -oq '%s' -d /tmp/cbcs_gate_pkg\n"
            "echo GUEST_LOAD_START=$(awk '{print $1\",\"$2\",\"$3}' /proc/loadavg 2>/dev/null || echo '')\n"
            "set +e\n"
            "CBCS_GATE_TARGET='%s' CBCS_GATE_PKG_ROOT=/tmp/cbcs_gate_pkg CBCS_GATE_OUT_DIR=/tmp/cbcs_gate_out CBCS_GATE_SHOTS='%s' "
            "DISPLAY=:0 /opt/freecad/AppRun -c \"import runpy; runpy.run_path('/mnt/cbprobe/incoming/cbcs_prod_gate/guest_gate.py', run_name='__main__')\" </dev/null\n"
            "RC=$?\n"
            "set -e\n"
            "echo GUEST_LOAD_END=$(awk '{print $1\",\"$2\",\"$3}' /proc/loadavg 2>/dev/null || echo '')\n"
            "cp -f /tmp/cbcs_gate_out/* /mnt/cbprobe/prod_gate_pull/ 2>/dev/null || true\n"
            "rm -rf /tmp/cbcs_gate_pkg /tmp/cbcs_gate_out\n"
            "echo GATE_RC=$RC\n"
        ) % (remote_zip, target, shots_flag)
        run_res = _cbfarm_sh(cli, host, env_id, cmd, timeout_s=180)
        report_local = output_dir / ("guest_gate_%s.json" % target)
        try:
            _cbfarm_pull(cli, host, env_id, "prod_gate_pull/guest_gate_%s.json" % target, report_local)
        except Exception as exc:
            return [
                GateOutcome(
                    gate_prefix,
                    "target",
                    target,
                    "fail",
                    round(time.perf_counter() - t0, 2),
                    "guest gate did not produce report: %s" % exc,
                    {"stdout": run_res.stdout[-800:], "stderr": run_res.stderr[-500:]},
                )
            ]
        guest = json.loads(report_local.read_text(encoding="utf-8"))
        for key, tag in (("load_start", "GUEST_LOAD_START="), ("load_end", "GUEST_LOAD_END=")):
            m_load = re.search(r"%s([0-9.,]+)" % re.escape(tag), run_res.stdout)
            if m_load:
                try:
                    guest.setdefault("provenance", {})[key] = [round(float(x), 2) for x in m_load.group(1).split(",") if x]
                except ValueError:
                    pass
        report_local.write_text(json.dumps(guest, indent=2) + "\n", encoding="utf-8")
        pulled_shots: List[str] = []
        for sname in guest.get("screenshots", []):
            try:
                shot_dst = _cbfarm_pull(cli, host, env_id, "prod_gate_pull/%s" % sname, output_dir / "shots" / sname)
                pulled_shots.append(str(shot_dst))
            except Exception:
                pass
        for item in guest.get("checks", []):
            outcomes.append(
                GateOutcome(
                    gate_id="%s.%s" % (gate_prefix, item["id"]),
                    category="target",
                    target=target,
                    status=str(item["status"]),
                    elapsed_s=round(float(item.get("elapsed_ms", 0.0)) / 1000.0, 2),
                    summary=str(item.get("error") or "verified" if item["status"] not in ("unsupported", "not_applicable") else item.get("detail", {}).get("reason", item["status"])),
                    details={"provenance": guest.get("provenance", {}), "detail": item.get("detail", {})},
                    screenshots=pulled_shots if item["id"] in ("ide_e2e_smoke", "form_builder_and_generated_app") else [],
                )
            )

        if with_speed and target == "exp":
            t_sp = time.perf_counter()
            speed_tar = Path(tmp) / "cbcs_speed_src.tar.gz"
            tar_env = dict(os.environ, COPYFILE_DISABLE="1")
            subprocess.run(
                [
                    "tar",
                    "--exclude=__pycache__",
                    "--exclude=*.pyc",
                    "--exclude=.DS_Store",
                    "-czf",
                    str(speed_tar),
                    "app",
                    "tools/form_builder_speed.py",
                    "run_editor.py",
                    "run_form_preview.py",
                    "run_schema_helper.py",
                    "tests/form_builder",
                    "tests/support",
                    "tests/unit",
                    "testing",
                    "pyproject.toml",
                ],
                cwd=str(REPO_ROOT),
                env=tar_env,
                check=True,
                capture_output=True,
            )
            _cbfarm_push(cli, host, env_id, [speed_tar], "cbcs_prod_gate_speed")
            sp_cmd = (
                "set -e\n"
                "rm -rf /tmp/cbcs_gate_speed /tmp/cbcs_gate_speed_pkg\n"
                "mkdir -p /tmp/cbcs_gate_speed /tmp/cbcs_gate_speed_pkg /mnt/cbprobe/prod_gate_pull\n"
                "tar -xzf /mnt/cbprobe/incoming/cbcs_prod_gate_speed/cbcs_speed_src.tar.gz -C /tmp/cbcs_gate_speed\n"
                "unzip -P rsd -oq '%s' -d /tmp/cbcs_gate_speed_pkg\n"
                "VDIR=$(find /tmp/cbcs_gate_speed_pkg -type d -path '*/payload/vendor' | head -n 1)\n"
                "echo SPEED_LOAD_START=$(awk '{print $1\",\"$2\",\"$3}' /proc/loadavg 2>/dev/null || echo '')\n"
                "QT_QPA_PLATFORM=offscreen CBCS_SPEED_VDIR=\"$VDIR\" /opt/freecad/AppRun -c "
                "\"import os, sys, runpy; sys.path.insert(0, '/tmp/cbcs_gate_speed'); "
                "vd=os.environ.get('CBCS_SPEED_VDIR',''); vd and sys.path.append(vd); "
                "sys.argv=['form_builder_speed.py','--profile','choreboy','--samples','5','--warmup','1','--json','/mnt/cbprobe/prod_gate_pull/speed_exp.json']; "
                "runpy.run_path('/tmp/cbcs_gate_speed/tools/form_builder_speed.py', run_name='__main__')\" </dev/null\n"
                "echo SPEED_LOAD_END=$(awk '{print $1\",\"$2\",\"$3}' /proc/loadavg 2>/dev/null || echo '')\n"
                "rm -rf /tmp/cbcs_gate_speed /tmp/cbcs_gate_speed_pkg\n"
            ) % remote_zip
            sp_res = _cbfarm_sh(cli, host, env_id, sp_cmd, timeout_s=360)
            if sp_res.returncode == 0:
                sp_local = output_dir / "speed_exp.json"
                _cbfarm_pull(cli, host, env_id, "prod_gate_pull/speed_exp.json", sp_local)
                sp_data = json.loads(sp_local.read_text(encoding="utf-8"))
                load_s = re.search(r"SPEED_LOAD_START=([0-9.,]+)", sp_res.stdout)
                load_e = re.search(r"SPEED_LOAD_END=([0-9.,]+)", sp_res.stdout)
                outcomes.append(
                    GateOutcome(
                        "target.exp.form_builder_speed",
                        "performance",
                        "exp",
                        _speed_status(sp_data)[0],
                        round(time.perf_counter() - t_sp, 2),
                        "%d rows: %s" % (len(sp_data.get("rows", [])), _speed_status(sp_data)[1]),
                        {
                            "json_path": str(sp_local),
                            "load_start": load_s.group(1) if load_s else sp_data.get("load_start"),
                            "load_end": load_e.group(1) if load_e else sp_data.get("load_end"),
                        },
                    )
                )
            else:
                outcomes.append(
                    GateOutcome(
                        "target.exp.form_builder_speed",
                        "performance",
                        "exp",
                        "fail",
                        round(time.perf_counter() - t_sp, 2),
                        "speed harness did not complete",
                        {"stdout": sp_res.stdout[-500:], "stderr": sp_res.stderr[-500:]},
                    )
                )
    return outcomes


def _format_markdown(report: Dict[str, Any]) -> str:
    prov = report["provenance"]
    lines = [
        "# ChoreBoy Code Studio — Production Validation Gate Report",
        "",
        "- Timestamp (UTC): `%s`" % prov["timestamp_utc"],
        "- Git: `%s` (`%s`, dirty=`%s`)" % (prov["git"]["head"], prov["git"]["branch"], prov["git"]["dirty"]),
        "- Host: `%s` (Python `%s`, %d CPUs, load `%s` -> `%s`)"
        % (prov["host_os"], prov["host_python"], prov["host_cpus"], prov["host_load_start"], prov["host_load_end"]),
        "",
        "| Gate | Target | Status | Time (s) | Summary |",
        "| :--- | :--- | :--- | ---: | :--- |",
    ]
    for g in report["gates"]:
        lines.append("| `%s` | `%s` | **%s** | %.2f | %s |" % (g["gate_id"], g["target"], g["status"], g["elapsed_s"], g["summary"]))
    counts = report["summary"]["counts"]
    lines.extend([
        "",
        "**Summary:** %s (overall=%s)"
        % (
            ", ".join("%s=%d" % (key, counts[key]) for key in sorted(counts) if counts[key]) or "no gates ran",
            report["summary"]["overall"],
        ),
        "",
    ])
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-gates", action="store_true", help="Run dune, syntax-py39, and pyright locally.")
    parser.add_argument("--build-package", action="store_true", help="Build a reproducible cp39 ChoreBoy package via package.py.")
    parser.add_argument("--package-zip", type=Path, help="Use an existing package zip instead of building.")
    parser.add_argument("--version-tag", default="0.4.14-gate", help="Version string when building via --build-package.")
    parser.add_argument("--solo-env", help="Active cbfarm solo (ChoreBoy V6.5) lease id.")
    parser.add_argument("--exp-env", help="Active cbfarm exp (ChoreBoy FreeCAD 1.1.1) lease id.")
    parser.add_argument("--cbfarm-host", default="aws-1", help="cbfarm host name (default: aws-1).")
    parser.add_argument("--cbfarm-cli", help="Explicit path to cbfarm-mcp-call.")
    parser.add_argument("--with-screenshots", action="store_true", help="Capture and pull X11 screenshots from VM targets.")
    parser.add_argument("--with-speed", action="store_true", help="Also run Form Builder choreboy speed harness on exp.")
    parser.add_argument("--strict-blocked", action="store_true", help="Return non-zero if any gate is blocked.")
    parser.add_argument("--output-dir", type=Path, default=Path(tempfile.gettempdir()) / "cbcs_production_validation")
    parser.add_argument("--json", type=Path, help="Optional explicit JSON report output path.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    load_start = _host_load()
    outcomes: List[GateOutcome] = []

    if args.local_gates:
        outcomes.append(_run_local_cmd("local.dune", [sys.executable, "-m", "tools.dune.check"]))
        outcomes.append(_run_local_cmd("local.syntax_py39", [sys.executable, "testing/run_form_builder_checks.py", "--only", "syntax-py39"]))
        outcomes.append(_run_local_cmd("local.pyright", [sys.executable, "testing/run_form_builder_checks.py", "--only", "pyright"]))

    zip_path: Optional[Path] = args.package_zip
    if args.build_package:
        built, build_outcome = _build_package(args.output_dir, args.version_tag)
        outcomes.append(build_outcome)
        if built is not None:
            zip_path = built
    if zip_path is not None:
        outcomes.append(_verify_package_zip(zip_path))

    cli = _find_cbfarm_cli(args.cbfarm_cli)
    outcomes.extend(
        _run_remote_target_gate(
            target="solo",
            env_id=args.solo_env,
            cli=cli,
            host=args.cbfarm_host,
            zip_path=zip_path,
            output_dir=args.output_dir,
            with_screenshots=args.with_screenshots,
            with_speed=False,
        )
    )
    outcomes.extend(
        _run_remote_target_gate(
            target="exp",
            env_id=args.exp_env,
            cli=cli,
            host=args.cbfarm_host,
            zip_path=zip_path,
            output_dir=args.output_dir,
            with_screenshots=args.with_screenshots,
            with_speed=args.with_speed,
        )
    )

    counts = {"pass": 0, "fail": 0, "blocked": 0, "unsupported": 0}
    for g in outcomes:
        counts[g.status] = counts.get(g.status, 0) + 1
    overall = _overall(counts)

    report = {
        "provenance": {
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "git": _git_provenance(),
            "host_os": platform.platform(),
            "host_python": sys.version.split()[0],
            "host_cpus": os.cpu_count() or 1,
            "host_load_start": load_start,
            "host_load_end": _host_load(),
        },
        "summary": {"overall": overall, "counts": counts},
        "gates": [asdict(g) for g in outcomes],
    }

    json_path = args.json or (args.output_dir / "production_validation_report.json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_text = _format_markdown(report)
    (args.output_dir / "production_validation_report.md").write_text(md_text, encoding="utf-8")
    sys.stdout.write(md_text)
    hard = ("fail", "timeout", "crash", "missing", "budget")
    if any(counts.get(key, 0) > 0 for key in hard):
        return 1
    if args.strict_blocked and counts["blocked"] > 0:
        return 2
    # Anything short of a verified pass is not a green gate for a caller that checks the exit code.
    return 0 if overall == "pass" else 3


if __name__ == "__main__":
    raise SystemExit(main())
