"""The fontconfig cache redirect only fires under AppRun and fails open."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.bootstrap import fontconfig_cache as fc

pytestmark = pytest.mark.unit


def _system_conf(tmp_path: Path) -> str:
    path = tmp_path / "system-fonts.conf"
    path.write_text("<fontconfig/>\n", encoding="utf-8")
    return str(path)


def test_activates_under_apprun_default_and_is_idempotent(tmp_path: Path) -> None:
    home = str(tmp_path / "home")
    system = _system_conf(tmp_path)
    env = {fc.ENV_VAR: fc.APPRUN_FONTCONFIG_FILE}
    assert fc.activate(env, home=home, platform="linux", system_conf=system) == "active"
    conf = Path(env[fc.ENV_VAR])
    assert conf == Path(fc.cache_dir(home)) / fc.CONF_NAME
    text = conf.read_text(encoding="utf-8")
    assert "<cachedir>%s</cachedir>" % fc.cache_dir(home) in text and system in text
    stamp = conf.stat().st_mtime_ns
    env2 = {fc.ENV_VAR: fc.APPRUN_FONTCONFIG_FILE}
    assert fc.activate(env2, home=home, platform="linux", system_conf=system) == "active"
    assert conf.stat().st_mtime_ns == stamp  # unchanged content is not rewritten
    assert [p.name for p in conf.parent.iterdir()] == [fc.CONF_NAME]  # no temp file left


@pytest.mark.parametrize(
    "env,platform,expected",
    [
        ({fc.ENV_VAR: "/home/me/my-fonts.conf"}, "linux", "user-override"),
        ({}, "linux", "not-apprun"),
        ({fc.ENV_VAR: fc.APPRUN_FONTCONFIG_FILE}, "darwin", "inert-platform"),
    ],
)
def test_leaves_environment_alone(tmp_path: Path, env: dict, platform: str, expected: str) -> None:
    before = dict(env)
    assert fc.activate(env, home=str(tmp_path), platform=platform, system_conf=_system_conf(tmp_path)) == expected
    assert env == before
    assert not (tmp_path / ".cache").exists()


def test_fails_open_without_system_conf_or_writable_dir(tmp_path: Path) -> None:
    env = {fc.ENV_VAR: fc.APPRUN_FONTCONFIG_FILE}
    assert fc.activate(env, home=str(tmp_path), platform="linux", system_conf=str(tmp_path / "missing")) == "no-system-conf"
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where .cache must be\n", encoding="utf-8")
    assert fc.activate(env, home=str(blocker), platform="linux", system_conf=_system_conf(tmp_path)) == "dir-unwritable"
    if os.geteuid() != 0:
        home = tmp_path / "ro"
        directory = Path(fc.cache_dir(str(home)))
        directory.mkdir(parents=True)
        directory.chmod(0o500)
        try:
            assert fc.activate(env, home=str(home), platform="linux", system_conf=_system_conf(tmp_path)) == "dir-unwritable"
        finally:
            directory.chmod(0o700)
    assert env == {fc.ENV_VAR: fc.APPRUN_FONTCONFIG_FILE}
