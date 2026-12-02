"""Arm data-check publishing when a form workbench opens.

The rows themselves live in ``engine/data/publish.py``, which Qt can import.
"""

from __future__ import annotations

from app.features.form_builder.engine.data.publish import (
    SOURCE,
    publish_session,
    warning_rows,
    warnings_of,
)

__all__ = ["SOURCE", "arm", "publish_session", "warning_rows", "warnings_of"]

#: A change that only writes these leaves the data checks' answers the same.
#: Record verbs, bindings, and ``cbcsData`` are not in this set, so those edits
#: still publish.
_BEHAVIOR_ONLY = frozenset(
    {
        "cbcsDefault",
        "cbcsEnabledWhen",
        "cbcsErrorLabel",
        "cbcsErrorSummary",
        "cbcsFormat",
        "cbcsLogic",
        "cbcsReadOnlyWhen",
        "cbcsSplitterSizes",
        "cbcsValidate",
        "cbcsVisibleWhen",
        # A caption or a layout gap cannot change a data diagnostic.
        "text",
        "spacing",
    }
)


def _behavior_only(session: object, change: object) -> bool:
    """True when this edit cannot change a data diagnostic."""

    if change is None or getattr(change, "replaced", False) or getattr(change, "renamed", ()):
        return False
    changes = getattr(change, "changes", ())
    if getattr(change, "added", None) or getattr(change, "removed", None) or getattr(change, "structure_dirty", None):
        # Native <connection> inserts/removes on <ui> never touch data diagnostics.
        if not changes:
            return False
        for item in changes:
            if hasattr(item, "old_parent"):
                return False
            if hasattr(item, "subtree"):
                if getattr(item, "kind", None) != "connection" and getattr(item, "slot", None) != "connections":
                    return False
    dirty = getattr(change, "property_dirty", ())
    if not dirty:
        return bool(changes) and all(
            getattr(item, "field", None) == "tabstops"
            or getattr(item, "kind", None) == "connection"
            or getattr(item, "slot", None) == "connections"
            for item in changes
        )
    if all(name in _BEHAVIOR_ONLY for _owner, _kind, name in dirty):
        return True
    from app.features.form_builder.engine.logic.storage import is_signal_property

    if not all(name in _BEHAVIOR_ONLY or is_signal_property(name) for _owner, _kind, name in dirty):
        return False
    document = getattr(session, "document", None)
    if document is None:
        return False
    from app.features.form_builder.engine.data.source import has_data_source

    if has_data_source(document):
        return True
    # Without a data source, only FB318 inspects signal properties (for record verbs).
    from app.features.form_builder.engine.logic.verbs.m8 import RECORD_VERBS
    from app.features.form_builder.engine.ui4.values import StringValue

    signal_targets = {(owner, name) for owner, _kind, name in dirty if is_signal_property(name)}
    diagnostics = getattr(session, "diagnostics", None)
    rows_fn = getattr(diagnostics, "rows", None)
    if callable(rows_fn):
        existing = rows_fn(SOURCE)
        if isinstance(existing, (list, tuple)):
            for row in existing:
                if getattr(row, "code", None) != "FB318":
                    continue
                loc = getattr(row, "location", None)
                if (getattr(loc, "node_id", None), getattr(loc, "property_name", None)) in signal_targets:
                    return False
    for owner, name in signal_targets:
        node = document.get(owner)
        entry = node.prop(name) if node is not None and hasattr(node, "prop") else None
        if entry is not None and isinstance(entry.value, StringValue):
            text = entry.value.text
            if any(verb in text for verb in RECORD_VERBS):
                return False
    return True


def arm(session: object) -> None:
    """Publish now and after each edit. The engine does not import this module."""

    if session is None or getattr(session, "_cbcs_data_checks", False):
        return
    log = getattr(session, "log", None)
    subscribe = getattr(log, "subscribe", None)
    if not callable(subscribe):
        return
    setattr(session, "_cbcs_data_checks", True)
    from app.features.form_builder.engine.events import PRIORITY_DIAGNOSTICS

    def refresh(_change: object = None) -> None:
        if _behavior_only(session, _change):
            return
        publish_session(session)

    subscribe(refresh, priority=PRIORITY_DIAGNOSTICS)
    publish_session(session)


