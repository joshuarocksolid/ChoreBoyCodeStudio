"""Discover importable top-level modules from the target runtime via subprocess probe."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.bootstrap.paths import PathInput, ensure_directory, global_cache_dir
from app.core import constants

RUNTIME_MODULES_CACHE_FILENAME = "runtime_modules.json"
PROBE_TIMEOUT_SECONDS = 30
_PROBE_STDOUT_PREVIEW_CHARS = 240

PROBE_SCRIPT = (
    "import sys, json, pkgutil;"
    "mods = set(sys.builtin_module_names);"
    "[mods.add(name) for _, name, _ in pkgutil.iter_modules()];"
    "print(json.dumps(sorted(mods)))"
)


def _normalize_module_payload(payload: Any) -> frozenset[str] | None:
    """Validate probe payload shape and normalize to a module-name set."""
    if not isinstance(payload, list):
        return None
    normalized: set[str] = set()
    for item in payload:
        if not isinstance(item, str):
            return None
        name = item.strip()
        if not name:
            continue
        normalized.add(name)
    return frozenset(normalized)


def _extract_module_list_from_stdout(stdout: str) -> frozenset[str] | None:
    """Parse module JSON from possibly noisy probe stdout."""
    if not stdout:
        return None
    candidates: list[str] = []
    stripped = stdout.strip()
    if stripped:
        candidates.append(stripped)
    for line in stdout.splitlines():
        candidate = line.strip()
        if candidate:
            candidates.append(candidate)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        normalized = _normalize_module_payload(parsed)
        if normalized is not None:
            return normalized

    decoder = json.JSONDecoder()
    for index, char in enumerate(stdout):
        if char != "[":
            continue
        try:
            parsed, _ = decoder.raw_decode(stdout[index:])
        except json.JSONDecodeError:
            continue
        normalized = _normalize_module_payload(parsed)
        if normalized is not None:
            return normalized
    return None


def _stdout_preview(stdout: str) -> str:
    """Return compact preview for probe parse failures."""
    if not stdout:
        return "<empty>"
    compact = " | ".join(line.strip() for line in stdout.splitlines() if line.strip())
    if not compact:
        return "<whitespace>"
    if len(compact) <= _PROBE_STDOUT_PREVIEW_CHARS:
        return compact
    return f"{compact[:_PROBE_STDOUT_PREVIEW_CHARS]}..."


@dataclass(frozen=True)
class RuntimeModuleProbeResult:
    """Structured result from probing runtime for importable modules."""

    modules: frozenset[str]
    runtime_path: str
    python_version: str
    probed_at: str
    success: bool
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime_path": self.runtime_path,
            "python_version": self.python_version,
            "probed_at": self.probed_at,
            "modules": sorted(self.modules),
        }


def probe_runtime_modules(runtime_path: str) -> RuntimeModuleProbeResult:
    """Run a subprocess under *runtime_path* to enumerate importable modules."""
    now = datetime.now(timezone.utc).isoformat()

    version_script = "import sys; print('{}.{}.{}'.format(*sys.version_info[:3]))"
    try:
        version_proc = subprocess.run(
            [runtime_path, "-c", version_script],
            capture_output=True,
            encoding="utf-8", errors="replace",
            check=False,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
        python_version = version_proc.stdout.strip() if version_proc.returncode == 0 else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        python_version = "unknown"

    try:
        completed = subprocess.run(
            [runtime_path, "-c", PROBE_SCRIPT],
            capture_output=True,
            encoding="utf-8", errors="replace",
            check=False,
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return RuntimeModuleProbeResult(
            modules=frozenset(),
            runtime_path=runtime_path,
            python_version=python_version,
            probed_at=now,
            success=False,
            error_message=f"Probe timed out after {PROBE_TIMEOUT_SECONDS}s",
        )
    except OSError as exc:
        return RuntimeModuleProbeResult(
            modules=frozenset(),
            runtime_path=runtime_path,
            python_version=python_version,
            probed_at=now,
            success=False,
            error_message=f"Failed to launch probe: {exc}",
        )

    if completed.returncode != 0:
        stderr = (completed.stderr or "").strip()
        return RuntimeModuleProbeResult(
            modules=frozenset(),
            runtime_path=runtime_path,
            python_version=python_version,
            probed_at=now,
            success=False,
            error_message=f"Probe exited with code {completed.returncode}: {stderr}",
        )

    module_set = _extract_module_list_from_stdout(completed.stdout)
    if module_set is None:
        return RuntimeModuleProbeResult(
            modules=frozenset(),
            runtime_path=runtime_path,
            python_version=python_version,
            probed_at=now,
            success=False,
            error_message=f"Failed to parse probe output as module list. stdout={_stdout_preview(completed.stdout)}",
        )

    return RuntimeModuleProbeResult(
        modules=module_set,
        runtime_path=runtime_path,
        python_version=python_version,
        probed_at=now,
        success=True,
    )


def _cache_path(state_root: Optional[PathInput] = None) -> Path:
    return global_cache_dir(state_root) / RUNTIME_MODULES_CACHE_FILENAME


def save_runtime_modules_cache(
    result: RuntimeModuleProbeResult,
    state_root: Optional[PathInput] = None,
) -> Path:
    """Persist probe result to the global cache directory.  Returns cache path."""
    path = _cache_path(state_root)
    ensure_directory(path.parent)
    path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    return path


def load_cached_runtime_modules(
    state_root: Optional[PathInput] = None,
    *,
    expected_runtime_path: str | None = None,
) -> frozenset[str] | None:
    """Load cached module set from disk.  Returns *None* when cache is missing or corrupt."""
    path = _cache_path(state_root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if expected_runtime_path is not None:
            cached_runtime = str(data.get("runtime_path", ""))
            if cached_runtime != expected_runtime_path:
                return None
        return frozenset(data["modules"])
    except (json.JSONDecodeError, KeyError, TypeError, OSError):
        return None


def resolve_probe_runtime_path() -> str:
    """Pick the runtime executable to probe: AppRun if present, else sys.executable."""
    default_runtime = Path(constants.APP_RUN_PATH)
    if default_runtime.exists():
        return str(default_runtime.resolve())
    return sys.executable


def probe_and_cache_runtime_modules(
    runtime_path: str | None = None,
    state_root: Optional[PathInput] = None,
) -> frozenset[str]:
    """Probe the runtime, cache the result, and return the module set.

    Falls back to cached data or an empty set on failure.
    """
    effective_runtime = runtime_path or resolve_probe_runtime_path()
    result = probe_runtime_modules(effective_runtime)
    if result.success:
        save_runtime_modules_cache(result, state_root)
        return result.modules
    cached = load_cached_runtime_modules(state_root, expected_runtime_path=effective_runtime)
    if cached is not None:
        return cached
    return result.modules
