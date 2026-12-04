"""Open a FormSession the way the editor tab will."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping, Optional, Sequence, Tuple

from testing.legacy_finder_shim import SHIM_SOURCE
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.qtside.realize import Realizer


def open_session(text: str, path: str = "/tmp/cbcs-form.ui") -> FormSession:
    scope = FormScope(kind="external", ui_path=path)
    return FormSession.open(text, path=path, scope=scope)


def realize(text: str, path: str = "/tmp/cbcs-form.ui") -> Tuple[FormSession, Realizer]:
    session = open_session(text, path)
    realizer = Realizer(session)
    realizer.build()
    return session, realizer


@contextmanager
def opened(text: str, path: str = "/tmp/cbcs-form.ui") -> Iterator[Tuple[FormSession, Realizer]]:
    session, realizer = realize(text, path)
    try:
        yield session, realizer
    finally:
        realizer.dispose()
        session.dispose()


def run_module(
    module: str,
    args: Sequence[str],
    extra_env: Optional[Mapping[str, str]] = None,
) -> "subprocess.CompletedProcess[str]":
    """Run ``module`` under this interpreter.

    FreeCAD AppRun rejects ``-m``. A short ``-c`` payload plus ``runpy`` works
    there and on a normal Python. Arguments travel in the environment so the
    payload stays under AppRun's slash-free limit.
    """
    repo = Path(__file__).resolve().parents[3]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(repo), *sys.path])
    env["CBCS_FB_PYTHONPATH"] = env["PYTHONPATH"]
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["CBCS_FB_MODULE"] = module
    env["CBCS_FB_MODULE_ARGS"] = json.dumps(list(args))
    if extra_env:
        env.update(extra_env)
    env["CBCS_FB_BOOT"] = (
        "import json, os, runpy, sys\n"
        "for p in reversed(os.environ.get('CBCS_FB_PYTHONPATH', '').split(os.pathsep)):\n"
        "    if p and p not in sys.path:\n"
        "        sys.path.insert(0, p)\n"
        "sys.argv = [os.environ['CBCS_FB_MODULE']] + json.loads(os.environ['CBCS_FB_MODULE_ARGS'])\n"
        "runpy.run_module(os.environ['CBCS_FB_MODULE'], run_name='__main__')\n"
    )
    payload = "import os;exec(os.environ['CBCS_FB_BOOT'])"
    return subprocess.run(
        [sys.executable, "-c", payload],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
    )


def form(opening: str, inner: str, tail: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ui version="4.0">\n <class>Form</class>\n <widget %s>\n%s\n </widget>\n%s\n</ui>\n'
        % (opening, inner, tail)
    )


def pytest_child_command(env: "dict[str, str]", args: Sequence[str]) -> "list[str]":
    """Command that runs pytest in a child of this interpreter.

    ``python -s -m pytest`` is not usable here: FreeCAD's ``freecadcmd`` (the
    macOS AppRun interpreter) parses ``-m`` and ``-s`` as its own options and
    prints its usage. A ``-c`` payload works on every runtime. The arguments
    travel in ``env`` (mutated), and ``PYTHONNOUSERSITE`` stands in for ``-s``.
    The payload leaves through ``os._exit`` after flushing, because
    ``sys.exit`` on that interpreter can abort during teardown while Qt state
    is alive (the same reason the gate payload uses ``os._exit``).
    """
    env["CBCS_FB_PYTEST_ARGS"] = json.dumps(list(args))
    env.setdefault("PYTHONNOUSERSITE", "1")
    # -m also put the working directory on sys.path; -c does not.
    payload = SHIM_SOURCE + (
        "sys.path.insert(0,os.getcwd())\n"
        "import json,pytest\n"
        "rc=pytest.main(json.loads(os.environ['CBCS_FB_PYTEST_ARGS']))\n"
        "sys.stdout.flush();sys.stderr.flush();os._exit(int(rc))\n"
    )
    return [sys.executable, "-c", payload]
