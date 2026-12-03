"""Form Builder outline pane widget and tree gesture wiring."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from app.qt.QtCore import QEvent, QItemSelectionModel, QMimeData, QObject, QPoint, QRect, QSize, Qt, QTimer
from app.qt.QtGui import QBrush, QColor, QDrag
from app.qt.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from app.qt.qt_compat import enum_value, event_pos

from app.features.form_builder.engine.commands.base import CommandRejected
from app.features.form_builder.engine.commands.catalog_ext.drop import InsertFormRow
from app.features.form_builder.engine.commands.drop_plan import auto_commands, auto_target
from app.features.form_builder.engine.commands.participants import default_registry
from app.features.form_builder.engine.ids import NodeId
from app.features.form_builder.engine.query.drop_target import (
    CENTRAL_NOTE,
    AcceptedDrop,
    DropPayload,
    NoDrop,
    OutlineRow,
    RefusedDrop,
    blocked_ids,
    central_redirect,
    resolve_outline,
)
from app.features.form_builder.engine.query.outline import (
    ConfirmGesture,
    DropGesture,
    FilterGesture,
    InPageSlot,
    InsertGesture,
    KeyGesture,
    OutlineCursor,
    OutlineForest,
    OutlineWorld,
    RenameGesture,
    captions_touched,
    claims_key,
    filter_mask,
    layout_row,
    outline_mode,
    patch_captions,
    patch_structure,
    plan,
    project,
)
from app.features.form_builder.engine.query.selection import SelectionSource
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.document import UiDocument
from app.features.form_builder.engine.ui4.nodes import WidgetNode
from app.features.form_builder.integration.canvas import _drop_payload
from app.features.form_builder.integration.chrome import chrome_for
from app.features.form_builder.integration.outline_bind import key_gesture, perform
from app.features.form_builder.integration.toast import CommandToast, ToastNote, undo_matches
from app.features.form_builder.integration.toolbar import (
    _NAME_ROW_PX,
    _button,
    _control_name,
    _glyph_icon,
    _paint_glyph,
    _policy,
    _strong,
    _tool,
    _transparent,
)
from app.features.form_builder.qtside.canvas.core.gesture import (
    EditTextAsked,
    HoverFrom,
    PlaceAsked,
    PlaceDrop,
    PlaceHover,
)
from app.features.form_builder.qtside.canvas.core.palette import (
    MIME_INSERT,
    MIME_NODE,
    fragment_for,
    tile_for,
)
from app.features.form_builder.qtside.canvas.core.space import CanvasPoint
from app.features.form_builder.qtside.insert.catalog import in_sentence, load_catalog
from app.features.form_builder.qtside.insert.delegate import ROW_ROLE, EntryDelegate
from app.features.form_builder.qtside.insert.rows import ENTRY, Row, quick_rows
from app.features.form_builder.qtside.outline.delegate import (
    CAPTION,
    EXTRA,
    FAINT,
    GLYPH,
    OWNER,
    PROBLEM,
    TONE,
    OutlineRowDelegate,
    polish_outline_tree,
)
from app.features.form_builder.qtside.outline.friendly import friendly_of
from app.features.form_builder.qtside.outline.glyphs import glyph_for
from app.features.form_builder.qtside.outline.methods import window_methods
from app.features.form_builder.qtside.theme.chrome import popover_style, scrollbar_qss
from app.features.form_builder.qtside.theme.metrics import ICON, ICON_BUTTON_HEADER, ROW, S1, S2
from app.features.form_builder.qtside.theme.section_header import SectionHeader
from app.shell.theme_tokens import ShellThemeTokens

logger = logging.getLogger(__name__)


def _is_leave(event: QEvent) -> bool:
    return event.type() == getattr(getattr(QEvent, "Type", QEvent), "Leave")


def _event_kind(event: QEvent) -> str:
    kind = event.type()
    name = getattr(kind, "name", None)
    if isinstance(name, str) and name:
        return name
    return str(kind).rsplit(".", 1)[-1]


def _drag_mime(event: QEvent) -> bool:
    mime = getattr(event, "mimeData", lambda: None)()
    if mime is None:
        return False
    return bool(mime.hasFormat(MIME_INSERT) or mime.hasFormat(MIME_NODE))


class OutlinePane(QWidget):
    """Read-only structure tree. Selection is written to the session."""

    def __init__(
        self,
        on_pick: Callable[[NodeId], None],
        on_collapsed: Callable[[bool], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("formBuilder.outline")
        self._on_pick = on_pick
        self._on_collapsed = on_collapsed
        self._blocked = False
        self._quiet_focus = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(S1)
        self.header = SectionHeader(
            self,
            "Outline",
            collapsible=True,
            object_name="formBuilder.sectionHeader",
            accessible_name="Outline",
        )
        self.header.toggled.connect(lambda expanded: self._collapse_from_header(not expanded))
        self._add_button = self.header.add_action(
            "plus",
            "Insert a widget",
            "Insert a widget",
            "formBuilder.sectionExtra",
        )
        self._add_button.clicked.connect(self._open_insert)
        self._find_button = self.header.add_action(
            "search",
            "Find a widget",
            "Find a widget",
            "formBuilder.sectionExtra",
        )
        self._find_button.clicked.connect(self._open_filter)
        layout.addWidget(self.header)
        from app.features.form_builder.qtside.theme.search_field import search_line

        self._filter = search_line(self, "Find a widget", "formBuilder.outlineFilter")
        self._filter.textChanged.connect(self._filter_edited)
        self._filter.hide()
        layout.addWidget(self._filter)
        self._empty = QWidget(self)
        self._empty.setObjectName("formBuilder.outlineEmptyRow")
        empty_row = QHBoxLayout(self._empty)
        empty_row.setContentsMargins(8, 4, 8, 4)
        self._empty_label = QLabel(self._empty)
        self._empty_label.setObjectName("formBuilder.outlineEmpty")
        self._empty_label.setWordWrap(True)
        empty_row.addWidget(self._empty_label, 1)
        clear = QPushButton("Clear", self._empty)
        clear.setObjectName("formBuilder.outlineClear")
        clear.clicked.connect(self._clear_filter)
        empty_row.addWidget(clear)
        self._empty.hide()
        layout.addWidget(self._empty)
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("formBuilder.structure")
        self.tree.setAccessibleName("Form structure")
        self.tree.setHeaderHidden(True)
        self.tree.header().setStretchLastSection(True)
        scroll_off = getattr(getattr(Qt, "ScrollBarPolicy", Qt), "ScrollBarAlwaysOff")
        self.tree.setHorizontalScrollBarPolicy(scroll_off)
        # Rows share one height. Qt then skips a per-item height walk on scroll and reorder.
        self.tree.setUniformRowHeights(True)
        self.tree.setFocusPolicy(_strong())
        elide = getattr(getattr(Qt, "TextElideMode", Qt), "ElideRight")
        self.tree.setTextElideMode(elide)
        self._delegate = OutlineRowDelegate(self.tree)
        self.tree.setItemDelegate(self._delegate)
        polish_outline_tree(self.tree, self._delegate)
        triggers = getattr(self.tree, "EditTrigger", type(self.tree))
        self.tree.setEditTriggers(getattr(triggers, "NoEditTriggers", 0))
        mode = getattr(self.tree, "SelectionMode", type(self.tree))
        self.tree.setSelectionMode(getattr(mode, "ExtendedSelection"))
        self.tree.currentItemChanged.connect(self._current_changed)
        self.tree.itemExpanded.connect(lambda item: self._note_expanded(item, True))
        self.tree.itemCollapsed.connect(lambda item: self._note_expanded(item, False))
        self.tree.itemDoubleClicked.connect(self._rename_item)
        self.tree.setMouseTracking(True)
        self.tree.viewport().setMouseTracking(True)
        self.tree.itemEntered.connect(self._item_entered)
        self.tree.setDragEnabled(True)
        self.tree.setAcceptDrops(True)
        self.tree.viewport().setAcceptDrops(True)
        self.tree.viewport().installEventFilter(self)
        self.tree.installEventFilter(self)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu_requested)
        layout.addWidget(self.tree, 1)
        self._collapsed = False
        self._hover: Optional[NodeId] = None
        self._hover_fill = ""
        self._rows: Dict[int, QTreeWidgetItem] = {}
        self._current_item: Optional[QTreeWidgetItem] = None
        self._send_hover: Optional[Callable[[HoverFrom], None]] = None
        self._open_menu: Optional[Callable[[NodeId, QPoint], None]] = None
        self._post: Optional[Callable[[object], None]] = None
        self._payload: Optional[Callable[[], Optional[DropPayload]]] = None
        self._document: Optional[UiDocument] = None
        self._press: Optional[QPoint] = None
        self._drop_line = QFrame(self.tree.viewport())
        self._drop_line.setObjectName("formBuilder.outlineDrop")
        self._drop_line.setFixedHeight(2)
        self._drop_color = ""
        self._paint_drop_line()
        self._drop_line.hide()
        self._spring = QTimer(self)
        self._spring.setSingleShot(True)
        self._spring.setInterval(600)
        self._spring.timeout.connect(self._expand_hovered)
        self._spring_item: Optional[QTreeWidgetItem] = None
        self._mount_outline_tools()

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.tree.setVisible(not collapsed)

    def set_drop_bridge(
        self,
        post: Callable[[object], None],
        payload: Callable[[], Optional[DropPayload]],
    ) -> None:
        self._post = post
        self._payload = payload

    def rebuild(self, document: UiDocument, selected: Optional[NodeId]) -> None:
        # New items: an open editor would sit over a row that is gone.
        self.finish_rename()
        self._document = document
        previous = self._forest
        self._forest = project(document, self._problem_ids(), friendly_of)
        self._revision = document.revision
        self._install(self._forest, previous)
        self.show_current(selected)
        self._paint_row(self._hover)

    def patch_rows(
        self,
        document: UiDocument,
        selected: Optional[NodeId],
        touched: Sequence[NodeId],
    ) -> None:
        """Update caption fields on ``touched`` rows. Other items stay the same objects."""
        self._document = document
        forest = self._forest
        if forest is None:
            self.rebuild(document, selected)
            return
        nodes = tuple(touched)
        if not nodes:
            self._revision = document.revision
            self.show_current(selected)
            return
        patch_captions(forest, document, nodes, self._problem_ids(), friendly_of)
        self._revision = document.revision
        states = self._filter_states(forest)
        for node in nodes:
            row = forest.row(node)
            item = self._rows.get(int(node))
            if row is None or item is None:
                if document.contains(node) and row is not None:
                    self.rebuild(document, selected)
                    return
                continue
            self._write_item(item, row, states)
        self.show_current(selected)

    def apply_change(self, document: UiDocument, selected: Optional[NodeId], change: object) -> None:
        """Patch rows for one ChangeSet. Only open and replace rebuild (CONTRACTS 12)."""
        mode = outline_mode(change, document) if change is not None else "rebuild"  # type: ignore[arg-type]
        if mode == "structure" and self._forest is not None:
            self.patch_structure(document, selected, change)
        elif mode == "captions":
            self.patch_rows(document, selected, captions_touched(change, document))  # type: ignore[arg-type]
        elif mode == "keep" and self._forest is not None:
            # Captions and structure did not change. Re-selecting the current
            # row repaints every visible outline row.
            self._document = document
            self._revision = document.revision
            current_item = None if selected is None else self._rows.get(int(selected))
            if current_item is not self._current_item:
                self.show_current(selected)
        else:
            self.rebuild(document, selected)

    def patch_structure(self, document: UiDocument, selected: Optional[NodeId], change: object) -> None:
        """Insert, take and move only the rows ``change`` touched. Untouched items stay put."""
        forest = self._forest
        if forest is None:
            self.rebuild(document, selected)
            return
        patch = patch_structure(forest, document, change, self._problem_ids(), friendly_of)  # type: ignore[arg-type]
        if patch is None:
            self.rebuild(document, selected)
            return
        # Rows shift under an open editor: end the rename like a rebuild does.
        self.finish_rename()
        self._document = document
        self._revision = document.revision
        self._blocked = True
        try:
            for node in patch.taken:
                item = self._rows.get(int(node))
                if item is not None:
                    self._take(item)
            for node in patch.dropped:
                self._rows.pop(int(node), None)
                self._closed.discard(node)
            states = self._filter_states(forest)
            role = int(getattr(Qt, "UserRole"))
            for node in patch.created:
                item = QTreeWidgetItem()
                item.setData(0, role, int(node))
                self._rows[int(node)] = item
                row = forest.row(node)
                if row is not None:
                    self._write_item(item, row, states)
            for node in patch.rewritten:
                item = self._rows.get(int(node))
                row = forest.row(node)
                if item is not None and row is not None:
                    self._write_item(item, row, states)
            root = self.tree.invisibleRootItem()
            for parent, node, index in patch.placed:
                holder = root if parent is None else self._rows.get(int(parent))
                item = self._rows.get(int(node))
                if holder is None or item is None:
                    raise LookupError(node)
                # Qt ignores insertChild for an item that still has a parent.
                holder.insertChild(min(index, holder.childCount()), item)
            for _parent, node, _index in patch.placed:
                self._restore_expansion(forest, node)
        except LookupError:
            self._blocked = False
            self.rebuild(document, selected)
            return
        self._blocked = False
        if self._filter_text:
            self._apply_empty(filter_mask(forest, self._filter_text))
        self.show_current(selected)
        self._reselect()

    def _filter_states(self, forest: OutlineForest) -> Dict[NodeId, str]:
        """Row filter states. Empty means every row matches, which costs nothing to know."""
        if not self._filter_text:
            return {}
        return dict(filter_mask(forest, self._filter_text).state)

    def _restore_expansion(self, forest: OutlineForest, node: NodeId) -> None:
        """A taken item forgets that it and its children were open. O(subtree)."""
        for each in forest.subtree(node):
            item = self._rows.get(int(each))
            if item is None or item.childCount() == 0:
                continue
            opened = each not in self._closed
            if item.isExpanded() != opened:
                item.setExpanded(opened)

    def _reselect(self) -> None:
        """Re-mark selected rows a take/insert unselected. O(selection)."""
        session = self._session
        if session is None:
            return
        self._blocked = True
        for node in session.selection.state.ids:
            item = self._rows.get(int(node))
            if item is not None and not item.isSelected():
                item.setSelected(True)
        self._blocked = False

    def show_current(self, selected: Optional[NodeId]) -> None:
        """Move the current row. Does not rebuild the tree."""
        if selected is None:
            item = None
        else:
            item = self._rows.get(int(selected))
            if item is None:
                return
        previous = self._current_item
        if item is previous and (item is None or item.isSelected()) and self._highlight_matches(item):
            return
        self._blocked = True
        scrolling = self.tree.hasAutoScroll()
        self.tree.setAutoScroll(False)
        try:
            if item is None:
                self.tree.setCurrentItem(None)
                self.tree.clearSelection()
            else:
                command = getattr(QItemSelectionModel, "SelectionFlag", QItemSelectionModel)
                ids = () if (self._session is None or self._session.disposed) else self._session.selection.state.ids
                if len(ids) > 1:
                    flags = getattr(command, "Current") | getattr(command, "Rows")
                    self.tree.setCurrentItem(item, 0, flags)
                    for node in ids:
                        row = self._rows.get(int(node))
                        if row is not None and not row.isSelected():
                            row.setSelected(True)
                else:
                    flags = getattr(command, "ClearAndSelect") | getattr(command, "Rows")
                    self.tree.setCurrentItem(item, 0, flags)
            self._current_item = item
        finally:
            self.tree.setAutoScroll(scrolling)
            self._blocked = False
        self.tree.viewport().update()
        if item is not None:
            # Reveal after the frame: the row test runs the tree's pending
            # layout, which must not sit inside the select itself.
            self._reveal_item = item
            QTimer.singleShot(0, self._reveal_current)

    def _highlight_matches(self, item: object) -> bool:
        """True when the tree lights exactly the selected rows, so no stale row stays lit."""
        if item is None:
            return True
        ids = () if (self._session is None or self._session.disposed) else self._session.selection.state.ids
        lit = self.tree.selectedItems()
        return len(lit) == max(len(ids), 1)

    def _reveal_current(self) -> None:
        """Scroll the current row into view only when it is off screen."""
        item = getattr(self, "_reveal_item", None)
        self._reveal_item = None
        if item is None or item is not self._current_item:
            return
        try:
            row = self.tree.visualItemRect(item)
        except RuntimeError:
            return
        if row.isValid() and self.tree.viewport().rect().contains(row):
            return
        self.tree.scrollToItem(item)

    def patch_labels(self, document: UiDocument, selected: Optional[NodeId]) -> None:
        forest = self._forest
        nodes = () if forest is None else tuple(row.node for row in forest.rows)
        self.patch_rows(document, selected, nodes)

    def set_hover_target(self, send: Callable[[HoverFrom], None]) -> None:
        self._send_hover = send

    def set_menu_target(self, open_menu: Callable[[NodeId, QPoint], None]) -> None:
        """``open_menu(node, at)`` runs for a right click or a menu key on a row. ``at`` is global."""
        self._open_menu = open_menu

    def request_menu(self) -> None:
        """The context menu of the current row, beside that row."""
        item = self.tree.currentItem()
        if item is not None:
            self._menu_requested(self.tree.visualItemRect(item).center())

    def set_hover_fill(self, color: str) -> None:
        self._hover_fill = color
        self.tree.setProperty("cbcsHoverFill", color)
        self.tree.viewport().setProperty("cbcsHoverFill", color)
        self._delegate.note_hover(None if self._hover is None else int(self._hover), color)
        self._paint_row(self._hover)

    def set_drop_color(self, color: str) -> None:
        self._drop_color = color
        self._paint_drop_line()

    def set_hover(self, node: Optional[NodeId]) -> None:
        previous = self._hover
        self._hover = node
        mark = None if node is None else int(node)
        self.tree.setProperty("cbcsHover", 0 if mark is None else mark)
        self.tree.viewport().setProperty("cbcsHover", 0 if mark is None else mark)
        self._delegate.note_hover(mark, self._hover_fill)
        if previous != node:
            self._paint_row(previous)
            self._paint_row(node)
        self.tree.viewport().repaint()

    def hover_node(self) -> Optional[NodeId]:
        return self._hover

    def _start_row_drag(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        raw = item.data(0, getattr(Qt, "UserRole"))
        if raw is None:
            return
        drag = QDrag(self.tree)
        mime = QMimeData()
        mime.setData(MIME_NODE, str(int(raw)).encode("utf-8"))
        drag.setMimeData(mime)
        action = getattr(getattr(Qt, "DropAction", Qt), "MoveAction")
        starter = getattr(drag, "exec", None) or getattr(drag, "exec_")
        starter(action)
        self._finish_drag()

    def _finish_drag(self) -> None:
        self._drop_line.hide()
        self._spring.stop()
        self._spring_item = None
        post = self._post
        if post is not None:
            post(PlaceDrop(CanvasPoint(0, 0), True, None, True))

    def _arm_row_spring(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if item is not None and not item.isExpanded() and item.childCount():
            if item is not self._spring_item:
                self._spring_item = item
                self._spring.start()
            return
        self._spring.stop()
        self._spring_item = None

    def _paint_drop_line(self, into: bool = False) -> None:
        color = self._drop_color or self.tree.palette().highlight().color().name()
        if into:
            self._drop_line.setStyleSheet(
                "QFrame#formBuilder\\.outlineDrop { background: transparent; border: 2px solid %s; }" % color
            )
            return
        self._drop_line.setStyleSheet(
            "QFrame#formBuilder\\.outlineDrop { background: %s; border: none; }" % color
        )

    def _show_line(self, target: object) -> None:
        if not isinstance(target, AcceptedDrop):
            self._drop_line.hide()
            return
        rect = target.indicator.rect
        into = bool(target.indicator.dashed)
        height = max(rect.height, 2)
        self._paint_drop_line(into)
        self._drop_line.setFixedHeight(height)
        self._drop_line.setGeometry(rect.x, rect.y, max(rect.width, 1), height)
        self._drop_line.show()
        self._drop_line.raise_()
        if target.sentence:
            self.report(target.sentence)

    def _expand_hovered(self) -> None:
        item = self._spring_item
        if item is not None:
            item.setExpanded(True)

    def _post_outside(self) -> None:
        post = self._post
        if post is not None:
            post(PlaceHover(CanvasPoint(0, 0), True, None, True))

    def _ensure_placing(self, event: QEvent, pos: QPoint) -> None:
        payload_of = self._payload
        if payload_of is not None and payload_of() is not None:
            return
        doc = self._document
        post = self._post
        if doc is None or post is None:
            return
        parsed = _drop_payload(event, doc)
        if parsed is None:
            return
        body, key, fragment = parsed
        post(PlaceAsked(CanvasPoint(pos.x(), pos.y()), body, key, fragment))

    def _post_target(self, pos: QPoint, drop: bool) -> None:
        post = self._post
        if post is None:
            return
        self._arm_row_spring(pos)
        if drop and self._deliver_page_drop(pos):
            self._drop_line.hide()
            return
        target = self._outline_target(pos)
        point = CanvasPoint(pos.x(), pos.y())
        if drop:
            post(PlaceDrop(point, True, target, False, False))  # type: ignore[arg-type]
            self._drop_line.hide()
            return
        self._show_line(target)
        post(PlaceHover(point, True, target, False, False))

    def _outline_rows(self) -> Tuple[OutlineRow, ...]:
        rows = []
        for node_id, item in self._rows.items():
            if item.isHidden():
                continue
            visual = self.tree.visualItemRect(item)
            if visual.height() <= 0:
                continue
            depth = 0
            forest = self._forest
            if forest is not None:
                found = forest.row(NodeId(int(node_id)))
                if found is not None:
                    depth = found.depth
            rows.append(
                OutlineRow(
                    NodeId(int(node_id)),
                    visual.y(),
                    visual.height(),
                    max(visual.width(), 1),
                    visual.x(),
                    depth,
                )
            )
        return tuple(rows)

    def _outline_target(self, pos: QPoint) -> object:
        doc = self._document
        payload_of = self._payload
        if doc is None or payload_of is None:
            return NoDrop()
        payload = payload_of()
        if payload is None:
            return NoDrop()
        return resolve_outline(
            doc,
            self._outline_rows(),
            pos.y(),
            payload,
            blocked_ids(doc, payload.source_ids),
            x=pos.x(),
        )

    def hit_global(self, global_pos: QPoint) -> Optional[object]:
        viewport = self.tree.viewport()
        if not viewport.isVisible():
            return None
        local = viewport.mapFromGlobal(global_pos)
        if not viewport.rect().contains(local):
            self._drop_line.hide()
            self._spring.stop()
            return None
        target = self._outline_target(local)
        self._show_line(target)
        return target

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = _event_kind(event)
        if kind == "FocusOut" and watched is getattr(self, "_editor", None) and _leaves_for_good(event):
            self.end_rename()
            return False
        if kind == "ShortcutOverride" and self._claim_override(watched, event):
            event.accept()
            return True
        if kind == "FocusIn" and watched is self.tree:
            session = self._session
            if session is not None and session.disposed:
                return False
            if session is None or not session.selection.state.ids:
                # Qt marks the first row when a visible tree gains focus.
                # Opening a form focuses this tree, and that row is not a choice.
                self._quiet_focus = True
                QTimer.singleShot(0, self._drop_unasked_current)
        if kind == "KeyPress":
            confirm = getattr(self, "_confirm", None)
            if (
                confirm is not None
                and watched in (confirm, getattr(self, "_delete_button", None), getattr(self, "_cancel_button", None))
                and self._on_confirm_key(event)
            ):
                return True
            if watched is self.tree and self._on_tree_key(event):
                return True
            if watched is self._editor and self._on_editor_key(event):
                return True
            if watched is self._filter and self._on_filter_key(event):
                return True
            if watched is self._insert_list and self._on_insert_key(event):
                return True
            if watched is self._insert_filter and self._on_quick_filter_key(event):
                return True
        if watched is not self.tree.viewport():
            return super().eventFilter(watched, event)
        kind = _event_kind(event)
        if kind == "Resize" and self._renaming is not None:
            # A scrollbar that appears (the error row grew) narrows the viewport: refit.
            self._refit_rename()
        if kind == "Leave":
            self._announce_hover(None)
            self._press = None
        elif kind == "MouseButtonPress":
            self._press = event_pos(event)
            self._remember_click_mods(event)
        elif kind == "MouseButtonRelease":
            self._remember_click_mods(event)
        elif kind == "MouseMove" and self._press is not None:
            pos = event_pos(event)
            if abs(pos.x() - self._press.x()) + abs(pos.y() - self._press.y()) >= 8:
                self._start_row_drag(self._press)
                self._press = None
                return True
        elif kind == "DragEnter" and _drag_mime(event):
            event.acceptProposedAction()  # type: ignore[attr-defined]
            pos = event_pos(event)
            self._ensure_placing(event, pos)
            self._post_target(pos, False)
            return True
        elif kind == "DragMove" and _drag_mime(event):
            event.acceptProposedAction()  # type: ignore[attr-defined]
            self._post_target(event_pos(event), False)
            return True
        elif kind == "Drop" and _drag_mime(event):
            event.acceptProposedAction()  # type: ignore[attr-defined]
            self._drop_line.hide()
            self._post_target(event_pos(event), True)
            return True
        elif kind == "DragLeave":
            self._drop_line.hide()
            self._spring.stop()
            self._post_outside()
        return super().eventFilter(watched, event)

    def show_for_design(self) -> None:
        self.tree.setVisible(not self._collapsed)

    def _toggle(self) -> None:
        self.header.click()

    def _collapse_from_header(self, collapsed: bool) -> None:
        self.set_collapsed(collapsed)
        self._on_collapsed(self._collapsed)

    def _menu_requested(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        raw = None if item is None else item.data(0, getattr(Qt, "UserRole"))
        if raw is None or self._open_menu is None:
            return
        self._open_menu(NodeId(int(raw)), self.tree.viewport().mapToGlobal(pos))

    def _item_entered(self, item: QTreeWidgetItem, _column: int) -> None:
        raw = item.data(0, getattr(Qt, "UserRole"))
        if raw is None:
            return
        self._announce_hover(NodeId(int(raw)))

    def _announce_hover(self, node: Optional[NodeId]) -> None:
        send = self._send_hover
        if send is None:
            return
        send(HoverFrom(node))

    def _paint_row(self, node: Optional[NodeId]) -> None:
        if node is None:
            return
        item = self._rows.get(int(node))
        if item is None:
            return
        hovered = self._hover is not None and int(node) == int(self._hover) and bool(self._hover_fill)
        item.setBackground(0, QBrush(QColor(self._hover_fill)) if hovered else QBrush())

    def _drop_unasked_current(self) -> None:
        self._quiet_focus = False
        session = self._session
        if session is not None and (session.disposed or session.selection.state.ids):
            return
        if self.tree.currentItem() is None:
            return
        self._blocked = True
        self.tree.setCurrentItem(None)
        self.tree.clearSelection()
        self._current_item = None
        self._blocked = False

    def _pointer_down(self) -> bool:
        if getattr(self, "_press", None) is not None:
            return True
        return bool(int(enum_value(QApplication.mouseButtons())))

    def _current_changed(self, current: Optional[QTreeWidgetItem], _previous: object) -> None:
        if self._quiet_focus:
            # A click is a choice. Qt's focus mark is not.
            if not self._pointer_down():
                self._drop_unasked_current()
                return
            self._quiet_focus = False
        if self._blocked or current is None:
            return
        raw = current.data(0, getattr(Qt, "UserRole"))
        if raw is None:
            return
        if self._renaming is not None and int(raw) != int(self._renaming):
            self.end_rename()
        if self._mod_down("ShiftModifier"):
            self._select_span(_previous, current)
            return
        if self._mod_down("ControlModifier") or self._mod_down("MetaModifier"):
            self._toggle_row(current)
            return
        self._on_pick(NodeId(int(raw)))

    def _remember_click_mods(self, event: object) -> None:
        mods = getattr(event, "modifiers", None)
        self._click_mods = int(enum_value(mods())) if callable(mods) else 0

    def _mod_down(self, name: str) -> bool:
        mods = int(enum_value(QApplication.keyboardModifiers())) | int(self._click_mods)
        return bool(mods & int(enum_value(getattr(Qt, name))))

    def _select_span(self, previous: object, current: QTreeWidgetItem) -> None:
        items = self._visible_items()
        try:
            start = items.index(previous) if isinstance(previous, QTreeWidgetItem) else 0
            end = items.index(current)
        except ValueError:
            self._publish_tree_selection()
            return
        low, high = (start, end) if start <= end else (end, start)
        chosen = items[low : high + 1]
        self._blocked = True
        try:
            self.tree.clearSelection()
            for item in chosen:
                item.setSelected(True)
            command = getattr(QItemSelectionModel, "SelectionFlag", QItemSelectionModel)
            flags = getattr(command, "Current") | getattr(command, "Rows")
            self.tree.setCurrentItem(current, 0, flags)
            self._current_item = current
        finally:
            self._blocked = False
        self._publish_tree_selection()

    def _toggle_row(self, current: QTreeWidgetItem) -> None:
        session = self._session
        if session is None:
            return
        role = int(getattr(Qt, "UserRole"))
        raw = current.data(0, role)
        if raw is None:
            return
        node = NodeId(int(raw))
        ids = [item for item in session.selection.state.ids if int(item) != int(node)]
        if len(ids) == len(session.selection.state.ids):
            ids.append(node)
        self._blocked = True
        try:
            self.tree.clearSelection()
            for each in ids:
                row = self._rows.get(int(each))
                if row is not None:
                    row.setSelected(True)
            command = getattr(QItemSelectionModel, "SelectionFlag", QItemSelectionModel)
            flags = getattr(command, "Current") | getattr(command, "Rows")
            self.tree.setCurrentItem(current, 0, flags)
            self._current_item = current
        finally:
            self._blocked = False
        if ids:
            session.selection.set(tuple(ids), current=node if node in ids else ids[-1], source=SelectionSource.OUTLINE)
        else:
            session.selection.set((), source=SelectionSource.OUTLINE)

    def _visible_items(self) -> List[QTreeWidgetItem]:
        found: List[QTreeWidgetItem] = []

        def walk(item: QTreeWidgetItem) -> None:
            if item.isHidden():
                return
            found.append(item)
            if not item.isExpanded():
                return
            for index in range(item.childCount()):
                child = item.child(index)
                if child is not None:
                    walk(child)

        for index in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(index)
            if top is not None:
                walk(top)
        return found

    def _publish_tree_selection(self) -> None:
        session = self._session
        if session is None:
            return
        role = int(getattr(Qt, "UserRole"))
        ids = []
        for item in self.tree.selectedItems():
            raw = item.data(0, role)
            if raw is not None:
                ids.append(NodeId(int(raw)))
        if not ids:
            return
        current_item = self.tree.currentItem()
        current = ids[-1]
        if current_item is not None:
            raw = current_item.data(0, role)
            if raw is not None:
                current = NodeId(int(raw))
        session.selection.set(tuple(ids), current=current, source=SelectionSource.OUTLINE)

    def _mount_outline_tools(self) -> None:
        self._session: Optional[FormSession] = None
        self._place: Optional[Callable[[str], None]] = None
        self._preview: Optional[Callable[[Optional[str]], None]] = None
        self._status: Optional[Callable[[str], None]] = None
        self._forest: Optional[OutlineForest] = None
        self._revision = -1
        self._closed: Set[NodeId] = set()
        self._filter_text = ""
        self._anchor: Optional[NodeId] = None
        self._renaming: Optional[NodeId] = None
        self._return_focus: Optional[QWidget] = None
        self._insert_return: Optional[QWidget] = None
        self._click_mods = 0
        self._ask_ids: Tuple[NodeId, ...] = ()
        self._last_change: object = None
        self._log_sub: object = None
        self.run_command: Optional[Callable[[str], None]] = None
        self._name_color = ""
        self._faint_color = ""
        self._error_color = ""
        self._layout_color = ""
        self._toast_box: Optional[CommandToast] = None
        self._editor = QLineEdit(self.tree.viewport())
        self._editor.setObjectName("formBuilder.outlineRename")
        self._editor.setAccessibleName("Object name")
        self._editor.hide()
        self._editor.installEventFilter(self)
        self._error = QLabel(self.tree.viewport())
        self._error.setObjectName("formBuilder.outlineNameError")
        self._error.setWordWrap(True)
        self._error.hide()
        self._confirm = QFrame(self)
        self._confirm.setObjectName("formBuilder.outlineConfirm")
        confirm_layout = QVBoxLayout(self._confirm)
        self._confirm_text = QLabel(self._confirm)
        self._confirm_text.setObjectName("formBuilder.outlineDeleteText")
        self._confirm_text.setWordWrap(True)
        confirm_layout.addWidget(self._confirm_text)
        buttons = QHBoxLayout()
        confirm_layout.addLayout(buttons)
        delete = QPushButton("Delete", self._confirm)
        delete.setObjectName("formBuilder.outlineDelete")
        delete.clicked.connect(lambda: self._answer_delete(True))
        delete.installEventFilter(self)
        cancel = QPushButton("Cancel", self._confirm)
        cancel.setObjectName("formBuilder.outlineCancel")
        cancel.clicked.connect(lambda: self._answer_delete(False))
        cancel.installEventFilter(self)
        self._delete_button = delete
        self._cancel_button = cancel
        self._confirm.installEventFilter(self)
        self._after_confirm = None
        buttons.addWidget(delete)
        buttons.addWidget(cancel)
        self._confirm.hide()
        self._insert_pop = QFrame(self)
        self._insert_pop.setObjectName("formBuilder.outlineInsert")
        insert_layout = QVBoxLayout(self._insert_pop)
        insert_layout.setContentsMargins(S2, S2, S2, S2)
        insert_layout.setSpacing(S2)
        self._insert_pop.setFixedWidth(280)
        from app.features.form_builder.qtside.theme.search_field import search_line

        self._insert_filter = search_line(self._insert_pop, "Search widgets", "formBuilder.outlineInsertFilter")
        self._insert_filter.textChanged.connect(self._quick_filter_changed)
        self._insert_filter.installEventFilter(self)
        insert_layout.addWidget(self._insert_filter)
        self._insert_list = QListWidget(self._insert_pop)
        self._insert_list.setObjectName("formBuilder.outlineInsertList")
        self._quick_delegate = EntryDelegate(self._insert_list)
        self._quick_delegate.set_icons(False)
        self._quick_delegate.set_width(200)
        self._insert_list.setItemDelegate(self._quick_delegate)
        # Rows are sized to the viewport and elide. A sideways bar clips the name.
        scroll_off = getattr(getattr(Qt, "ScrollBarPolicy", Qt), "ScrollBarAlwaysOff")
        self._insert_list.setMaximumHeight(ROW * 8)
        self._insert_list.setHorizontalScrollBarPolicy(scroll_off)
        self._insert_list.setResizeMode(QListView.ResizeMode.Adjust)
        self._insert_list.itemActivated.connect(self._activate_insert)
        self._insert_list.currentItemChanged.connect(lambda *_args: self._preview_insert_row())
        self._insert_list.installEventFilter(self)
        insert_layout.addWidget(self._insert_list)
        self._quick_recent: Callable[[], Tuple[str, ...]] = lambda: ()
        self._insert_pop.hide()
        self._filter.installEventFilter(self)

    def attach(
        self,
        session: FormSession,
        place: Callable[[str], None],
        preview: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self._session = session
        self._place = place
        self._preview = preview
        previous = self._log_sub
        if previous is not None:
            previous.close()  # type: ignore[attr-defined]
        self._log_sub = session.log.subscribe(self._remember_change, priority=1)
        root = session.document.root
        class_name = root.class_name if isinstance(root, WidgetNode) else ""
        session.set_base_methods(window_methods(class_name))
        self.rebuild(session.document, session.selection.state.current)

    def set_status(self, report: Callable[[str], None]) -> None:
        self._status = report

    def session(self) -> FormSession:
        assert self._session is not None
        return self._session

    def focus_tree(self) -> None:
        self.tree.setFocus()

    def focus_editor(self) -> None:
        self._editor.setFocus()

    def consider(self, gesture: object) -> bool:
        session = self._session
        forest = self._forest
        if session is None or forest is None:
            return False
        effect = plan(session.document, forest, self._cursor(), gesture, self._world())
        return perform(self, effect)

    def note_edited(self) -> None:
        session = self._session
        forest = self._forest
        if session is None or forest is None:
            return
        document = session.document
        current = session.selection.state.current
        if self._revision == document.revision:
            self.show_current(current)
            return
        change = self._last_change
        if change is not None and getattr(change, "revision", None) == document.revision:
            self.apply_change(document, current, change)
            return
        self.rebuild(document, current)

    def _remember_change(self, change_set: object) -> None:
        self._last_change = change_set

    def show_selection(self, ids: Tuple[NodeId, ...], current: NodeId, anchor: NodeId) -> None:
        self._anchor = anchor
        session = self._session
        if session is not None:
            session.selection.set(ids, current=current, source=SelectionSource.OUTLINE)
        self._blocked = True
        self.tree.clearSelection()
        for node in ids:
            item = self._rows.get(int(node))
            if item is not None:
                item.setSelected(True)
        current_item = self._rows.get(int(current))
        self.tree.setCurrentItem(current_item)
        if current_item is not None:
            self.tree.scrollToItem(current_item)
        self._blocked = False

    def apply_expand(self, effect: object) -> None:
        node = effect.node  # type: ignore[attr-defined]
        expanded = bool(effect.expanded)  # type: ignore[attr-defined]
        if expanded:
            self._closed.discard(node)
        else:
            self._closed.add(node)
        item = self._rows.get(int(node))
        if item is not None:
            self._blocked = True
            item.setExpanded(expanded)
            self._blocked = False
        if not effect.select_child or self._forest is None or self._session is None:  # type: ignore[attr-defined]
            self.focus_tree()
            return
        for child in self._forest.children(node):
            child_item = self._rows.get(int(child.node))
            if child_item is not None and not child_item.isHidden():
                self.show_selection((child.node,), child.node, child.node)
                break
        self.focus_tree()

    def begin_rename(self, node: NodeId, *, return_to: Optional[QWidget] = None) -> None:
        forest = self._forest
        if forest is None:
            return
        row = forest.row(node)
        item = self._rows.get(int(node))
        if row is None or item is None:
            return
        self._confirm.hide()
        self._insert_pop.hide()
        self._release_rename_row()
        if return_to is not None:
            self._return_focus = return_to
        self._renaming = node
        session = self._session
        if session is not None:
            session.selection.set((node,), current=node, source=SelectionSource.OUTLINE)
        self.show_current(node)
        self._editor.setText(row.name)
        self._place_editor(item)
        self._error.hide()
        self._editor.show()
        self._editor.raise_()
        self._editor.setFocus()
        self._editor.selectAll()

    def finish_rename(self) -> Optional[QWidget]:
        """Close the editor and clear the renaming state. Every way out of a rename ends here."""
        had_focus = self._editor.hasFocus()
        target = self._return_focus
        self._return_focus = None
        self._release_rename_row()
        self._renaming = None
        if had_focus:
            # Hiding a focused editor would hand focus to whatever Qt picks next.
            if target is not None:
                target.setFocus()
            else:
                self.tree.setFocus()
        self._editor.hide()
        self._error.hide()
        return target

    def end_rename(self) -> None:
        """Focus left the editor or the row changed: keep a valid name, drop an invalid one."""
        node = self._renaming
        if node is None:
            return
        if not self.consider(RenameGesture(node, self._editor.text(), "blur")) and self._renaming is not None:
            self.finish_rename()

    def show_name_error(self, prose: str) -> None:
        self._error.setText(prose)
        item = None if self._renaming is None else self._rows.get(int(self._renaming))
        if item is None:
            self._error.show()
            self._error.raise_()
            return
        rect = self.tree.visualItemRect(item)
        width = max(self._visible_width(rect), 80)
        # The error wraps inside the visible part of the row, under the editor.
        wrapped = self._error.heightForWidth(width)
        extra = max(wrapped, self._error.sizeHint().height(), self._error.fontMetrics().height())
        self.tree.setUniformRowHeights(False)
        item.setData(0, EXTRA, extra)
        self.tree.doItemsLayout()
        rect = self.tree.visualItemRect(item)
        self._place_editor(item)
        editor = self._editor.geometry()
        self._editor.setGeometry(editor.x(), rect.y(), editor.width(), _NAME_ROW_PX)
        self._error.setGeometry(rect.x(), rect.y() + _NAME_ROW_PX, max(self._visible_width(rect), 80), extra)
        self._error.show()
        self._error.raise_()

    def _refit_rename(self) -> None:
        item = None if self._renaming is None else self._rows.get(int(self._renaming))
        if item is None:
            return
        if self._error.isVisible():
            self.show_name_error(self._error.text())
        else:
            self._place_editor(item)

    def _release_rename_row(self) -> None:
        item = None if self._renaming is None else self._rows.get(int(self._renaming))
        if item is not None:
            item.setData(0, EXTRA, 0)
        self.tree.setUniformRowHeights(True)

    def apply_filter(self, text: str, focus_tree: bool, select: Optional[NodeId]) -> None:
        self._filter_text = text
        self._filter.blockSignals(True)
        self._filter.setText(text)
        self._filter.blockSignals(False)
        forest = self._forest
        if forest is None:
            return
        mask = filter_mask(forest, text)
        states = dict(mask.state)
        for row in forest.rows:
            item = self._rows.get(int(row.node))
            if item is not None:
                self._write_item(item, row, states)
        self._apply_empty(mask)
        if select is not None and self._session is not None:
            self._anchor = select
            self._session.selection.set((select,), current=select, source=SelectionSource.OUTLINE)
            self.show_current(select)
        if focus_tree and not text:
            self._filter.hide()
            self.focus_tree()
            return
        self._filter.show()
        if focus_tree:
            self.focus_tree()
        else:
            self._filter.setFocus()

    def show_delete(
        self,
        prose: str,
        ids: Tuple[NodeId, ...],
        anchor: Optional[QRect] = None,
        on_done: Optional[Callable[[], None]] = None,
        avoid: Tuple[QRect, ...] = (),
    ) -> None:
        self._ask_ids = ids
        self._after_confirm = on_done
        self._confirm_text.setText(prose)
        # UX-CONT-004: a page ask confirms with "Delete page"; every other ask with "Delete".
        self._delete_button.setText("Delete page" if prose.startswith("Delete page") else "Delete")
        host = self._confirm_host(anchor)
        if self._confirm.parentWidget() is not host:
            self._confirm.setParent(host)
        margin = 8
        limit = max(host.width() - margin * 2, 64)
        self._confirm.setMaximumWidth(limit)
        self._confirm.setMinimumWidth(0)
        self._confirm_text.setMaximumWidth(max(limit - 16, 32))
        self._confirm.setMaximumHeight(max(host.height() - margin, 48))
        self._confirm.adjustSize()
        width = min(self._confirm.sizeHint().width(), limit)
        self._confirm.resize(width, min(self._confirm.sizeHint().height(), max(host.height() - margin, 48)))
        if anchor is not None:
            self._place_confirm_global(anchor, host, avoid)
        else:
            row = ids[0] if ids else self._current_node()
            item = None if row is None else self._rows.get(int(row))
            x = margin
            y = self.header.height()
            if item is not None:
                rect = self.tree.visualItemRect(item)
                origin = self.tree.viewport().mapTo(self, rect.topLeft())
                x = origin.x()
                y = origin.y() + rect.height()
            self._place_confirm(x, y)
        self._confirm.show()
        self._confirm.raise_()
        self._delete_button.setFocus()

    def set_quick_recent(self, recent: Callable[[], Tuple[str, ...]]) -> None:
        """The per-user recent list the quick insert shows first (UX-CAT-013)."""
        self._quick_recent = recent

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)  # type: ignore[arg-type]
        view = self.tree.viewport().width()
        if view > 0:
            self.tree.setColumnWidth(0, view)

    def show_insert(self, *, return_to: Optional[QWidget] = None) -> None:
        self._insert_return = return_to
        self._insert_filter.clear()
        self._fill_insert(self._quick_rows(""))
        rows = min(self._insert_list.count(), 8)
        height = min(max(rows * 24 + 12, 80), max(self.height() - self.header.height(), 80))
        self._insert_pop.setGeometry(0, self.header.height(), self.width(), height)
        self._insert_pop.show()
        self._insert_pop.raise_()
        from app.features.form_builder.qtside.theme.chrome import reveal_popover

        reveal_popover(self._insert_pop)
        self._insert_filter.setFocus()
        self._preview_insert_row()

    def show_cue(self, effect: object) -> None:
        into = bool(effect.into)  # type: ignore[attr-defined]
        self._paint_drop_line(into)
        self._drop_line.setFixedHeight(max(int(effect.height), 2))  # type: ignore[attr-defined]
        self._drop_line.setGeometry(int(effect.x), int(effect.y), max(int(effect.width), 1), max(int(effect.height), 2))  # type: ignore[attr-defined]
        self._drop_line.show()
        self._drop_line.raise_()

    def flash_row(self, node: NodeId) -> None:
        item = self._rows.get(int(node))
        if item is None:
            return
        color = self._error_color or self.tree.palette().highlight().color().name()
        item.setBackground(0, QBrush(QColor(color)))
        QTimer.singleShot(120, lambda item=item: item.setBackground(0, QBrush()))

    def report(self, text: str) -> None:
        status = self._status
        if status is not None:
            status(text)

    def toast(self, text: str) -> None:
        session = self._session
        if session is None:
            return
        host = self.window() or self
        found = host.findChild(QFrame, "formBuilder.commandToast")
        toast = found if isinstance(found, CommandToast) else self._own_toast()
        entries = session.log.entries()
        entry = entries[-1] if entries else None
        note = ToastNote(text, "Undo", "Delete", len(entries), entry)
        toast.show_note(note, self._undo_toast)

    def _paint_insert_search(self, color: str, chrome: object) -> None:
        from app.features.form_builder.qtside.theme.chrome import FormChrome
        from app.features.form_builder.qtside.theme.search_field import paint_search_glyph

        paint_search_glyph(
            self._insert_filter,
            color,
            chrome if isinstance(chrome, FormChrome) else None,
        )
        paint_search_glyph(self._filter, color, chrome if isinstance(chrome, FormChrome) else None)

    def apply_colors(self, tokens: ShellThemeTokens) -> None:
        self._quick_delegate.set_chrome(chrome_for(tokens))
        self._name_color = tokens.text_primary
        self._faint_color = tokens.text_muted
        self._error_color = tokens.diag_error_color
        chrome = chrome_for(tokens)
        self.header.apply_chrome(chrome)
        self._layout_color = chrome.layout
        self._delegate.update_colors(
            tokens.text_primary,
            tokens.text_muted,
            tokens.diag_error_color,
            chrome.layout,
            chrome.icon_muted,
        )
        width = tokens.focus_border_width
        self._editor.setStyleSheet(
            "QLineEdit#formBuilder\\.outlineRename { color: %s; background: %s; border: %dpx solid %s; }"
            % (tokens.text_primary, tokens.editor_bg, width, tokens.accent)
        )
        self._error.setStyleSheet(
            "color: %s; background: %s;" % (tokens.diag_error_color, tokens.editor_bg)
        )
        self._confirm.setStyleSheet(
            "QFrame#formBuilder\\.outlineConfirm { background: %s; color: %s; border: %dpx solid %s; }"
            # The canvas confirm is reparented to the form surface, so the
            # sentence cannot inherit the outline pane's text colour.
            "QLabel#formBuilder\\.outlineDeleteText { color: %s; background: transparent; }"
            "QPushButton { color: %s; background: %s; border: %dpx solid %s; }"
            "QPushButton:focus { border: %dpx solid %s; }"
            % (
                tokens.popup_bg or tokens.panel_bg,
                tokens.text_primary,
                width,
                tokens.border,
                tokens.text_primary,
                tokens.text_primary,
                tokens.panel_bg,
                width,
                tokens.border,
                width,
                tokens.accent,
            )
        )
        self._empty_label.setStyleSheet("color: %s; background: transparent;" % tokens.text_primary)
        # The delegate paints theme text. An unstyled list stays white, so dark and
        # high-contrast text disappears on it.
        self._paint_insert_search(chrome.icon_muted or chrome.glyph or chrome.muted, chrome)
        self._insert_pop.setStyleSheet(
            popover_style("formBuilder.outlineInsert", chrome)
            + (
                "QListWidget#formBuilder\\.outlineInsertList { background: %s; color: %s; border: none; }"
                "QListWidget#formBuilder\\.outlineInsertList::item:selected { background: %s; color: %s; }"
                % (
                    chrome.popup or chrome.panel,
                    chrome.text,
                    chrome.selected,
                    chrome.text,
                )
            )
            + scrollbar_qss(chrome, "QFrame#formBuilder\\.outlineInsert")
        )
        self.tree.viewport().update()

    def receive_drop(self, pos: QPoint) -> None:
        self._post_target(pos, True)

    def _own_toast(self) -> CommandToast:
        toast = self._toast_box
        if toast is None:
            toast = CommandToast(self)
            self._toast_box = toast
        return toast

    def _undo_toast(self, note: ToastNote) -> None:
        session = self._session
        if session is None:
            return
        entries = session.log.entries()
        top = entries[-1] if entries else None
        if not undo_matches(note, top):
            return
        session.log.undo()

    def _install(self, forest: OutlineForest, previous: Optional[OutlineForest] = None) -> None:
        self._current_item = None
        self._blocked = True
        mask = filter_mask(forest, self._filter_text)
        states = dict(mask.state)
        alive = set()
        role = int(getattr(Qt, "UserRole"))
        filtered = bool(self._filter_text)
        for row in forest.rows:
            alive.add(int(row.node))
            item = self._rows.get(int(row.node))
            if item is None:
                item = QTreeWidgetItem()
                item.setData(0, role, int(row.node))
                self._rows[int(row.node)] = item
                self._write_item(item, row, states)
                continue
            before = None if previous is None else previous.row(row.node)
            if filtered or before != row:
                self._write_item(item, row, states)
        for node_id, item in list(self._rows.items()):
            if node_id not in alive:
                self._take(item)
                del self._rows[node_id]
        self._place_children(None, self.tree.invisibleRootItem(), forest)
        for row in forest.rows:  # type: ignore[attr-defined]
            item = self._rows.get(int(row.node))
            if item is None:
                continue
            opened = row.node not in self._closed
            if item.isExpanded() != opened:
                item.setExpanded(opened)
        self._blocked = False
        self._apply_empty(mask)

    def _place_children(self, parent_id: Optional[NodeId], holder: QTreeWidgetItem, forest: object) -> None:
        for index, row in enumerate(forest.children(parent_id)):  # type: ignore[attr-defined]
            item = self._rows.get(int(row.node))
            if item is None:
                continue
            self._move_item(holder, item, index)
            self._place_children(row.node, item, forest)

    def _move_item(self, holder: QTreeWidgetItem, item: QTreeWidgetItem, index: int) -> None:
        if item.treeWidget() is None:
            parent = item.parent()
            if parent is not None:
                row = parent.indexOfChild(item)
                if row >= 0:
                    item = parent.takeChild(row)
            holder.insertChild(min(index, holder.childCount()), item)
            return
        current = item.parent() if item.parent() is not None else self.tree.invisibleRootItem()
        if current is holder and current.indexOfChild(item) == index:
            return
        row = current.indexOfChild(item)
        if row < 0:
            holder.insertChild(index, item)
            return
        taken = current.takeChild(row)
        holder.insertChild(min(index, holder.childCount()), taken)

    def _take(self, item: QTreeWidgetItem) -> None:
        current = item.parent() if item.parent() is not None else self.tree.invisibleRootItem()
        row = current.indexOfChild(item)
        if row >= 0:
            current.takeChild(row)

    def _write_item(self, item: QTreeWidgetItem, row: object, states: Dict[NodeId, str]) -> None:
        owner = str(getattr(row, "owner_name", "") or "")
        object_name = str(getattr(row, "name", "") or "")
        if owner and getattr(row, "kind", "") != "page":
            item.setText(0, owner)
            caption = object_name
            item.setData(0, OWNER, True)
            friendly = str(getattr(row, "friendly", "") or "")
            bits = [part for part in (owner, friendly, object_name) if part]
            seen = []
            for part in bits:
                if part not in seen:
                    seen.append(part)
            tip = " · ".join(seen)
        else:
            item.setText(0, row.primary)  # type: ignore[attr-defined]
            caption = _row_caption(row)
            item.setData(0, OWNER, False)
            tip = row.primary if not caption else "%s  %s" % (row.primary, caption)  # type: ignore[attr-defined]
        item.setData(0, CAPTION, caption)
        item.setData(0, PROBLEM, bool(row.problem))  # type: ignore[attr-defined]
        item.setData(0, TONE, row.tone)  # type: ignore[attr-defined]
        item.setData(0, GLYPH, glyph_for(str(getattr(row, "qt_class", "") or ""), object_name))
        kind = states.get(row.node, "match")  # type: ignore[attr-defined]
        faint = kind == "ancestor" or bool(row.hidden)  # type: ignore[attr-defined]
        item.setData(0, FAINT, faint)
        item.setHidden(kind == "hidden")
        item.setToolTip(0, tip)
        color = self._faint_color if faint else self._name_color
        if color:
            item.setForeground(0, QBrush(QColor(color)))
        else:
            item.setForeground(0, QBrush())

    def _apply_empty(self, mask: object) -> None:
        if mask.empty and mask.query:  # type: ignore[attr-defined]
            self._empty_label.setText("No widget matches \u201c%s\u201d." % mask.query)  # type: ignore[attr-defined]
            self._empty.show()
            return
        self._empty.hide()

    def _place_editor(self, item: QTreeWidgetItem) -> None:
        rect = self.tree.visualItemRect(item)
        caption = str(item.data(0, CAPTION) or "")
        problem = bool(item.data(0, PROBLEM))
        boxes = layout_row(self._visible_width(rect), bool(caption), problem)
        left, _top, width, _height = boxes.name
        self._editor.setGeometry(rect.x() + left, rect.y(), max(width, 40), max(rect.height(), 24))

    def _visible_width(self, rect: QRect) -> int:
        """Width of ``rect`` that is inside the viewport, so nothing sits under the scrollbar."""
        return max(min(rect.right() + 1, self.tree.viewport().width()) - max(rect.x(), 0), 0)

    def _cursor(self) -> object:
        focus = self._current_node()
        selected: Tuple[NodeId, ...] = ()
        if self._session is not None:
            selected = self._session.selection.state.ids
        if not selected and focus is not None:
            selected = (focus,)
        anchor = self._anchor or focus
        return OutlineCursor(
            anchor=anchor,
            focus=focus,
            expanded=frozenset(self._closed),
            filter_text=self._filter_text,
            renaming=self._renaming,
            selected=selected,
        )

    def _world(self) -> OutlineWorld:
        session = self.session()
        return OutlineWorld(
            session.refs,
            session.base_methods,
            self._problem_ids(),
            default_registry().all(),
            friendly_of,
        )

    def _problem_ids(self) -> FrozenSet[NodeId]:
        session = self._session
        if session is None:
            return frozenset()
        found = []
        for item in session.diagnostics.all():
            node_id = item.location.node_id
            if node_id is not None:
                found.append(node_id)
        return frozenset(found)

    def _current_node(self) -> Optional[NodeId]:
        item = self.tree.currentItem()
        if item is None:
            return None
        raw = item.data(0, int(getattr(Qt, "UserRole")))
        if raw is None:
            return None
        return NodeId(int(raw))

    def _on_tree_key(self, event: object) -> bool:
        if self._session is None:
            return False
        if self._renaming is not None:
            if self._editor.hasFocus() or _modifier_only(event):
                # A key the editor let through (a bare Shift, Ctrl+D): it is still the
                # editor's key. Swallow it so the tree does not type-ahead or act.
                return True
            # The tree really has focus, so the editor lost it without telling us.
            self.end_rename()
        return self.consider(key_gesture(event))

    def _on_editor_key(self, event: object) -> bool:
        node = self._renaming
        if node is None:
            return False
        gesture = key_gesture(event)
        if gesture.key == "esc":
            self.consider(RenameGesture(node, self._editor.text(), "cancel"))
            return True
        if gesture.key == "enter":
            self.consider(RenameGesture(node, self._editor.text(), "commit"))
            return True
        if gesture.key in ("tab", "backtab"):
            how = "prev" if gesture.shift or gesture.key == "backtab" else "next"
            self.consider(RenameGesture(node, self._editor.text(), how))
            return True
        return False

    def _on_filter_key(self, event: object) -> bool:
        gesture = key_gesture(event)
        if gesture.key == "esc":
            self.consider(FilterGesture(self._filter.text(), "clear"))
            return True
        if gesture.key == "enter":
            self.consider(FilterGesture(self._filter.text(), "enter"))
            return True
        return False

    def _on_insert_key(self, event: object) -> bool:
        gesture = key_gesture(event)
        if gesture.key == "enter":
            item = self._insert_list.currentItem()
            if item is not None:
                self._activate_insert(item)
            return True
        if gesture.key != "esc":
            return False
        self._insert_pop.hide()
        if self._preview is not None:
            self._preview(None)
        target = self._insert_return
        self._insert_return = None
        if target is not None:
            target.setFocus()
        else:
            self.focus_tree()
        return True

    def _claim_override(self, watched: QObject, event: QEvent) -> bool:
        gesture = key_gesture(event)
        if watched is self.tree and self.tree.hasFocus():
            return claims_key(gesture)
        if watched is self._editor and self._renaming is not None and gesture.command_id.startswith("form.action."):
            # A name is being typed: form commands (Ctrl+D, Ctrl+C, ...) belong to the text, or to nothing.
            return True
        if watched is self._filter and (gesture.command_id == "form.action.find" or gesture.key == "esc"):
            return True
        if watched in (self._insert_list, self._insert_filter) and gesture.key in ("esc", "enter"):
            return True
        confirm = getattr(self, "_confirm", None)
        buttons = (confirm, getattr(self, "_delete_button", None), getattr(self, "_cancel_button", None))
        if confirm is not None and watched in buttons and gesture.key in ("esc", "enter"):
            return True
        return False

    def _on_confirm_key(self, event: object) -> bool:
        if not self._confirm.isVisible():
            return False
        gesture = key_gesture(event)
        if gesture.key == "esc":
            self._answer_delete(False)
            return True
        if gesture.key == "enter":
            self._answer_delete(False if self._cancel_button.hasFocus() else True)
            return True
        return False

    def _place_confirm(self, x: int, y: int) -> None:
        width = self._confirm.width()
        height = self._confirm.height()
        x = min(max(x, 0), max(self.width() - width, 0))
        y = min(max(y, 0), max(self.height() - height, 0))
        window = self.window()
        if isinstance(window, QWidget) and window is not self:
            origin = self.mapTo(window, QPoint(x, y))
            limit = window.rect()
            origin.setX(min(max(origin.x(), limit.left()), max(limit.right() - width, limit.left())))
            origin.setY(min(max(origin.y(), limit.top()), max(limit.bottom() - height, limit.top())))
            back = self.mapFrom(window, origin)
            x, y = back.x(), back.y()
            x = min(max(x, 0), max(self.width() - width, 0))
            y = min(max(y, 0), max(self.height() - height, 0))
        self._confirm.move(x, y)

    def _confirm_host(self, anchor: Optional[QRect]) -> QWidget:
        """The form surface, so a canvas confirm is not clipped to the outline."""
        if anchor is None:
            return self
        widget = self.parentWidget()
        while isinstance(widget, QWidget):
            if hasattr(widget, "ask_delete"):
                return widget
            widget = widget.parentWidget()
        window = self.window()
        return window if isinstance(window, QWidget) else self

    def _place_confirm_global(self, anchor: QRect, host: QWidget, avoid: Tuple[QRect, ...] = ()) -> None:
        """Put the confirm under the tab, clear of the selection chip."""
        local = QRect(host.mapFromGlobal(anchor.topLeft()), anchor.size())
        width = self._confirm.width()
        height = self._confirm.height()
        below = local.y() + local.height() + 4
        above = local.y() - height - 4
        if below + height <= host.height() - 8:
            y = below
        elif above >= 8:
            y = above
        else:
            y = max(8, min(below, host.height() - height - 8))
        x = min(max(local.x(), 8), max(host.width() - width - 8, 8))
        y = min(max(y, 8), max(host.height() - height - 8, 8))
        rect = QRect(x, y, width, height)
        blocked = [QRect(host.mapFromGlobal(item.topLeft()), item.size()) for item in avoid]
        for _step in range(6):
            hit = next((block for block in blocked if rect.intersects(block)), None)
            if hit is None:
                break
            dropped = hit.bottom() + 6
            if dropped + rect.height() <= host.height() - 8 and dropped != rect.top():
                rect.moveTop(dropped)
                continue
            shifted = hit.left() - rect.width() - 6
            if shifted >= 8:
                rect.moveLeft(shifted)
                continue
            rect.moveTop(max(8, hit.top() - rect.height() - 6))
            break
        rect.moveLeft(min(max(rect.left(), 8), max(host.width() - rect.width() - 8, 8)))
        rect.moveTop(min(max(rect.top(), 8), max(host.height() - rect.height() - 8, 8)))
        self._confirm.move(rect.topLeft())

    def _filter_edited(self, text: str) -> None:
        if self._filter.signalsBlocked():
            return
        self.consider(FilterGesture(text, "edit"))

    def _clear_filter(self) -> None:
        self.consider(FilterGesture(self._filter.text(), "clear"))

    def _open_filter(self) -> None:
        self.consider(KeyGesture(command_id="form.action.find"))

    def _open_insert(self) -> None:
        self.consider(InsertGesture(self._current_node()))

    def _rename_item(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._session is None:
            return
        self.tree.setCurrentItem(item)
        self.consider(KeyGesture(command_id="form.action.rename"))

    def _answer_delete(self, accept: bool) -> None:
        ids = self._ask_ids
        done = self._after_confirm
        self._after_confirm = None
        self._confirm.hide()
        if self._confirm.parentWidget() is not self:
            self._confirm.setParent(self)
        self.consider(ConfirmGesture(ids, accept))
        if done is not None:
            done()
        else:
            self.focus_tree()

    def _note_expanded(self, item: QTreeWidgetItem, expanded: bool) -> None:
        if self._blocked:
            return
        raw = item.data(0, int(getattr(Qt, "UserRole")))
        if raw is None:
            return
        node = NodeId(int(raw))
        if expanded:
            self._closed.discard(node)
        else:
            self._closed.add(node)

    def _quick_rows(self, query: str) -> Tuple[Row, ...]:
        return quick_rows(load_catalog().entries, self._quick_recent(), query)

    def _quick_filter_changed(self, text: str) -> None:
        self._fill_insert(self._quick_rows(text.strip()))
        self._preview_insert_row()

    def _on_quick_filter_key(self, event: object) -> bool:
        gesture = key_gesture(event)
        if gesture.key == "down":
            self._insert_list.setFocus()
            return True
        if gesture.key in ("enter", "esc"):
            return self._on_insert_key(event)
        return False

    def _fill_insert(self, rows: Sequence[Row]) -> None:
        self._insert_list.clear()
        role = int(getattr(Qt, "UserRole"))
        first = -1
        for row in rows:
            item = QListWidgetItem("" if row.kind != ENTRY else row.title)
            item.setData(int(ROW_ROLE), row)
            if row.kind == ENTRY:
                item.setData(role, row.key)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if first < 0:
                    first = self._insert_list.count()
            else:
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self._insert_list.addItem(item)
        if first >= 0:
            self._insert_list.setCurrentRow(first)

    def _preview_insert_row(self) -> None:
        preview = self._preview
        if preview is None:
            return
        item = self._insert_list.currentItem()
        if item is None:
            preview(None)
            return
        raw = item.data(int(getattr(Qt, "UserRole")))
        preview(None if raw is None else str(raw))

    def _activate_insert(self, item: QListWidgetItem) -> None:
        raw = item.data(int(getattr(Qt, "UserRole")))
        if not raw:
            return
        self._insert_pop.hide()
        if self._preview is not None:
            self._preview(None)
        if self._place is not None and raw is not None:
            self._place(str(raw))
        target = self._insert_return
        self._insert_return = None
        focus = QApplication.focusWidget()
        if target is not None and focus is not None and target.isAncestorOf(focus) and focus is not target:
            return
        if target is not None:
            target.setFocus()
            return
        self.focus_tree()

    def _deliver_page_drop(self, pos: QPoint) -> bool:
        session = self._session
        forest = self._forest
        payload_of = self._payload
        document = self._document
        if session is None or forest is None or payload_of is None or document is None:
            return False
        payload = payload_of()
        if payload is None or not payload.source_ids:
            return False
        row = forest.row(payload.source_ids[0])
        if row is None or not isinstance(row.slot, InPageSlot):
            return False
        self.consider(
            DropGesture(
                pos.x(),
                pos.y(),
                True,
                payload,
                self._outline_rows(),
                blocked=blocked_ids(document, payload.source_ids),
            )
        )
        return True


_MODIFIER_KEYS = ("Key_Shift", "Key_Control", "Key_Alt", "Key_Meta", "Key_AltGr", "Key_CapsLock")


def _modifier_only(event: object) -> bool:
    key = int(getattr(event, "key")())
    keys = getattr(Qt, "Key", Qt)
    return any(key == int(getattr(keys, name)) for name in _MODIFIER_KEYS if hasattr(keys, name))


def _leaves_for_good(event: object) -> bool:
    """A focus change that ends a rename. Switching windows or opening a menu does not."""
    reason = getattr(event, "reason", None)
    if not callable(reason):
        return True
    reasons = getattr(Qt, "FocusReason", Qt)
    passing = (getattr(reasons, "ActiveWindowFocusReason"), getattr(reasons, "PopupFocusReason"))
    return reason() not in passing


def _row_caption(row: object) -> str:
    if getattr(row, "kind", "") == "page":
        # UX-CONT-001: "Tab 3 · Printing", "Step 2 · Payment", "Window 2 · Notes".
        slot = getattr(row, "slot", None)
        if isinstance(slot, InPageSlot):
            number = "%s %d" % (slot.word or "Tab", slot.index + 1)
        else:
            number = "Tab"
        title = str(getattr(row, "visible_text", "") or "")
        if not title:
            title = str(getattr(row, "primary", "") or "")
        if title and title != number:
            return "%s \u00b7 %s" % (number, title)
        return number
    bits = []
    friendly = row.friendly  # type: ignore[attr-defined]
    primary = row.primary  # type: ignore[attr-defined]
    if row.qt_class in ("QComboBox", "QListWidget", "QTreeWidget", "QTableWidget") and row.visible_text:  # type: ignore[attr-defined]
        # UX-ITEM-009: a narrow outline drops a caption that does not fit whole, so the items
        # come first and the class word (the inspector and tooltip carry it) is left out.
        return "\u201c%s\u201d" % row.visible_text  # type: ignore[attr-defined]
    if friendly and friendly != primary:
        bits.append(friendly)
    visible = row.visible_text  # type: ignore[attr-defined]
    if visible:
        bits.append("\u201c%s\u201d" % visible)
    return " ".join(bits)



__all__ = ["OutlinePane", "_row_caption"]
