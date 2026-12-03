"""Decide whether a form edit is an UpdateForm or a full LoadForm.

CONTRACTS.md section 10.2: property patches are sent only for nodes whose
object name is unique in the document. A structural change, a rename, a
duplicate name, or a name that is missing becomes a full load.

``select_form_refresh`` keeps the pure name-uniqueness contract.
``plan_incremental_update`` maps accumulated :class:`ChangeSet`s from a live
form document into an :class:`UpdateForm` carrying typed ``PropertyPatch`` and
``LayoutPatch`` payloads, or returns ``None`` whenever a full reload is
required for exact parity with generated code.
"""

from __future__ import annotations

import re
import uuid
from typing import Dict, List, Literal, Optional, Sequence, Set, Tuple

from app.features.form_builder.engine.events import (
    ChangeSet,
    FieldChanged,
    PropertyChanged,
)
from app.features.form_builder.engine.ipc.protocol import (
    LayoutPatch,
    PropertyPatch,
    UpdateForm,
)
from app.features.form_builder.engine.logic.storage import is_logic_key
from app.features.form_builder.engine.ui4.nodes import LayoutNode, WidgetNode
from app.features.form_builder.engine.ui4.values import OpaqueValue, value_to_json

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")

RefreshKind = Literal["patch", "load"]

_ALLOWED_CATEGORIES = frozenset({"property", "layout"})
_BLOCKED_WIDGET_PROPERTIES = frozenset(
    {
        "objectName",
        "buddy",
        "cbcsSplitterSizes",
        "layoutDirection",
    }
)
_LAYOUT_MARGIN_NAMES = frozenset(
    {"margin", "leftMargin", "topMargin", "rightMargin", "bottomMargin"}
)
_LAYOUT_MARGIN_ORDER = (
    "margin",
    "leftMargin",
    "topMargin",
    "rightMargin",
    "bottomMargin",
)
_ALLOWED_LAYOUT_PROPERTIES = frozenset(
    {
        "spacing",
        "horizontalSpacing",
        "verticalSpacing",
        "sizeConstraint",
        "margin",
        "leftMargin",
        "topMargin",
        "rightMargin",
        "bottomMargin",
    }
)
_ALLOWED_LAYOUT_FIELDS = frozenset(
    {
        "stretch",
        "rowstretch",
        "columnstretch",
        "rowminimumheight",
        "columnminimumwidth",
    }
)
# Properties whose runtime values can feed Try-mode formulas, rules, checks,
# events, or data bindings. Changing one on a logic-referenced widget forces
# a full TryStart reload so behavior traces and initial values stay exact.
_TRY_SENSITIVE_PROPERTIES = frozenset(
    {
        "text",
        "plainText",
        "html",
        "value",
        "checked",
        "checkable",
        "currentIndex",
        "currentText",
        "date",
        "time",
        "dateTime",
        "enabled",
        "visible",
        "readOnly",
        "minimum",
        "maximum",
    }
)


def select_form_refresh(
    *,
    names: Sequence[str],
    patched_names: Sequence[str],
    structural: bool,
) -> RefreshKind:
    """Return ``patch`` only when every patched name occurs exactly once."""
    if structural or not patched_names:
        return "load"
    counts: Dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    for name in patched_names:
        if counts.get(name, 0) != 1:
            return "load"
    return "patch"


def changeset_requires_full_reload(change_set: ChangeSet) -> bool:
    """Fast O(1)/O(changes) check for whether a single ChangeSet forces full reload."""
    if (
        change_set.replaced
        or change_set.added
        or change_set.removed
        or change_set.structure_dirty
        or change_set.renamed
    ):
        return True
    if not change_set.categories.issubset(_ALLOWED_CATEGORIES):
        return True
    for change in change_set.changes:
        if isinstance(change, PropertyChanged):
            if change.kind != "property":
                return True
            if is_logic_key(change.name) or change.name in _BLOCKED_WIDGET_PROPERTIES:
                return True
        elif isinstance(change, FieldChanged):
            if change.field not in _ALLOWED_LAYOUT_FIELDS:
                return True
        else:
            return True
    return False


def _try_referenced_names(document: object) -> Set[str]:
    """Object names participating in formulas, checks, events, or data bindings."""
    all_names: Set[str] = set()
    referenced: Set[str] = set()
    logic_texts: List[str] = []
    for node in document.iter_widgets():  # type: ignore[attr-defined]
        if node.object_name:
            all_names.add(node.object_name)
        for entry in node.properties():
            if is_logic_key(entry.name):
                if node.object_name:
                    referenced.add(node.object_name)
                raw = getattr(entry.value, "text", None)
                if isinstance(raw, str) and raw:
                    logic_texts.append(raw)
    for text in logic_texts:
        for ident in _IDENT_RE.findall(text):
            if ident in all_names:
                referenced.add(ident)
    try:
        from app.features.form_builder.engine.logic.events import read_events

        for state in read_events(document):  # type: ignore[arg-type]
            if state.sender:
                referenced.add(state.sender)
            for step in state.steps:
                for attr in ("target", "value", "condition", "message", "method"):
                    val = getattr(step, attr, None)
                    if isinstance(val, str) and val:
                        for ident in _IDENT_RE.findall(val):
                            if ident in all_names:
                                referenced.add(ident)
    except Exception:
        referenced.add("*")
    return referenced


def plan_incremental_update(
    document: object,
    changes: Sequence[ChangeSet],
    *,
    base_revision: int,
    view_id: str,
    try_mode: bool = False,
    request_id: str = "",
    raise_window: bool = False,
) -> Optional[UpdateForm]:
    """Build an :class:`UpdateForm` for ``changes``, or ``None`` if full reload is needed.

    Explicit rules for full reload:
    - Any structural, rename, action, item, page, connection, logic, form, or
      document-replace change.
    - Any attribute change (lives on parent container, not target QObject).
    - Any opaque, logic, ``objectName``, ``buddy``, or ``layoutDirection`` edit.
    - Any patched widget or layout whose ``object_name`` is empty or not unique.
    - In Try mode, any value-bearing property change on a widget referenced by
      formulas, events, or data bindings.
    """
    target_rev = int(getattr(document, "revision", 0) or 0)
    if target_rev < base_revision:
        return None
    if not changes:
        return UpdateForm(
            request_id=request_id or uuid.uuid4().hex,
            view_id=view_id,
            base_revision=base_revision,
            revision=target_rev,
            patches=(),
            layout_patches=(),
            raise_window=raise_window,
        )

    widget_ops: Dict[Tuple[int, str], Tuple[WidgetNode, str]] = {}
    layout_prop_ops: Dict[Tuple[int, str], Tuple[LayoutNode, str]] = {}
    layout_margin_nodes: Dict[int, LayoutNode] = {}
    layout_field_ops: Dict[Tuple[int, str], Tuple[LayoutNode, str]] = {}

    for cs in changes:
        if changeset_requires_full_reload(cs):
            return None
        for change in cs.changes:
            if isinstance(change, PropertyChanged):
                node = document.get(change.owner)  # type: ignore[attr-defined]
                if node is None:
                    return None
                if isinstance(node, WidgetNode):
                    if not node.object_name:
                        return None
                    widget_ops[(node.id, change.name)] = (node, change.name)
                elif isinstance(node, LayoutNode):
                    if not node.object_name or change.name not in _ALLOWED_LAYOUT_PROPERTIES:
                        return None
                    if change.name in _LAYOUT_MARGIN_NAMES:
                        layout_margin_nodes[node.id] = node
                    else:
                        layout_prop_ops[(node.id, change.name)] = (node, change.name)
                else:
                    return None
            elif isinstance(change, FieldChanged):
                node = document.get(change.node)  # type: ignore[attr-defined]
                if not isinstance(node, LayoutNode) or not node.object_name:
                    return None
                if change.field not in _ALLOWED_LAYOUT_FIELDS:
                    return None
                layout_field_ops[(node.id, change.field)] = (node, change.field)
            else:
                return None

    try_refs: Optional[Set[str]] = None
    if try_mode and widget_ops:
        try_refs = _try_referenced_names(document)
        if "*" in try_refs:
            return None

    widget_patches: List[PropertyPatch] = []
    patched_widget_names: List[str] = []
    # Deduplicated per (node_id, prop_name), preserving final state in edit order.
    for (_node_id, prop_name), (node, _same) in widget_ops.items():
        if try_refs is not None and prop_name in _TRY_SENSITIVE_PROPERTIES and node.object_name in try_refs:
            return None
        entry = node.prop(prop_name)
        if entry is None:
            payload: object = None
        else:
            if isinstance(entry.value, OpaqueValue):
                return None
            payload = value_to_json(entry.value)
        widget_patches.append(PropertyPatch(object_name=node.object_name, name=prop_name, value=payload))
        patched_widget_names.append(node.object_name)
        # QLabel text and pixmap clear each other; keep text-last parity with setupUi.
        if node.class_name == "QLabel" and prop_name == "pixmap":
            text_entry = node.prop("text")
            if text_entry is not None and not isinstance(text_entry.value, OpaqueValue):
                if getattr(text_entry.value, "text", ""):
                    widget_patches.append(
                        PropertyPatch(
                            object_name=node.object_name,
                            name="text",
                            value=value_to_json(text_entry.value),
                        )
                    )

    layout_patches: List[LayoutPatch] = []
    patched_layout_names: List[str] = []

    for node in layout_margin_nodes.values():
        patched_layout_names.append(node.object_name)
        # Reset margins to Qt defaults first, then re-apply all present margin
        # properties in uic order so clearing one side matches a fresh setupUi.
        layout_patches.append(
            LayoutPatch(object_name=node.object_name, kind="property", name="__reset_margins__", value=None)
        )
        for mname in _LAYOUT_MARGIN_ORDER:
            mentry = node.prop(mname)
            if mentry is not None:
                if isinstance(mentry.value, OpaqueValue):
                    return None
                layout_patches.append(
                    LayoutPatch(
                        object_name=node.object_name,
                        kind="property",
                        name=mname,
                        value=value_to_json(mentry.value),
                    )
                )

    for (_node_id, prop_name), (node, _same) in layout_prop_ops.items():
        entry = node.prop(prop_name)
        if entry is None:
            payload = None
        else:
            if isinstance(entry.value, OpaqueValue):
                return None
            payload = value_to_json(entry.value)
        layout_patches.append(
            LayoutPatch(object_name=node.object_name, kind="property", name=prop_name, value=payload)
        )
        patched_layout_names.append(node.object_name)

    for (_node_id, field_name), (node, _same) in layout_field_ops.items():
        raw = node.field(field_name)
        layout_patches.append(
            LayoutPatch(
                object_name=node.object_name,
                kind="field",
                name=field_name,
                value=str(raw) if isinstance(raw, str) else None,
            )
        )
        patched_layout_names.append(node.object_name)

    if patched_widget_names:
        by_name = getattr(document, "by_name", None)
        if callable(by_name):
            for name in set(patched_widget_names):
                hits = by_name(name)
                if len(hits) != 1 or not isinstance(document.get(hits[0]), WidgetNode):  # type: ignore[attr-defined]
                    return None
        else:
            all_widget_names = [n.object_name for n in document.iter_widgets() if n.object_name]  # type: ignore[attr-defined]
            if select_form_refresh(names=all_widget_names, patched_names=patched_widget_names, structural=False) != "patch":
                return None

    if patched_layout_names:
        by_name = getattr(document, "by_name", None)
        if callable(by_name):
            for name in set(patched_layout_names):
                hits = by_name(name)
                if len(hits) != 1 or not isinstance(document.get(hits[0]), LayoutNode):  # type: ignore[attr-defined]
                    return None
        else:
            all_layout_names = [
                n.object_name
                for n in document.iter_preorder()  # type: ignore[attr-defined]
                if isinstance(n, LayoutNode) and n.object_name
            ]
            if select_form_refresh(names=all_layout_names, patched_names=patched_layout_names, structural=False) != "patch":
                return None

    return UpdateForm(
        request_id=request_id or uuid.uuid4().hex,
        view_id=view_id,
        base_revision=base_revision,
        revision=target_rev,
        patches=tuple(widget_patches),
        layout_patches=tuple(layout_patches),
        raise_window=raise_window,
    )


__all__ = [
    "RefreshKind",
    "changeset_requires_full_reload",
    "plan_incremental_update",
    "select_form_refresh",
]
