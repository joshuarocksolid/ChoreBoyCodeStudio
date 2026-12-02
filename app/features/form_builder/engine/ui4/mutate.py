"""Mutation primitives. PRIVATE (CONTRACTS.md sections 2.6 and 3.3).

Only ``engine/commands/log.py``, ``engine/commands/context.py`` and
``engine/ui4/reader.py`` may import this module (dune file role
``form_builder.mutate_guard``). Every other module changes a document through
the command log.

Each primitive applies one op and returns its inverse. Property and field ops
rewrite the node and the ancestor path only. Insert, remove and move splice one
child list and reindex the siblings whose positions moved. ``ReplaceRootOp`` is
the one O(form) primitive. ``apply(doc, op)`` then ``apply(doc, inverse)``
restores ``fingerprint()``. A failed precondition raises ``OpError`` before any
change.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.features.form_builder.engine.commands.ops import (
    InsertNodeOp,
    MoveNodeOp,
    Op,
    RemoveNodeOp,
    ReplaceRootOp,
    SetFieldOp,
    SetPropertyOp,
)
from app.features.form_builder.engine.ids import DOCUMENT_ID, NodeId
from app.features.form_builder.engine.ui4.document import UiDocument, _node_from_spec
from app.features.form_builder.engine.ui4.nodes import (
    Node,
    WidgetNode,
    placed,
    with_attributes,
    with_fields,
    with_properties,
    with_slots,
)
from app.features.form_builder.engine.ui4.schema import SCHEMA, field_spec, slot_spec
from app.features.form_builder.engine.ui4.spec import NodeSpec, PropertyEntry
from app.features.form_builder.engine.ui4.values import IconSetValue, ResourcePixmap
from app.features.form_builder.engine.ui4.writer import require_xml_text

#: Captions and the texts the formula snapshot reads. Layout spacing is not here.
_FACE_PROPERTIES = frozenset({
    "text",
    "buddy",
    "cbcsKind",
    "decimals",
    "prefix",
    "tristate",
    "specialValueText",
    "cbcsData",
    "cbcsLookup",
    "cbcsRows",
    "cbcsEjected",
})
#: Picture paths and the titles an action place is named with. The tree walks
#: that read those stay keyed on ``structure_revision``.
_STRUCTURE_PROPERTIES = frozenset({"title", "windowTitle", "pixmap", "icon", "windowIcon"})

_NAME_FIELD = {
    "widget": "object_name",
    "layout": "object_name",
    "spacer": "name",
    "action": "name",
    "actiongroup": "name",
    "buttongroup": "name",
}

#: Nodes whose objects were replaced by the last ``apply`` call.
#: A property edit on a deep leaf stays on the ancestor path, whatever else the
#: form contains. Tests read this to show insert and move do not walk the form.
last_touched = 0
_touched = 0
#: Set by a test that counts ``_point`` calls. Production leaves it unset.
trace_ids: Optional[List[int]] = None


class OpError(ValueError):
    """An op's precondition failed (unknown id, wrong slot, index out of range,
    kind not accepted by slot, duplicate id, single-child slot occupied,
    moving a node into its own subtree). Raised before any change."""


def load_spec(spec: NodeSpec) -> UiDocument:
    """Build a document from a fully-id'd ``ui`` spec. The reader is the caller."""
    return UiDocument.from_spec(spec)


def apply(doc: UiDocument, op: Op) -> Op:
    """Apply ``op`` and return its inverse."""
    global last_touched, _touched
    _touched = 0
    try:
        if isinstance(op, InsertNodeOp):
            inverse = _insert(doc, op)
        elif isinstance(op, RemoveNodeOp):
            inverse = _remove(doc, op)
        elif isinstance(op, MoveNodeOp):
            inverse = _move(doc, op)
        elif isinstance(op, SetPropertyOp):
            inverse = _set_property(doc, op)
        elif isinstance(op, SetFieldOp):
            inverse = _set_field(doc, op)
        elif isinstance(op, ReplaceRootOp):
            inverse = _replace_root(doc, op)
        else:
            raise OpError("unknown op")
        return inverse
    finally:
        last_touched = _touched


def _form_row_partner_names(doc: UiDocument, node: Node) -> Tuple[str, ...]:
    """Object names of widgets sharing a QFormLayout row with ``node``. O(1)."""
    item_node: Optional[Node] = None
    if node.kind == "layoutitem":
        item_node = node
    elif node.parent_id is not None:
        parent = doc._nodes.get(node.parent_id)
        if parent is not None and parent.kind == "layoutitem":
            item_node = parent
    if item_node is None or item_node.parent_id is None:
        return ()
    layout = doc._nodes.get(item_node.parent_id)
    if layout is None or layout.kind != "layout" or layout.field("class_name") != "QFormLayout":
        return ()
    target_row = item_node.field("row") or 0
    names: List[str] = []
    for sibling in layout.children("layout_items"):
        if (sibling.field("row") or 0) != target_row:
            continue
        for child in sibling.children("content"):
            if isinstance(child, WidgetNode) and child.object_name and child.object_name not in names:
                names.append(child.object_name)
    return tuple(names)


def _insert(doc: UiDocument, op: InsertNodeOp) -> Op:
    parent = _require(doc, op.parent)
    _require_slot(parent.kind, op.slot, op.spec.kind)
    kids = list(parent.children(op.slot))
    if op.index < 0 or op.index > len(kids):
        raise OpError("index out of range")
    slot = slot_spec(parent.kind, op.slot)
    if slot.max_len and len(kids) >= slot.max_len:
        raise OpError("slot %s already holds its only child" % (op.slot,))
    _require_fresh_ids(doc, op.spec)
    _reject_illegal_text(op.spec)
    if op.spec.id is None:
        raise OpError("inserted spec has no id")
    child = _node_from_spec(op.spec, op.parent, op.slot, op.index)
    kids.insert(op.index, child)
    _retarget_slot(doc, parent, op.slot, kids)
    _register_subtree(doc, doc._nodes[op.spec.id])
    if _spec_has_custom(op.spec):
        doc._rebuild_custom_index()
    doc._bump()
    inserted_node = doc._nodes[op.spec.id]
    inserted_widgets = tuple(item.id for item in _walk(inserted_node) if isinstance(item, WidgetNode))
    added = doc._added_widgets
    if added is not None:
        for wid in inserted_widgets:
            added.append((doc.structure_revision, wid))
        if len(added) > 32:
            doc._added_widgets = None
    doc._note_structure_edit(
        "add",
        (inserted_widgets, _form_row_partner_names(doc, inserted_node)),
    )
    return RemoveNodeOp(op.spec.id)


def _remove(doc: UiDocument, op: RemoveNodeOp) -> Op:
    node = _require(doc, op.node)
    if node.parent_id is None or node.parent_slot is None:
        raise OpError("the ui node cannot be removed")
    if node.id == doc.root.id:
        raise OpError("the root widget cannot be removed")
    parent_id = node.parent_id
    slot = node.parent_slot
    index = node.slot_index
    snapshot = node.to_spec()
    custom = _node_has_custom(node)
    removed_widgets = tuple(item for item in _walk(node) if isinstance(item, WidgetNode))
    removed_ids = tuple(item.id for item in removed_widgets)
    removed_names = tuple(item.object_name for item in removed_widgets if item.object_name)
    partners = _form_row_partner_names(doc, node)
    parent = doc._nodes[parent_id]
    kids = [child for child in parent.children(slot) if child.id != op.node]
    _forget_subtree(doc, node)
    _retarget_slot(doc, doc._nodes[parent_id], slot, kids)
    if custom:
        doc._rebuild_custom_index()
    doc._added_widgets = None
    doc._bump()
    doc._note_structure_edit("remove", (removed_ids, removed_names, partners))
    return InsertNodeOp(parent=parent_id, slot=slot, index=index, spec=snapshot)


def _move(doc: UiDocument, op: MoveNodeOp) -> Op:
    node = _require(doc, op.node)
    if node.parent_id is None or node.parent_slot is None:
        raise OpError("the ui node cannot be moved")
    if node.id == doc.root.id:
        raise OpError("the root widget cannot be moved")
    if op.node == op.parent or doc.is_ancestor(op.node, op.parent):
        raise OpError("a node cannot move into its own subtree")
    parent = _require(doc, op.parent)
    _require_slot(parent.kind, op.slot, node.kind)
    old_parent = node.parent_id
    old_slot = node.parent_slot
    old_index = node.slot_index
    old_partners = _form_row_partner_names(doc, node)
    destination = list(parent.children(op.slot))
    if old_parent == op.parent and old_slot == op.slot:
        destination = [item for item in destination if item.id != op.node]
    if op.index < 0 or op.index > len(destination):
        raise OpError("index out of range")
    slot = slot_spec(parent.kind, op.slot)
    if slot.max_len and len(destination) >= slot.max_len:
        raise OpError("slot %s already holds its only child" % (op.slot,))
    source = doc._nodes[old_parent]
    remaining = [item for item in source.children(old_slot) if item.id != op.node]
    _retarget_slot(doc, source, old_slot, remaining)
    current = doc._nodes[op.node]
    parent = doc._nodes[op.parent]
    destination = [item for item in parent.children(op.slot) if item.id != op.node]
    destination.insert(op.index, current)
    _retarget_slot(doc, parent, op.slot, destination)
    _resort_shared_names(doc, op.node)
    if node.kind == "customwidget":
        doc._rebuild_custom_index()
    doc._added_widgets = None
    doc._bump()
    moved_node = doc._nodes[op.node]
    new_partners = _form_row_partner_names(doc, moved_node)
    doc._note_structure_edit("move", (old_partners + new_partners,))
    return MoveNodeOp(node=op.node, parent=old_parent, slot=old_slot, index=old_index)


def _set_property(doc: UiDocument, op: SetPropertyOp) -> Op:
    if op.entry is not None:
        _reject_illegal_text(op.entry)
    owner = _require(doc, op.owner)
    kind_spec = SCHEMA[owner.kind]
    if op.kind == "property" and not kind_spec.has_properties:
        raise OpError("kind %s has no properties" % (owner.kind,))
    if op.kind == "attribute" and not kind_spec.has_attributes:
        raise OpError("kind %s has no attributes" % (owner.kind,))
    if op.kind not in ("property", "attribute"):
        raise OpError("kind must be property or attribute")
    current = owner.properties() if op.kind == "property" else owner.attributes()
    existing = _find_entry(current, op.name)
    if op.entry is None:
        if existing is None:
            raise OpError("property %s is not set" % (op.name,))
        old_entry, old_index = existing
        updated = _entries_node(owner, op.kind, _without(current, op.name))
        _bubble(doc, updated)
        if op.kind == "property":
            doc._note_logic(op.name, -1)
        _note_property(doc, owner.id, owner.kind, op.name, old_entry)
        return SetPropertyOp(owner=op.owner, kind=op.kind, name=op.name, entry=old_entry, index=old_index)
    if op.entry.kind != op.kind or op.entry.name != op.name:
        raise OpError("entry identity does not match the op")
    if existing is not None:
        if op.index is not None:
            raise OpError("replacing a property takes no index")
        old_entry, _old_index = existing
        updated = _entries_node(owner, op.kind, _replace_entry(current, op.entry))
        _bubble(doc, updated)
        _note_property(doc, owner.id, owner.kind, op.name, op.entry)
        return SetPropertyOp(owner=op.owner, kind=op.kind, name=op.name, entry=old_entry, index=None)
    if op.index is None or op.index < 0 or op.index > len(current):
        raise OpError("index out of range")
    inserted = list(current)
    inserted.insert(op.index, op.entry)
    updated = _entries_node(owner, op.kind, tuple(inserted))
    _bubble(doc, updated)
    if op.kind == "property":
        doc._note_logic(op.name, 1)
    _note_property(doc, owner.id, owner.kind, op.name, op.entry)
    return SetPropertyOp(owner=op.owner, kind=op.kind, name=op.name, entry=None, index=None)


def _note_property(
    doc: UiDocument,
    owner_id: NodeId,
    kind: str,
    name: str,
    entry: Optional[PropertyEntry],
) -> None:
    """Property writes leave the tree alone, except pictures and place titles."""
    if kind == "item" or name in _FACE_PROPERTIES:
        doc._note_face(owner_id, name)
    value = None if entry is None else entry.value
    structural = name in _STRUCTURE_PROPERTIES or isinstance(value, (ResourcePixmap, IconSetValue))
    if name == "focusPolicy":
        doc._note_focus()
    if structural:
        doc._structure_edits = None
    doc._bump(structure=structural)


def _set_field(doc: UiDocument, op: SetFieldOp) -> Op:
    _reject_illegal_text(op.value)
    node = _require(doc, op.node)
    try:
        spec = field_spec(node.kind, op.field)
    except KeyError:
        raise OpError("unknown field %s" % (op.field,))
    if op.value is None and spec.required:
        raise OpError("required field %s cannot be cleared" % (op.field,))
    if not _value_ok(op.value):
        raise OpError("field %s has an invalid value" % (op.field,))
    old = node.field(op.field)
    structural = not (node.kind == "ui" and op.field == "tabstops")
    old_partners = (
        _form_row_partner_names(doc, node)
        if structural and (_NAME_FIELD.get(node.kind) == op.field or (node.kind == "layoutitem" and op.field in ("row", "column", "colspan")))
        else ()
    )
    updated = _fields_with(node, op.field, op.value)
    _bubble(doc, updated)
    renamed_pair: Optional[Tuple[Optional[str], Optional[str]]] = None
    if _NAME_FIELD.get(node.kind) == op.field:
        old_name = old if isinstance(old, str) else None
        new_name = op.value if isinstance(op.value, str) else None
        doc._rebind_name(node.id, old_name, new_name)
        doc._added_widgets = None
        renamed_pair = (old_name, new_name)
    if node.kind == "customwidget" and op.field == "class_name":
        doc._rebuild_custom_index()
    doc._bump(structure=structural)
    if structural:
        live = doc._nodes[node.id]
        if renamed_pair is not None:
            doc._note_structure_edit(
                "rename",
                (
                    node.id,
                    renamed_pair[0],
                    renamed_pair[1],
                    old_partners,
                ),
            )
        elif node.kind == "layoutitem" and op.field in ("row", "column", "colspan"):
            doc._note_structure_edit("move", (old_partners + _form_row_partner_names(doc, live),))
        else:
            doc._structure_edits = None
    return SetFieldOp(node=op.node, field=op.field, value=old)


def apply_field_batch(doc: UiDocument, ops: Sequence[SetFieldOp]) -> Tuple[Op, ...]:
    """Write every field, then bubble each parent once.

    A paste into a long form layout shifts one row field per item. Bubbling
    each of those on its own copies the ancestor path once per row.
    """
    global last_touched, _touched
    _touched = 0
    try:
        pending: Dict[NodeId, Node] = {}
        inverses: List[Op] = []
        names: List[Tuple[NodeId, Optional[str], Optional[str]]] = []
        custom = False
        for op in ops:
            if not isinstance(op, SetFieldOp):
                raise OpError("field batch accepts SetFieldOp")
            _reject_illegal_text(op.value)
            node = pending.get(op.node)
            if node is None:
                node = _require(doc, op.node)
            try:
                spec = field_spec(node.kind, op.field)
            except KeyError:
                raise OpError("unknown field %s" % (op.field,))
            if op.value is None and spec.required:
                raise OpError("required field %s cannot be cleared" % (op.field,))
            if not _value_ok(op.value):
                raise OpError("field %s has an invalid value" % (op.field,))
            old = node.field(op.field)
            pending[op.node] = _fields_with(node, op.field, op.value)
            inverses.append(SetFieldOp(node=op.node, field=op.field, value=old))
            if _NAME_FIELD.get(node.kind) == op.field:
                names.append(
                    (
                        node.id,
                        old if isinstance(old, str) else None,
                        op.value if isinstance(op.value, str) else None,
                    )
                )
            if node.kind == "customwidget" and op.field == "class_name":
                custom = True
        groups: Dict[Tuple[NodeId, str], Dict[NodeId, Node]] = {}
        for node_id, updated in pending.items():
            if updated.parent_id is None or updated.parent_slot is None:
                raise OpError("field node has no parent")
            groups.setdefault((updated.parent_id, updated.parent_slot), {})[node_id] = updated
        row_pairing_intact = not names and all(op.field == "row" for op in ops)
        if row_pairing_intact:
            for (parent_id, slot), updates in groups.items():
                parent = doc._nodes[parent_id]
                if parent.kind != "layout" or parent.field("class_name") != "QFormLayout":
                    continue
                old_to_new: Dict[int, int] = {}
                new_rows: Dict[int, int] = {}
                for child in parent.children(slot):
                    old_row = int(child.field("row") or 0)
                    updated_child = updates.get(child.id, child)
                    new_row = int(updated_child.field("row") or 0)
                    prev_new = old_to_new.get(old_row)
                    if prev_new is not None and prev_new != new_row:
                        row_pairing_intact = False
                        break
                    prev_old = new_rows.get(new_row)
                    if prev_old is not None and prev_old != old_row:
                        row_pairing_intact = False
                        break
                    old_to_new[old_row] = new_row
                    new_rows[new_row] = old_row
                if not row_pairing_intact:
                    break
        for (parent_id, slot), updates in groups.items():
            parent = doc._nodes[parent_id]
            kids = [updates.get(child.id, child) for child in parent.children(slot)]
            _retarget_slot(doc, parent, slot, kids)
        for node_id, old_name, new_name in names:
            doc._rebind_name(node_id, old_name, new_name)
        if custom:
            doc._rebuild_custom_index()
        for _op in ops:
            doc._bump()
        if not row_pairing_intact:
            doc._structure_edits = None
        elif ops:
            doc._note_structure_edit("move", ((),))
        return tuple(inverses)
    finally:
        last_touched = _touched


def _replace_root(doc: UiDocument, op: ReplaceRootOp) -> Op:
    if op.spec.kind != "ui" or op.spec.id != DOCUMENT_ID:
        raise OpError("ReplaceRootOp requires a ui spec")
    for node_id in op.spec.ids():
        if node_id != DOCUMENT_ID and doc.contains(node_id):
            raise OpError("replacement id %s is already in use" % (int(node_id),))
    previous = doc.to_spec()
    previous_newline = doc.newline
    doc._added_widgets = None
    doc._structure_edits = None
    doc._replace_tree(UiDocument.from_spec(op.spec).ui)
    if op.newline is not None:
        doc.newline = op.newline
    global _touched
    _touched += len(op.spec.ids()) + len(previous.ids())
    return ReplaceRootOp(previous, previous_newline)


def _require(doc: UiDocument, node_id: NodeId) -> Node:
    node = doc.get(node_id)
    if node is None:
        raise OpError("unknown id %s" % (int(node_id),))
    return node


def _require_slot(kind: str, slot: str, child_kind: str) -> None:
    try:
        spec = slot_spec(kind, slot)
    except KeyError:
        raise OpError("kind %s has no slot %s" % (kind, slot))
    if child_kind not in spec.accepts:
        raise OpError("slot %s does not accept %s" % (slot, child_kind))


def _require_fresh_ids(doc: UiDocument, spec: NodeSpec) -> None:
    """Every id in ``spec`` is set and not present.

    Freshness (each id came from ``ctx.alloc()`` in this entry) is checked by
    ``ctx.do`` on forward application only, never by mutate, undo or redo.
    """
    for node_id in spec.ids():
        if doc.contains(node_id):
            raise OpError("id %s is already in use" % (int(node_id),))
    if any(item is None for item in _raw_ids(spec)):
        raise OpError("inserted spec has an unset id")


def _reject_illegal_text(value: object) -> None:
    """Text outside the XML 1.0 Char range cannot be stored on a node."""
    if value is None or isinstance(value, (int, float, bool)):
        return
    if isinstance(value, str):
        try:
            require_xml_text(value)
        except ValueError as exc:
            raise OpError(str(exc)) from exc
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _reject_illegal_text(item)
        return
    if is_dataclass(value) and not isinstance(value, type):
        for item in fields(value):
            _reject_illegal_text(getattr(value, item.name))


def _value_ok(value: object) -> bool:
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, tuple):
        return all(_value_ok(item) for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        return all(_value_ok(getattr(value, item.name)) for item in fields(value))
    return False


def _raw_ids(spec: NodeSpec) -> Tuple[Optional[NodeId], ...]:
    found: List[Optional[NodeId]] = [spec.id]
    for _name, kids in spec.slots:
        for kid in kids:
            found.extend(_raw_ids(kid))
    return tuple(found)


def _point(doc: UiDocument, node: Node) -> None:
    global _touched
    doc._nodes[node.id] = node
    _touched += 1
    if trace_ids is not None:
        trace_ids.append(int(node.id))


def _bubble(doc: UiDocument, node: Node) -> None:
    """Install ``node`` and copy it up the ancestor path. Siblings are shared.

    The ancestor chain is checked before the first write, so a missing parent
    slot leaves the index untouched.
    """
    updates = [node]
    current = node
    while current.parent_id is not None:
        parent = doc._nodes[current.parent_id]
        slot = current.parent_slot
        if slot is None:
            raise OpError("node has a parent and no slot")
        found = False
        kids: List[Node] = []
        for child in parent.children(slot):
            if child.id == current.id:
                kids.append(current)
                found = True
            else:
                kids.append(child)
        if not found:
            raise OpError("parent slot lost its child")
        current = _replace_slot(parent, slot, tuple(kids))
        updates.append(current)
    for item in updates:
        _point(doc, item)


def _retarget_slot(doc: UiDocument, parent: Node, slot: str, kids: List[Node]) -> None:
    """Write ``kids`` into ``slot`` and give each child the index it now has."""
    placed_kids: List[Node] = []
    parent_now = doc._nodes[parent.id]
    for index, child in enumerate(kids):
        placed_kids.append(placed(child, parent_now.id, slot, index))
    _bubble(doc, _replace_slot(parent_now, slot, tuple(placed_kids)))
    for child in placed_kids:
        _point(doc, child)


def _register_subtree(doc: UiDocument, node: Node) -> None:
    for item in _walk(node):
        _point(doc, item)
        doc._bind_name(item)
        doc._add_logic(item)


def _forget_subtree(doc: UiDocument, node: Node) -> None:
    for item in _walk(node):
        doc._unbind_name(item)
        doc._sub_logic(item)
        doc._nodes.pop(item.id, None)


def _spec_has_custom(spec: NodeSpec) -> bool:
    if spec.kind == "customwidget":
        return True
    for _name, kids in spec.slots:
        for kid in kids:
            if _spec_has_custom(kid):
                return True
    return False


def _node_has_custom(node: Node) -> bool:
    for item in _walk(node):
        if item.kind == "customwidget":
            return True
    return False


def _resort_shared_names(doc: UiDocument, moved: NodeId) -> None:
    """A move changes document order. Re-seat shared names in the moved subtree.

    Only names whose bucket holds two or more ids are looked at, and only the
    ids that are ``moved`` or lie under it. O(shared x depth), not O(subtree).
    """
    for name in tuple(doc._shared_names):
        bucket = doc._by_name.get(name)
        if not bucket:
            continue
        stale = [item for item in bucket if item == moved or doc.is_ancestor(moved, item)]
        # Remove every stale id before re-inserting any of them, so each insert is
        # compared only against ids that are already at their correct positions.
        for node_id in stale:
            doc._remove_name(name, node_id)
        for node_id in stale:
            doc._insert_name(name, node_id)


def _walk(node: Node) -> List[Node]:
    found: List[Node] = []
    stack = [node]
    while stack:
        current = stack.pop()
        found.append(current)
        ordered: List[Node] = []
        for slot in SCHEMA[current.kind].slots:
            ordered.extend(current.children(slot.name))
        stack.extend(reversed(ordered))
    return found


def _replace_slot(node: Node, slot: str, kids: Tuple[Node, ...]) -> Node:
    mapping = {name: children for name, children in node.slots}
    if kids:
        mapping[slot] = kids
    else:
        mapping.pop(slot, None)
    ordered = []
    for spec in SCHEMA[node.kind].slots:
        children = mapping.get(spec.name)
        if children:
            ordered.append((spec.name, children))
    return with_slots(node, tuple(ordered))


def _find_entry(entries: Tuple[PropertyEntry, ...], name: str) -> Optional[Tuple[PropertyEntry, int]]:
    for index, entry in enumerate(entries):
        if entry.name == name:
            return entry, index
    return None


def _without(entries: Tuple[PropertyEntry, ...], name: str) -> Tuple[PropertyEntry, ...]:
    return tuple(entry for entry in entries if entry.name != name)


def _replace_entry(entries: Tuple[PropertyEntry, ...], replacement: PropertyEntry) -> Tuple[PropertyEntry, ...]:
    return tuple(replacement if entry.name == replacement.name else entry for entry in entries)


def _entries_node(node: Node, kind: str, entries: Tuple[PropertyEntry, ...]) -> Node:
    if kind == "property":
        return with_properties(node, entries)
    return with_attributes(node, entries)


def _fields_with(node: Node, field: str, value: object) -> Node:
    order = [item.name for item in SCHEMA[node.kind].fields]
    kept = [(key, item) for key, item in node.fields if key != field]
    if value is not None:
        kept.append((field, value))
    kept.sort(key=lambda item: order.index(item[0]) if item[0] in order else 1000)
    return with_fields(node, tuple(kept))
