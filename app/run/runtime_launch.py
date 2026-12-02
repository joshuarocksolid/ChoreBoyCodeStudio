"""Shared FreeCAD/AppRun launch helpers used by editor-side supervisors."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Mapping

from app.bootstrap.qt_binding_choice import ENV_VAR as QT_API_ENV_VAR, loaded_binding_env_value
from app.core import constants
from app.packaging.launcher_bootstrap import apprun_safe_python

_APPRUN_ENV_KEYS_TO_DROP = ("VIRTUAL_ENV", "VIRTUAL_ENV_PROMPT")
_FREECAD_EXECUTABLE_NAMES = {"AppRun", "freecad", "FreeCAD"}


def permission_denied_for_apprun(exc: BaseException) -> bool:
    """True when launching AppRun failed with PermissionError.

    Process start wraps the OS error. Walk the cause chain and the message
    so a wrapped ``PermissionError`` still matches.
    """
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        filename = str(getattr(current, "filename", "") or "")
        text = f"{filename}\n{current}"
        if isinstance(current, PermissionError) and ("AppRun" in text or "freecad" in text.lower()):
            return True
        if "AppRun" in text and "Permission" in text:
            return True
        current = current.__cause__
    return False


def is_freecad_runtime_executable(runtime_executable: str) -> bool:
    runtime_path = Path(runtime_executable)
    return runtime_path.name in _FREECAD_EXECUTABLE_NAMES or runtime_path.suffix == ".AppImage"


def resolve_runtime_executable(runtime_executable: str | None) -> str:
    if runtime_executable:
        return str(Path(runtime_executable).expanduser().resolve())
    for env_key in ("CBCS_APPRUN", "FREECAD_APPRUN"):
        configured = os.environ.get(env_key, "").strip()
        if configured:
            candidate = Path(configured).expanduser()
            if candidate.exists():
                return str(candidate.resolve())
    default_runtime = Path(constants.APP_RUN_PATH)
    if default_runtime.exists():
        return str(default_runtime.resolve())
    return sys.executable


def sanitize_apprun_child_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an AppRun child environment without parent virtualenv activation."""
    resolved = dict(os.environ if env is None else env)
    for key in _APPRUN_ENV_KEYS_TO_DROP:
        resolved.pop(key, None)
    if not resolved.get(QT_API_ENV_VAR, "").strip():
        # Keep runner, plugin-host and pytest children on the editor's binding.
        binding = loaded_binding_env_value()
        if binding is not None:
            resolved[QT_API_ENV_VAR] = binding
    return resolved


def build_runpy_bootstrap_payload(
    *,
    script_path: str,
    path_entry: str | None = None,
    path_entries: tuple[str, ...] | None = None,
    argv: list[str] | None = None,
) -> str:
    resolved_script = str(Path(script_path).expanduser().resolve())
    statements: list[str] = ["import runpy, sys;"]
    resolved_entries: list[str] = []
    if path_entries:
        resolved_entries.extend(str(Path(entry).expanduser().resolve()) for entry in path_entries)
    elif path_entry:
        resolved_entries.append(str(Path(path_entry).expanduser().resolve()))
    for resolved_path_entry in reversed(resolved_entries):
        statements.append(
            f"sys.path.insert(0, {resolved_path_entry!r}) if {resolved_path_entry!r} not in sys.path else None;"
        )
    if argv is not None:
        statements.append(f"sys.argv={[str(a) for a in argv]!r};")
    statements.append(f"runpy.run_path({resolved_script!r}, run_name='__main__')")
    return apprun_safe_python("".join(statements))
