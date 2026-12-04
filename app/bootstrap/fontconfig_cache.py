"""Give fontconfig a cache directory it may write on ChoreBoy.

Under AppArmor the freecad profile lets confined processes read, but not write,
``~/.cache/fontconfig`` and ``/var/cache/fontconfig``, and the system caches are
an older format than the bundled fontconfig. So every launch rescanned every font
(about 1.7 s). ``~/.cache/FreeCAD`` is writable. ``AppRun`` pins
``FONTCONFIG_FILE=/etc/fonts/fonts.conf`` for its child, so the override must be
set in this process, before the first QApplication, QFont or QFontDatabase use.

The conf only includes the system conf and adds a cache directory, so fonts and
rules are unchanged. Every failure leaves the environment untouched.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from typing import MutableMapping, Optional
from xml.sax.saxutils import escape

APPRUN_FONTCONFIG_FILE = "/etc/fonts/fonts.conf"
ENV_VAR = "FONTCONFIG_FILE"
CONF_NAME = "fonts.conf"

_LOGGER = logging.getLogger("cbcs.bootstrap.fontconfig")
_logged = False


def cache_dir(home: str) -> str:
    return os.path.join(home, ".cache", "FreeCAD", "fontconfig")


def render_conf(directory: str, system_conf: str = APPRUN_FONTCONFIG_FILE) -> str:
    return (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
        "<fontconfig>\n"
        "  <cachedir>%s</cachedir>\n"
        '  <include ignore_missing="yes">%s</include>\n'
        "</fontconfig>\n" % (escape(directory), escape(system_conf))
    )


def _write_if_changed(path: str, text: str) -> None:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            if handle.read() == text:
                return
    except OSError:
        pass
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=".fonts.conf.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def activate(
    environ: Optional[MutableMapping[str, str]] = None,
    home: Optional[str] = None,
    platform: Optional[str] = None,
    system_conf: str = APPRUN_FONTCONFIG_FILE,
) -> str:
    """Point fontconfig at a writable cache. Returns the outcome name.

    Outcomes: ``active``, ``inert-platform``, ``not-apprun``, ``user-override``,
    ``no-system-conf``, ``dir-unwritable``, ``error``. Only ``active`` changes ``environ``.
    """
    env: MutableMapping[str, str] = os.environ if environ is None else environ
    if not (sys.platform if platform is None else platform).startswith("linux"):
        return "inert-platform"
    try:
        current = env.get(ENV_VAR)
        user_home = home if home is not None else os.path.expanduser("~")
        directory = cache_dir(user_home)
        conf_path = os.path.join(directory, CONF_NAME)
        if current == conf_path:
            return "active"
        if current != APPRUN_FONTCONFIG_FILE:
            # Unset means not under AppRun; anything else is the user's own choice.
            return "not-apprun" if current is None else "user-override"
        if not os.path.isfile(system_conf):
            return "no-system-conf"
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        except OSError:
            return _note("dir-unwritable", directory)
        if not os.access(directory, os.W_OK | os.X_OK):
            return _note("dir-unwritable", directory)
        _write_if_changed(conf_path, render_conf(directory, system_conf))
        env[ENV_VAR] = conf_path
        return "active"
    except Exception as exc:  # fail open: never block startup over fonts
        return _note("error", repr(exc))


def _note(outcome: str, detail: str) -> str:
    global _logged
    if not _logged:
        _logged = True
        _LOGGER.warning("fontconfig cache redirect skipped (%s): %s", outcome, detail)
    return outcome

