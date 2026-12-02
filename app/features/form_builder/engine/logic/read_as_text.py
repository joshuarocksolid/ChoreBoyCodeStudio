"""The form's behavior as numbered English sentences. No Qt."""

from __future__ import annotations

import re
import weakref
from dataclasses import dataclass, replace
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from app.features.form_builder.engine.logic.checks import (
    FormulaCheck,
    Length,
    OneOf,
    Pattern,
    Preset,
    Range,
    Required,
    Unique,
    read_checks,
)
from app.features.form_builder.engine.logic.events import read_events
from app.features.form_builder.engine.logic.events_catalog import class_chain, event_clause, step_words
from app.features.form_builder.engine.logic.formula.env import FormulaEnv
from app.features.form_builder.engine.logic.formula.speak import speak_text
from app.features.form_builder.engine.logic.formula_env import env_for
from app.features.form_builder.engine.logic.storage import FORMULA_KEYS
from app.features.form_builder.engine.ids import NodeId
from app.features.form_builder.engine.query.actions import plain_text, text_of
from app.features.form_builder.engine.query.tab_stops import (
    buddy_of,
    caption,
    display_name,
    form_row_pairs,
    labels,
)
from app.features.form_builder.engine.query.tree import takes_tab_focus
from app.features.form_builder.engine.ui4.defaults import QtClassTable
from app.features.form_builder.engine.ui4.document import UiDocument
from app.features.form_builder.engine.ui4.nodes import ActionNode, LayoutItemNode, LayoutNode, WidgetNode
from app.features.form_builder.engine.ui4.values import CStringValue, StringValue

_SUFFIXES = ("Label", "Spin", "Edit", "Button", "Check", "Combo", "Box", "View", "Widget")
_WRAPS = {
    "cbcsEnabledWhen": "%s is enabled only when %s.",
    "cbcsVisibleWhen": "%s is visible only when %s.",
    "cbcsReadOnlyWhen": "%s is read-only when %s.",
    "cbcsValue": "%s is always %s.",
    "cbcsDefault": "%s starts as %s.",
}
_KINDS = {
    "cbcsEnabledWhen": "condition",
    "cbcsVisibleWhen": "condition",
    "cbcsReadOnlyWhen": "condition",
    "cbcsValue": "value",
    "cbcsDefault": "value",
}


@dataclass(frozen=True)
class Sentence:
    number: int
    section: str
    text: str


# One page per live document. The revision sits in the value, so a freed
# document cannot leave its names for the next object that reuses the address.
_PreferredEntry = Tuple[
    Tuple[int, int, int],
    Dict[str, Tuple[str, bool]],
    Dict[NodeId, str],
    Dict[str, List[NodeId]],
]
_PREFERRED: "weakref.WeakKeyDictionary[UiDocument, _PreferredEntry]" = (
    weakref.WeakKeyDictionary()
)


def widget_name(doc: Optional[UiDocument], name: str, env: object = None) -> str:
    """The name the Logic panel row shows for one widget.

    What ran uses this same function. A caption or buddy wins. A humanized
    object name is used when the form has neither. FormulaEnv's display is
    only the fallback when the document has no spoken name.
    """
    if isinstance(doc, UiDocument):
        shown = spoken_display(doc, name).replace("&", "")
        if shown:
            return shown
    widgets = getattr(env, "widgets", None) or {}
    facts = widgets.get(name) if hasattr(widgets, "get") else None
    display = getattr(facts, "display", "") if facts is not None else ""
    if isinstance(display, str) and display and display != name:
        return display.replace("&", "")
    return name


def spoken_display(doc: UiDocument, name: str) -> str:
    """The name a sentence uses. A fallback that collides becomes the split object name."""
    preferred = _preferred(doc)
    mine, mine_fallback = preferred.get(name, (_humanize(name), True))
    if not mine_fallback:
        return mine
    folded = mine.casefold()
    for key, (text, _flag) in preferred.items():
        if key != name and text.casefold() == folded:
            return _split_name(name)
    return mine


def _preferred(doc: UiDocument) -> Dict[str, Tuple[str, bool]]:
    """Object name to (spoken, fallback). Fallback is the humanized object name.

    Spoken names come from captions and the tree, not from formula text, so a
    rule commit (revision moves, structure does not) hits.
    """
    revision = getattr(doc, "structure_revision", None)
    face = getattr(doc, "face_revision", None)
    focus = getattr(doc, "focus_revision", None)
    stamp = (
        (revision, face, focus)
        if isinstance(revision, int) and isinstance(face, int) and isinstance(focus, int)
        else None
    )
    cached = _PREFERRED.get(doc) if stamp is not None else None
    if cached is not None and cached[0] == stamp:
        return cached[1]
    patched = _patch_preferred(doc, cached, revision, face, focus)
    if patched is not None and stamp is not None:
        _PREFERRED[doc] = (stamp, patched[0], patched[1], patched[2])
        return patched[0]
    doc._reset_structure_edits()
    label_buddy: Dict[NodeId, str] = {}
    buddy_by_target: Dict[str, List[NodeId]] = {}
    for label_id in labels(doc):
        target = buddy_of(doc, label_id)
        if target:
            label_buddy[label_id] = target
            buddy_by_target.setdefault(target, []).append(label_id)
    captions: Dict[str, str] = {}
    for label_id, field in form_row_pairs(doc):
        if field in captions:
            continue
        text = caption(doc, label_id)
        label = doc.get(label_id)
        own = label.object_name if isinstance(label, WidgetNode) else ""
        if text and text != own:
            captions[field] = text
    found: Dict[str, Tuple[str, bool]] = {}
    for node in doc.iter_preorder():
        if not isinstance(node, WidgetNode) or not node.object_name:
            continue
        name = node.object_name
        shown = display_name(doc, name)
        if shown and shown != name:
            found[name] = (shown, False)
        elif name in captions:
            found[name] = (captions[name], False)
        else:
            found[name] = (_humanize(name), True)
    if stamp is not None:
        _PREFERRED[doc] = (stamp, found, label_buddy, buddy_by_target)
    return found


def _form_row_caption_for_field(doc: UiDocument, node: WidgetNode) -> str:
    """O(1) QFormLayout row label caption for ``node`` if it sits in a field column."""
    parent = doc.parent(node.id)
    if not isinstance(parent, LayoutItemNode) or (parent.column or 0) == 0 or (parent.colspan or 1) > 1:
        return ""
    layout = doc.parent(parent.id)
    if not isinstance(layout, LayoutNode) or layout.class_name != "QFormLayout":
        return ""
    if not takes_tab_focus(node):
        return ""
    row = parent.row or 0
    for sibling in layout.items:
        if (sibling.row or 0) != row or (sibling.column or 0) != 0 or (sibling.colspan or 1) > 1:
            continue
        label = sibling.content
        if isinstance(label, WidgetNode) and label.class_name == "QLabel" and label.object_name:
            text = caption(doc, label.id)
            if text and text != label.object_name:
                return text
        return ""
    return ""


def _form_row_field_for_label(doc: UiDocument, label_node: WidgetNode) -> str:
    """O(1) QFormLayout field name paired with ``label_node``, or empty."""
    if label_node.class_name != "QLabel" or not label_node.object_name:
        return ""
    parent = doc.parent(label_node.id)
    if not isinstance(parent, LayoutItemNode) or (parent.column or 0) != 0 or (parent.colspan or 1) > 1:
        return ""
    layout = doc.parent(parent.id)
    if not isinstance(layout, LayoutNode) or layout.class_name != "QFormLayout":
        return ""
    row = parent.row or 0
    for sibling in layout.items:
        if (sibling.row or 0) != row or (sibling.column or 0) == 0 or (sibling.colspan or 1) > 1:
            continue
        field = sibling.content
        if isinstance(field, WidgetNode) and field.object_name and takes_tab_focus(field):
            return field.object_name
    return ""


def _buddy_caption_for(
    doc: UiDocument,
    buddy_by_target: Dict[str, List[NodeId]],
    name: str,
) -> str:
    for label_id in buddy_by_target.get(name, ()):
        label = doc.get(label_id)
        if not isinstance(label, WidgetNode) or label.class_name != "QLabel" or not label.object_name:
            continue
        text = caption(doc, label_id)
        if text and text != label.object_name:
            return text
    return ""


def _put_spoken_fast(
    doc: UiDocument,
    found: Dict[str, Tuple[str, bool]],
    buddy_by_target: Dict[str, List[NodeId]],
    name: str,
) -> None:
    """O(1) spoken-name update using the incrementally maintained buddy map."""
    buddy_text = _buddy_caption_for(doc, buddy_by_target, name)
    if buddy_text:
        found[name] = (buddy_text, False)
        return
    ids = doc.by_name(name)
    node = doc.get(ids[0]) if ids else None
    if isinstance(node, WidgetNode):
        if node.id == doc.root.id:
            title = plain_text(text_of(node, "windowTitle"))
            if title and title != name:
                found[name] = (title, False)
                return
        own_caption = caption(doc, node.id)
        if own_caption and own_caption != name:
            found[name] = (own_caption, False)
            return
        row_text = _form_row_caption_for_field(doc, node)
        if row_text:
            found[name] = (row_text, False)
            return
    elif isinstance(node, ActionNode):
        label = plain_text(text_of(node))
        if label and label != name:
            found[name] = (label, False)
            return
    found[name] = (_humanize(name), True)


def _patch_preferred(
    doc: UiDocument,
    cached: Optional[_PreferredEntry],
    revision: object,
    face: object,
    focus: object,
) -> Optional[Tuple[Dict[str, Tuple[str, bool]], Dict[NodeId, str], Dict[str, List[NodeId]]]]:
    """Patch spoken names incrementally for label/buddy edits and structural ops."""
    if cached is None or not isinstance(revision, int) or not isinstance(face, int) or not isinstance(focus, int):
        return None
    old, old_map, old_label_buddy, old_buddy_by_target = cached
    if old[2] != focus:
        return None
    # Bail if any target has >1 buddy label (document-order tie breaking could shift on moves).
    struct_edits: Tuple[Tuple[int, str, object], ...] = ()
    if old[0] != revision:
        fetched = doc.structure_edits_since(old[0])
        if fetched is None:
            return None
        struct_edits = fetched
    face_edits: List[Tuple[int, NodeId, str]] = []
    if old[1] != face:
        raw_face = getattr(doc, "_face_edits", ())
        face_edits = [edit for edit in raw_face if edit[0] > old[1]]
        # If more than 16 face edits landed since cache, the ring buffer overflowed.
        if face - old[1] > len(face_edits):
            return None
    if not struct_edits and not face_edits:
        return None

    found = dict(old_map)
    label_buddy = dict(old_label_buddy)
    buddy_by_target: Dict[str, List[NodeId]] = {k: list(v) for k, v in old_buddy_by_target.items()}
    dirty_names: List[str] = []

    def _mark(target_name: Optional[str]) -> None:
        if target_name and target_name not in dirty_names:
            dirty_names.append(target_name)

    def _drop_buddy(label_id: NodeId) -> None:
        prev = label_buddy.pop(label_id, None)
        if prev is not None:
            bucket = buddy_by_target.get(prev)
            if bucket is not None:
                if label_id in bucket:
                    bucket.remove(label_id)
                if not bucket:
                    buddy_by_target.pop(prev, None)
            _mark(prev)

    def _set_buddy(label_id: NodeId, target: Optional[str]) -> bool:
        _drop_buddy(label_id)
        if not target:
            return True
        bucket = buddy_by_target.get(target)
        if bucket:
            # Two labels targeting the same field depend on document order.
            return False
        label_buddy[label_id] = target
        buddy_by_target[target] = [label_id]
        _mark(target)
        return True

    for _rev, kind, payload in struct_edits:
        if kind == "add":
            added_ids, partners = payload  # type: ignore[misc]
            for node_id in added_ids:
                node = doc.get(node_id)
                if not isinstance(node, WidgetNode):
                    continue
                if node.class_name == "QLabel" and node.object_name:
                    target = buddy_of(doc, node_id)
                    if target and not _set_buddy(node_id, target):
                        return None
                _mark(node.object_name)
            for pname in partners:
                _mark(pname)
        elif kind == "remove":
            removed_ids, removed_names, partners = payload  # type: ignore[misc]
            for rid in removed_ids:
                _drop_buddy(rid)
            for rname in removed_names:
                if not doc.by_name(rname):
                    found.pop(rname, None)
                else:
                    _mark(rname)
            for pname in partners:
                _mark(pname)
        elif kind == "move":
            if any(len(ids) > 1 for ids in buddy_by_target.values()):
                return None
            (partners,) = payload  # type: ignore[misc]
            for pname in partners:
                _mark(pname)
        elif kind == "rename":
            node_id, old_name, new_name, partners = payload  # type: ignore[misc]
            if old_name:
                if not doc.by_name(old_name):
                    found.pop(old_name, None)
                else:
                    _mark(old_name)
            if new_name:
                _mark(new_name)
            # If a buddy label was renamed, its buddy caption fallback may change.
            if node_id in label_buddy:
                _mark(label_buddy[node_id])
            for pname in partners:
                _mark(pname)
        else:
            return None

    for _frev, node_id, prop in face_edits:
        if prop == "buddy":
            node = doc.get(node_id)
            if isinstance(node, WidgetNode) and node.class_name == "QLabel" and node.object_name:
                if not _set_buddy(node_id, buddy_of(doc, node_id)):
                    return None
            else:
                _drop_buddy(node_id)
        elif prop == "text":
            node = doc.get(node_id)
            if isinstance(node, WidgetNode) and node.object_name:
                _mark(node.object_name)
                if node_id in label_buddy:
                    _mark(label_buddy[node_id])
                row_field = _form_row_field_for_label(doc, node)
                if row_field:
                    _mark(row_field)

    for name in dirty_names:
        if doc.by_name(name):
            _put_spoken_fast(doc, found, buddy_by_target, name)
        else:
            found.pop(name, None)
    return (found, label_buddy, buddy_by_target)


def _patch_added_spoken(
    doc: UiDocument,
    found: Dict[str, Tuple[str, bool]],
    added: Tuple[object, ...],
) -> Dict[str, Tuple[str, bool]]:
    """One inserted widget keeps the names already spoken. A new caption wins only when it is first."""
    for node_id in added:
        node = doc.get(node_id)  # type: ignore[arg-type]
        if not isinstance(node, WidgetNode) or not node.object_name:
            continue
        name = node.object_name
        text = caption(doc, node.id)
        shown = text if text and text != name else ""
        buddy = buddy_of(doc, node.id)
        if buddy and shown:
            current = found.get(buddy)
            if current is None or current[0] != shown:
                source = ""
                for label_id, field in form_row_pairs(doc):
                    if field == buddy:
                        label = doc.get(label_id)
                        source = label.object_name if isinstance(label, WidgetNode) else ""
                        break
                if _label_before(doc, name, source):
                    found[buddy] = (shown, False)
        if shown:
            found[name] = (shown, False)
        else:
            found[name] = (_humanize(name), True)
    return found


def _label_before(doc: UiDocument, name: str, other: str) -> bool:
    if not other or other == name:
        return True
    for node in doc.iter_preorder():
        if not isinstance(node, WidgetNode):
            continue
        if node.object_name == name:
            return True
        if node.object_name == other:
            return False
    return True


def _put_spoken(doc: UiDocument, found: Dict[str, Tuple[str, bool]], name: str) -> None:
    shown = display_name(doc, name)
    if shown and shown != name:
        found[name] = (shown, False)
        return
    for label_id, field in form_row_pairs(doc):
        if field != name:
            continue
        text = caption(doc, label_id)
        label = doc.get(label_id)
        own = label.object_name if isinstance(label, WidgetNode) else ""
        if text and text != own:
            found[name] = (text, False)
            return
        break
    found[name] = (_humanize(name), True)


def _split_name(name: str) -> str:
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)
    if not parts:
        return name
    return " ".join(part.lower() for part in parts)


def behavior_text(doc: UiDocument, env: Optional[FormulaEnv] = None) -> Tuple[Sentence, ...]:
    """STATE, then CHECKS, then EVENTS. Empty sections are left out. Numbers run through."""
    base = env if env is not None else env_for(doc, None, QtClassTable.shared())
    spoken = _speaking(doc, base)
    displays = {name: spoken_display(doc, name) for name in spoken.widgets}
    pending: List[Tuple[str, str]] = []
    pending.extend(_state(doc, spoken, displays))
    pending.extend(_checks(doc, displays))
    pending.extend(_events(doc, spoken, displays))
    return tuple(
        Sentence(index, section, text) for index, (section, text) in enumerate(pending, start=1)
    )


def page_text(sentences: Sequence[Sentence]) -> str:
    """The copy and print text. Section titles, a blank line, then ``N. text``."""
    lines: List[str] = []
    last = ""
    for sentence in sentences:
        if sentence.section != last:
            if lines:
                lines.append("")
            lines.append(sentence.section)
            lines.append("")
            last = sentence.section
        lines.append("%d. %s" % (sentence.number, sentence.text))
    return "\n".join(lines)


def _speaking(doc: UiDocument, env: FormulaEnv) -> FormulaEnv:
    widgets = {}
    for name, facts in env.widgets.items():
        widgets[name] = replace(facts, display=spoken_display(doc, name))
    return replace(env, widgets=widgets)


def _humanize(name: str) -> str:
    text = name
    for suffix in _SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", text)
    if not parts:
        return name
    words = [parts[0][:1].upper() + parts[0][1:].lower()]
    words.extend(part.lower() for part in parts[1:])
    return " ".join(words)


def _stored(node: object, key: str) -> Optional[str]:
    try:
        value = node.value(key)  # type: ignore[attr-defined]
    except Exception:
        return None
    if isinstance(value, (StringValue, CStringValue)):
        return value.text
    return None


def _speak_formula(text: str, env: FormulaEnv, kind: str) -> str:
    return speak_text(text, env, kind)


def _state(doc: UiDocument, env: FormulaEnv, displays: Dict[str, str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for node in doc.iter_preorder():
        if not isinstance(node, WidgetNode) or not node.object_name:
            continue
        display = displays.get(node.object_name, node.object_name)
        for key in FORMULA_KEYS:
            text = _stored(node, key)
            if text is None or not text.strip():
                continue
            spoken = _speak_formula(text, env, _KINDS.get(key, "value"))
            template = _WRAPS.get(key)
            if spoken and template is not None:
                sentence = template % (display, spoken)
            else:
                sentence = "%s is calculated as `%s`." % (display, text.strip())
            found.append(("STATE", sentence))
    return found


def _checks(doc: UiDocument, displays: Dict[str, str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for node in doc.iter_preorder():
        if not isinstance(node, WidgetNode) or not node.object_name:
            continue
        text = _stored(node, "cbcsValidate")
        if text is None or not text.strip():
            continue
        read = read_checks(text)
        display = displays.get(node.object_name, node.object_name)
        for check in read.checks:
            found.append(("CHECKS", _check_sentence(display, check)))
    return found


def _check_sentence(display: str, check: object) -> str:
    message = str(getattr(check, "message", "") or "").strip()
    if isinstance(check, Required):
        sentence = "%s is required." % display
    elif isinstance(check, Preset):
        sentence = "%s must be a valid %s." % (display, check.name)
    elif isinstance(check, Range):
        sentence = "%s must be in range." % display
    elif isinstance(check, Length):
        sentence = "%s must be the right length." % display
    elif isinstance(check, Pattern):
        sentence = "%s must match the pattern." % display
    elif isinstance(check, OneOf):
        sentence = "%s must be one of the allowed values." % display
    elif isinstance(check, FormulaCheck):
        sentence = "%s must pass its check." % display
    elif isinstance(check, Unique):
        sentence = "%s must be unique." % display
    else:
        sentence = "%s must pass its check." % display
    if not message:
        return sentence
    if not message.endswith("."):
        message = "%s." % message
    return "%s %s" % (sentence, message)


def _events(doc: UiDocument, env: FormulaEnv, displays: Dict[str, str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    classes = QtClassTable.shared()
    for state in read_events(doc):
        display = displays.get(state.sender, state.sender)
        chain = _chain(doc, state.sender, classes)
        clause = event_clause(state.signal_name, chain, display)
        parts: List[str] = []
        for step in state.steps:
            target = step.target or doc.root.object_name
            named = displays.get(target, target)
            words = step_words(
                step,
                named,
                is_form=target == doc.root.object_name,
                target_chain=_chain(doc, target, classes),
            )
            piece = _mid_sentence(words)
            if step.when and step.when.strip():
                spoken = _speak_formula(step.when, env, "condition")
                extra = spoken if spoken else "`%s`" % step.when.strip()
                piece = "%s, only if %s" % (piece, extra)
            parts.append(piece)
        if not parts:
            continue
        found.append(("EVENTS", "When %s, %s." % (clause, _join_steps(parts))))
    return found


def _mid_sentence(words: str) -> str:
    """Step words sit after 'When …,'. The first letter drops, and so does an empty call."""
    text = words.strip()
    if text.endswith("()"):
        text = text[:-2].rstrip()
    if not text:
        return ""
    return text[0].lower() + text[1:]


def _join_steps(parts: Sequence[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    return "%s, then %s" % (", ".join(parts[:-1]), parts[-1])


def _chain(doc: UiDocument, name: str, classes: QtClassTable) -> Tuple[str, ...]:
    found = doc.by_name(name)
    node = doc.get(found[0]) if found else None
    class_name = str(getattr(node, "class_name", "") or "").rsplit(".", 1)[-1]
    if not class_name:
        return ()
    return class_chain(classes, class_name)


__all__ = ["Sentence", "behavior_text", "page_text", "spoken_display"]
