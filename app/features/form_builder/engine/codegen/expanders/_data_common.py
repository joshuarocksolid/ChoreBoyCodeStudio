"""Shared data-expander helpers: project root lookup, connection dialect resolution, and SQL LIKE escaping."""

from __future__ import annotations

import os
from typing import List, Optional, Tuple

from app.features.form_builder.engine.codegen.literals import py_string
from app.features.form_builder.engine.codegen.logic_hooks import CodegenContext
from app.features.form_builder.engine.ui4.document import UiDocument


def project_root(forms_dir: Optional[str]) -> Optional[str]:
    """Walk up from ``forms_dir`` to find the project root holding ``connections.json``."""
    if not forms_dir:
        return None
    path = forms_dir
    for _step in range(4):
        if os.path.isfile(os.path.join(path, "connections.json")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return forms_dir


def resolve_engine(ctx: CodegenContext, connection: str) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(engine, None)`` or ``(None, fb_code)`` for a project connection name."""
    root = project_root(ctx.forms_dir)
    if root is None:
        return None, "FB301"
    path = os.path.join(root, "connections.json")
    if not os.path.isfile(path):
        return None, "FB301"
    try:
        from app.features.form_builder.engine.data.connections import read_connections

        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        found, _error = read_connections(text, project_root=root)
    except OSError:
        return None, "FB302"
    if found is None:
        return None, "FB302"
    for item in found.connections:
        if item.name == connection and item.engine in ("sqlite", "postgres"):
            return item.engine, None
    return None, "FB301"


def like_pattern_body() -> List[str]:
    """Emitted body for ``_cbcs_like_pattern(_text)`` shared by record and listing expanders."""
    return [
        "_escaped = _text.replace(%s, %s).replace(%s, %s).replace(%s, %s)"
        % (py_string("\\"), py_string("\\\\"), py_string("%"), py_string("\\%"), py_string("_"), py_string("\\_")),
        "return %s + _escaped + %s" % (py_string("%"), py_string("%")),
    ]


def iter_widgets_safe(doc: UiDocument) -> Tuple[object, ...]:
    """Safely collect all widget nodes in preorder, returning empty tuple on partial docs."""
    try:
        return tuple(doc.iter_widgets())
    except Exception:
        return ()
