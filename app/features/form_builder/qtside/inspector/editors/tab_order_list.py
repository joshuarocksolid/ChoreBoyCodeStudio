"""The form inspector's Tab order list (UX-OVL-006, UX-MODE-003, UX-EMPTY-007).

Numbered rows "1 · nameEdit · Line edit". Drag a row, or press Alt+Up and
Alt+Down, to move it; Enter selects the widget on the canvas; "Use reading
order" deletes the form's ``<tabstops>``. The Form inspector builds one of
these in place of the plain text list it had before M5.6.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from app.features.form_builder.engine.commands.catalog_ext.tab_order import ChangeTabOrder
from app.features.form_builder.engine.query import tab_stops as q
from app.features.form_builder.engine.query.selection import SelectionSource
from app.features.form_builder.qtside.canvas.banner import EnterButton
from app.features.form_builder.qtside.inspector.api import GroupBody, GroupHost, Registrar, Row
from app.features.form_builder.qtside.outline.friendly import friendly_of
from app.features.form_builder.qtside.theme.chrome import FormChrome
from app.features.form_builder.qtside.theme.items import polish_item_view
from app.qt.QtCore import QModelIndex, Qt
from app.qt.QtGui import QColor, QKeyEvent, QPalette
from app.qt.QtWidgets import QAbstractItemView, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

CUSTOM = "Custom order. New fields join it where they sit on the form."
EMPTY = ""
USE_READING = "Use reading order"


def row_text(number: int, name: str, qt_class: str) -> str:
    return "%d · %s · %s" % (number, name, friendly_of(qt_class))


class _List(QListWidget):
    """Alt+Up and Alt+Down move the current row; Enter selects its widget."""

    def __init__(self, body: "TabOrderBody") -> None:
        super().__init__(body.widget)
        self._body = body

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        if alt and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._body.move_current(-1 if key == Qt.Key.Key_Up else 1)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._body.select_current()
            return
        super().keyPressEvent(event)


class TabOrderBody:
    """Works as a form-group body: ``show(())`` repaints it from the document."""

    def __init__(self, host: GroupHost, parent: QWidget) -> None:
        self._host = host
        self._root = QWidget(parent)
        self._root.setObjectName("formBuilder.tabOrderList")
        column = QVBoxLayout(self._root)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self._caption = QLabel(self._root)
        self._caption.setObjectName("formBuilder.tabOrderCaption")
        self._caption.setWordWrap(True)
        self._caption.setProperty("note", True)
        self._empty = QLabel(EMPTY, self._root)
        self._empty.setObjectName("formBuilder.tabOrderEmpty")
        self._empty.setWordWrap(True)
        self.list = _List(self)
        self.list.setObjectName("formBuilder.tabOrderRows")
        self.list.setAccessibleName("Tab order")
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.model().rowsMoved.connect(self._dropped)
        self.reset = EnterButton(USE_READING, self._root)
        self.reset.setObjectName("formBuilder.tabOrderReset")
        self.reset.setAccessibleName(USE_READING)
        self.reset.clicked.connect(self.use_reading_order)
        column.addWidget(self._caption)
        column.addWidget(self._empty)
        column.addWidget(self.list)
        column.addWidget(self.reset, 0, Qt.AlignmentFlag.AlignLeft)
        self._names: Tuple[str, ...] = ()
        self._row_sigs: Tuple[Tuple[str, str], ...] = ()
        self._painting = False
        self._applied_chrome: Optional[FormChrome] = None

    @property
    def widget(self) -> QWidget:
        return self._root

    def show(self, rows: Tuple[Row, ...]) -> None:
        del rows
        document = self._host.document
        stops = q.stops(document)
        names = tuple(stop.name for stop in stops)
        sigs = tuple((stop.name, stop.qt_class) for stop in stops)
        custom = document.tabstops() is not None
        if self._caption.isHidden() == custom:
            self._caption.setVisible(custom)
        want_caption = CUSTOM if custom else ""
        if self._caption.text() != want_caption:
            self._caption.setText(want_caption)
        want_empty = bool(EMPTY) and not stops
        if self._empty.isHidden() == want_empty:
            self._empty.setVisible(want_empty)
        want_list = bool(stops)
        if self.list.isHidden() == want_list:
            self.list.setVisible(want_list)
        if self.reset.isHidden() == custom:
            self.reset.setVisible(custom)
        self.apply_chrome(self._chrome())
        if sigs == self._row_sigs and self.list.count() == len(sigs):
            return
        current = self.list.currentRow()
        self._painting = True
        old_sigs = self._row_sigs
        self._names = names
        self._row_sigs = sigs
        if self.list.count() == len(stops) and stops:
            old_len = len(old_sigs)
            changed_rows = [
                (row_index, stop)
                for row_index, stop in enumerate(stops)
                if row_index >= old_len or old_sigs[row_index] != sigs[row_index]
            ]
            batch = len(changed_rows) > 8
            if batch:
                self.list.setUpdatesEnabled(False)
            try:
                for row_index, stop in changed_rows:
                    item = self.list.item(row_index)
                    label = row_text(row_index + 1, stop.name, stop.qt_class)
                    if item.text() != label:
                        item.setText(label)
                    if item.data(Qt.ItemDataRole.UserRole) != stop.name:
                        item.setData(Qt.ItemDataRole.UserRole, stop.name)
            finally:
                if batch:
                    self.list.setUpdatesEnabled(True)
            self._painting = False
            if current < 0 or current >= self.list.count():
                self.list.setCurrentRow(max(0, min(current, self.list.count() - 1)))
            return
        self.list.setUpdatesEnabled(False)
        try:
            self.list.clear()
            for number, stop in enumerate(stops, 1):
                item = QListWidgetItem(row_text(number, stop.name, stop.qt_class))
                item.setData(Qt.ItemDataRole.UserRole, stop.name)
                self.list.addItem(item)
        finally:
            self.list.setUpdatesEnabled(True)
        self._painting = False
        if self.list.count():
            self.list.setCurrentRow(max(0, min(current, self.list.count() - 1)))
        self.list.setFixedHeight(self.list.sizeHintForRow(0) * self.list.count() + 6 if self.list.count() else 0)

    def _chrome(self) -> Optional[FormChrome]:
        chrome = getattr(self._host, "chrome", None)
        if chrome is None:
            services = getattr(self._host, "_services", None)
            chrome = getattr(services, "chrome", None)
        return chrome if isinstance(chrome, FormChrome) else None

    def apply_chrome(self, chrome: Optional[FormChrome]) -> None:
        """Panel fill and primary text. The viewport otherwise stays the platform white."""
        if chrome is None or chrome == self._applied_chrome:
            return
        self._applied_chrome = chrome
        fill = chrome.input or chrome.panel
        ink = chrome.text
        chosen = chrome.selected or chrome.row_hover
        polish_item_view(self.list, chrome)
        viewport = self.list.viewport()
        viewport.setStyleSheet("background: %s; color: %s;" % (fill, ink))
        # A stylesheet resets the palette, so the roles are written after it.
        palette = self.list.palette()
        role = QPalette.ColorRole
        palette.setColor(role.Base, QColor(fill))
        palette.setColor(role.Window, QColor(fill))
        palette.setColor(role.Text, QColor(ink))
        palette.setColor(role.Highlight, QColor(chosen))
        palette.setColor(role.HighlightedText, QColor(ink))
        self.list.setPalette(palette)
        viewport.setAutoFillBackground(True)
        viewport.setPalette(palette)

    def names(self) -> Tuple[str, ...]:
        return self._names

    def _listed(self) -> List[str]:
        return [str(self.list.item(row).data(Qt.ItemDataRole.UserRole)) for row in range(self.list.count())]

    def _write(self, names: Tuple[str, ...], label: str = "Change tab order") -> None:
        if names == self._names:
            return
        self._host.run(label, [ChangeTabOrder(names)])

    def move_current(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < len(self._names):
            return
        names = list(self._names)
        names.insert(target, names.pop(row))
        self._write(tuple(names))
        self.list.setCurrentRow(target)
        self.list.setFocus()

    def _dropped(self, *_args: object) -> None:
        if self._painting:
            return
        self._write(tuple(self._listed()))

    def select_current(self) -> None:
        item = self.list.currentItem()
        session = getattr(self._host, "session", None)
        if item is None or session is None:
            return
        found = self._host.document.by_name(str(item.data(Qt.ItemDataRole.UserRole)))
        if found:
            session.selection.set((found[0],), current=found[0], source=SelectionSource.INSPECTOR)

    def use_reading_order(self) -> None:
        self._host.run("Use reading order", [ChangeTabOrder(None)])

    def focus_list(self) -> None:
        target: Optional[QWidget] = self.list if self.list.isVisible() else self.reset if self.reset.isVisible() else None
        if target is not None:
            target.setFocus()
            if target is self.list and self.list.count() and self.list.currentRow() < 0:
                self.list.setCurrentRow(0)


def register(registrar: Registrar) -> None:
    del registrar
