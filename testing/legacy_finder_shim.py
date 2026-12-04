"""AppRun ``-c`` payload prefix shared by run_tests.py and run_form_builder_checks.py.

FreeCAD 1.0 installs a meta-path finder (``FemMigrateApp``) without
``find_spec``. Pytest's importlib mode calls ``find_spec`` directly, so
importing a conftest fails with "object has no attribute 'find_spec'" before
any test is collected. This gives those finders the legacy ``find_module``
wrapper. The text is a payload fragment, not code run in this process.
"""
from __future__ import annotations

SHIM_SOURCE = (
    "import importlib.util as _iu, os, sys\n"
    "def _legacy_find_spec(finder, name, path=None, target=None):\n"
    " loader=finder.find_module(name, path)\n"
    " return None if loader is None else _iu.spec_from_loader(name, loader)\n"
    "for _finder in list(sys.meta_path):\n"
    " if not hasattr(_finder, 'find_spec'):\n"
    "  _finder.find_spec=_legacy_find_spec.__get__(_finder)\n"
)
