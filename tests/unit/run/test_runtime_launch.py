"""Unit tests for shared runtime launch helper functions."""

from __future__ import annotations

from pathlib import Path

import pytest

import app.run.runtime_launch as runtime_launch_module
from app.run.runtime_launch import (
    build_runpy_bootstrap_payload,
    is_freecad_runtime_executable,
    resolve_runtime_executable,
    sanitize_apprun_child_env,
)

pytestmark = pytest.mark.unit


def test_is_freecad_runtime_executable_supports_apprun_and_appimage_names() -> None:
    assert is_freecad_runtime_executable("/opt/freecad/AppRun") is True
    assert is_freecad_runtime_executable("/opt/freecad/usr/bin/freecad") is True
    assert is_freecad_runtime_executable("/tmp/FreeCAD.AppImage") is True
    assert is_freecad_runtime_executable("/usr/bin/python3") is False


def test_build_runpy_bootstrap_payload_includes_path_and_argv() -> None:
    payload = build_runpy_bootstrap_payload(
        script_path="/workspace/run_runner.py",
        path_entry="/workspace",
        argv=["run_runner.py", "--manifest", "/tmp/manifest.json"],
    )

    assert "import runpy, sys;" in payload
    assert "sys.path.insert(0" in payload
    assert "sys.argv=['run_runner.py', '--manifest', '/tmp/manifest.json']" in payload
    assert "runpy.run_path('/workspace/run_runner.py'" in payload


def test_sanitize_apprun_child_env_drops_virtualenv_activation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime_launch_module, "loaded_binding_env_value", lambda: None)
    env = {
        "PATH": "/usr/bin",
        "VIRTUAL_ENV": "/tmp/stale-venv",
        "VIRTUAL_ENV_PROMPT": "(.venv-editor) ",
        "CBCS_APPRUN": "/opt/freecad/AppRun",
    }

    sanitized = sanitize_apprun_child_env(env)

    assert sanitized == {
        "PATH": "/usr/bin",
        "CBCS_APPRUN": "/opt/freecad/AppRun",
    }
    assert env["VIRTUAL_ENV"] == "/tmp/stale-venv"


def test_sanitize_apprun_child_env_pins_children_to_the_loaded_qt_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_launch_module, "loaded_binding_env_value", lambda: "pyside6")

    assert sanitize_apprun_child_env({"PATH": "/usr/bin"})["CBCS_QT_API"] == "pyside6"
    explicit = sanitize_apprun_child_env({"PATH": "/usr/bin", "CBCS_QT_API": "pyside2"})
    assert explicit["CBCS_QT_API"] == "pyside2"


def test_resolve_runtime_executable_prefers_explicit_override(tmp_path: Path) -> None:
    runtime_path = tmp_path / "custom_runtime"
    runtime_path.write_text("", encoding="utf-8")

    resolved = resolve_runtime_executable(str(runtime_path))

    assert resolved == str(runtime_path.resolve())


def test_build_runpy_bootstrap_payload_stringifies_path_objects_in_argv() -> None:
    """PosixPath objects in argv must be converted to plain strings.

    Regression: when a pathlib.Path leaked into the argv list, repr()
    serialized it as ``PosixPath('/...')`` inside the generated -c payload,
    causing ``NameError: name 'PosixPath' is not defined`` at launch.
    """
    manifest_path = Path("/tmp/manifest.json")
    payload = build_runpy_bootstrap_payload(
        script_path="/workspace/run_runner.py",
        argv=["run_runner.py", "--manifest", manifest_path],
    )

    assert "PosixPath" not in payload, (
        "Path objects must not appear as PosixPath(...) in the bootstrap payload"
    )
    assert "'/tmp/manifest.json'" in payload


def test_resolve_runtime_executable_honors_cbcs_apprun_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_apprun = tmp_path / "AppRun"
    custom_apprun.write_text("", encoding="utf-8")
    monkeypatch.setenv("CBCS_APPRUN", str(custom_apprun))
    monkeypatch.setattr(runtime_launch_module.constants, "APP_RUN_PATH", "/tmp/does-not-exist-apprun")

    resolved = resolve_runtime_executable(None)

    assert resolved == str(custom_apprun.resolve())


def test_resolve_runtime_executable_falls_back_to_sys_executable_when_default_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CBCS_APPRUN", raising=False)
    monkeypatch.delenv("FREECAD_APPRUN", raising=False)
    monkeypatch.setattr(runtime_launch_module.constants, "APP_RUN_PATH", "/tmp/does-not-exist-apprun")
    monkeypatch.setattr(runtime_launch_module.sys, "executable", "/usr/bin/custom-python")

    resolved = resolve_runtime_executable(None)

    assert resolved == "/usr/bin/custom-python"
