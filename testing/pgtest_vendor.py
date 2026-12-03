"""Put the test-only PostgreSQL driver tree on the path without shadowing the runtime.

``vendor_pgtest`` carries psycopg 3.3.4 (``Requires-Python >=3.10``), pg8000 and
their dependencies. The 3.9 AppRun ships its own psycopg 3.2.13. Ahead of
site-packages, the vendored copy would hide that working driver and fail to
import. This module runs inside the test interpreter (``run_tests.py`` and the
form-builder gate payloads call it), so it judges that interpreter, not the
launcher's.
"""

from __future__ import annotations

import importlib.machinery
import os
import re
import sys
import sysconfig
from typing import List, Optional, Tuple


def place_vendor(vendor: str) -> List[str]:
    """Add ``vendor`` to ``sys.path`` and ``PYTHONPATH``. Return the names held back.

    The tree goes first, as before, unless one of its packages declares a
    ``Requires-Python`` this interpreter does not meet while the interpreter
    already has that package. Then the tree goes right after site-packages,
    so the runtime's copy wins and the tree only fills what is missing
    (pg8000 and its dependencies). Child interpreters see the same order
    through ``PYTHONPATH``.
    """

    vendor = os.path.abspath(vendor)
    sys.path[:] = [entry for entry in sys.path if os.path.abspath(entry or ".") != vendor]
    held_back = _held_back(vendor)
    entries = [entry for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep) if entry]
    entries = [entry for entry in entries if os.path.abspath(entry) != vendor]
    if not held_back:
        sys.path.insert(0, vendor)
        os.environ["PYTHONPATH"] = os.pathsep.join([vendor] + entries)
        return []
    site = sysconfig.get_paths()["purelib"]
    position = len(sys.path)
    for index, entry in enumerate(sys.path):
        if os.path.abspath(entry or ".") == os.path.abspath(site):
            position = index + 1
            break
    sys.path.insert(position, vendor)
    os.environ["PYTHONPATH"] = os.pathsep.join(entries + [site, vendor])
    return held_back


def _held_back(vendor: str) -> List[str]:
    others = [entry for entry in sys.path if os.path.abspath(entry or ".") != vendor]
    names: List[str] = []
    for requires, tops in _dists(vendor):
        needed = _minimum(requires)
        if needed is None or sys.version_info[:2] >= needed:
            continue
        for name in tops:
            if importlib.machinery.PathFinder.find_spec(name, others) is not None:
                names.append(name)
    return sorted(set(names))


def _dists(vendor: str) -> List[Tuple[str, List[str]]]:
    found: List[Tuple[str, List[str]]] = []
    try:
        listing = sorted(os.listdir(vendor))
    except OSError:
        return found
    for entry in listing:
        if not entry.endswith(".dist-info"):
            continue
        folder = os.path.join(vendor, entry)
        requires = ""
        try:
            with open(os.path.join(folder, "METADATA"), encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("Requires-Python:"):
                        requires = line.split(":", 1)[1].strip()
                        break
                    if not line.strip():
                        break
        except OSError:
            continue
        found.append((requires, _top_level(folder)))
    return found


def _top_level(folder: str) -> List[str]:
    names = set()
    try:
        with open(os.path.join(folder, "RECORD"), encoding="utf-8") as handle:
            for line in handle:
                path = line.split(",", 1)[0]
                head = path.split("/", 1)[0]
                if not head or head.endswith(".dist-info") or head in ("..", "__pycache__", "bin"):
                    continue
                names.add(head[:-3] if head.endswith(".py") else head)
    except OSError:
        pass
    return sorted(names)


def _minimum(requires: str) -> Optional[Tuple[int, int]]:
    found = re.fullmatch(r">=\s*(\d+)\.(\d+)(?:\.\d+)?", requires.strip())
    if found is None:
        return None
    return int(found.group(1)), int(found.group(2))
