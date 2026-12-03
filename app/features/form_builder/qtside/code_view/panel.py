"""The split beside the canvas: generated Python, read only (M5.5a, UX-PREV-004).

A header ("ui_invoice.py · as it will be saved" and [Open file]) over the CBCS code
editor with Python highlighting. The panel only shows what it is given:

* ``show_code`` replaces the text and keeps the scroll position;
* ``show_error`` shows the FB502 sentence (or any sentence) in place of code;
* ``mark`` scrolls to a widget's creating line and marks every line that names it
  with the selection fill (``fb.row_selected``);
* ``line_clicked`` reports a click on a line, so the controller can select the widget it names.

Esc anywhere inside the split asks to close it (``close_requested``).
"""

from __future__ import annotations

import difflib
from typing import Callable, List, Optional, Sequence, Tuple

from app.qt.QtCore import QEvent, QObject, Qt, Signal
from app.qt.QtGui import QColor, QFont, QFontMetrics, QTextCursor, QTextFormat
from app.qt.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from app.features.form_builder.qtside.theme.chrome import FormChrome

OPEN_FILE = "Open file"
MIN_POINTS = 8.0


def header_text(module_file: str) -> str:
    """``ui_invoice.py · as it will be saved``."""
    return "%s · as it will be saved" % module_file


class _EscapeFilter(QObject):
    def __init__(self, owner: "CodeViewPanel") -> None:
        super().__init__(owner)
        self._owner = owner

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == getattr(QEvent, "Type", QEvent).KeyPress:
            if event.key() == Qt.Key.Key_Escape and not event.modifiers():  # type: ignore[attr-defined]
                self._owner.close_requested.emit()
                return True
        return False


class CodeViewPanel(QFrame):
    close_requested: "Signal" = Signal()
    open_file_requested: "Signal" = Signal()
    line_clicked: "Signal" = Signal(int)

    def __init__(self, parent: QWidget, editor: QPlainTextEdit) -> None:
        super().__init__(parent)
        self.setObjectName("formBuilder.codeView")
        self.setAccessibleName("Python code")
        self._chrome: Optional[FormChrome] = None
        self._marked: Tuple[int, ...] = ()
        self._error = ""
        self._marking = False
        self._patching = False
        self._marks_applied = False
        self._header_state: Optional[Tuple[str, bool]] = None
        self._last_text: Optional[str] = None
        self._last_lines: List[str] = []
        self._base_points = 0.0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._header = QFrame(self)
        self._header.setObjectName("formBuilder.codeViewHeader")
        row = QHBoxLayout(self._header)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(8)
        self._title = QLabel("", self._header)
        self._title.setObjectName("formBuilder.codeViewTitle")
        row.addWidget(self._title, 1)
        self._open = QPushButton(OPEN_FILE, self._header)
        self._open.setObjectName("formBuilder.codeViewOpen")
        self._open.clicked.connect(lambda _checked=False: self.open_file_requested.emit())
        self._open.hide()
        row.addWidget(self._open, 0)
        outer.addWidget(self._header)
        editor.setParent(self)
        self.editor = editor
        self.editor.setObjectName("formBuilder.codeViewBody")
        self.editor.setReadOnly(True)
        self.editor.setUndoRedoEnabled(False)
        self.editor.setAccessibleName("Generated Python")
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        outer.addWidget(self.editor, 1)
        self.setFocusProxy(self.editor)
        self._escape = _EscapeFilter(self)
        for target in (self.editor, self._open, self):
            target.installEventFilter(self._escape)
        self.editor.cursorPositionChanged.connect(self._cursor_moved)
        self.editor.viewport().installEventFilter(self._escape)

    def readable_width(self, chars: int) -> int:
        """Pixels the split needs to show ``chars`` characters of a code line at the smallest font ``fit_font`` uses."""
        font = QFont(self.editor.font())
        font.setPointSizeF(min(MIN_POINTS, font.pointSizeF()))
        return self._width_for(chars, QFontMetrics(font).horizontalAdvance("M"))

    def _width_for(self, chars: int, advance: int) -> int:
        gutter = 0
        width_of = getattr(self.editor, "line_number_area_width", None)
        if callable(width_of):
            try:
                gutter = int(width_of())
            except Exception:  # noqa: BLE001
                gutter = 0
        bar = self.editor.verticalScrollBar().sizeHint().width()
        return advance * chars + gutter + bar + 24

    def fit_font(self, chars: int, available: int) -> int:
        """Shrink the code font (down to ``MIN_POINTS``) until ``chars`` characters fit in ``available`` px.

        Returns the characters that fit. Lines longer than that wrap.
        """
        font = QFont(self.editor.font())
        base = self._base_points or font.pointSizeF()
        self._base_points = base
        points = base
        while True:
            font.setPointSizeF(points)
            advance = QFontMetrics(font).horizontalAdvance("M")
            if self._width_for(chars, advance) <= available or points <= MIN_POINTS:
                break
            points = max(MIN_POINTS, points - 0.5)
        if abs(points - self.editor.font().pointSizeF()) > 0.01:
            self.editor.setFont(font)
        return max(0, (available - self._width_for(0, 0)) // max(1, advance))

    def restore_font(self) -> None:
        if self._base_points:
            font = QFont(self.editor.font())
            font.setPointSizeF(self._base_points)
            self.editor.setFont(font)
            self._base_points = 0.0

    # ---- content

    def set_header(self, module_file: str, *, can_open: bool) -> None:
        state = (module_file, bool(can_open))
        if self._header_state == state:
            return
        self._header_state = state
        title = header_text(module_file)
        self._title.setText(title)
        self._title.setAccessibleName(title)
        self._open.setVisible(can_open)

    def text(self) -> str:
        return "" if self._error else self.editor.toPlainText()

    def error_text(self) -> str:
        return self._error

    def show_code(self, text: str, *, apply_marks: bool = True) -> None:
        """Replace the code, keeping the place the reader was at."""
        was_error = bool(self._error)
        self._error = ""
        document = self.editor.document()
        if not was_error and self._last_text == text and document.blockCount() == len(self._last_lines):
            if apply_marks and not self._marks_applied:
                self._apply_marks()
            return
        bar = self.editor.verticalScrollBar()
        keep = bar.value()
        new_lines = text.split("\n")
        patched = False
        if (
            not was_error
            and self._last_text is not None
            and "\r" not in text
            and document.blockCount() == len(self._last_lines)
        ):
            patched = self._patch_document(self._last_lines, new_lines)
        if not patched:
            self._patching = True
            try:
                self.editor.setPlainText(text)
            finally:
                self._patching = False
        if bar.value() != keep:
            bar.setValue(keep)
        self._last_text = text
        self._last_lines = new_lines
        self._marks_applied = False
        if apply_marks:
            self._apply_marks()

    def _patch_document(self, old_lines: List[str], new_lines: List[str]) -> bool:
        """Apply a small line diff with QTextCursor so Qt and Tree-Sitter stay incremental."""
        document = self.editor.document()
        if len(old_lines) == len(new_lines):
            changed = [idx for idx, (old, new) in enumerate(zip(old_lines, new_lines)) if old != new]
            if not changed:
                return True
            if len(changed) > 32:
                return False
            self._patching = True
            try:
                for idx in changed:
                    block = document.findBlockByNumber(idx)
                    if not block.isValid():
                        return False
                    cursor = QTextCursor(block)
                    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                    cursor.insertText(new_lines[idx])
            finally:
                self._patching = False
            return document.blockCount() == len(new_lines)
        if abs(len(new_lines) - len(old_lines)) > 64 or len(old_lines) < 20:
            return False
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        ops = [op for op in matcher.get_opcodes() if op[0] != "equal"]
        if not ops:
            return True
        if len(ops) > 8:
            return False
        if sum(max(i2 - i1, j2 - j1) for _tag, i1, i2, j1, j2 in ops) > 48:
            return False
        if any(i1 == 0 and i2 == len(old_lines) for _tag, i1, i2, _j1, _j2 in ops):
            return False
        self._patching = True
        try:
            for tag, i1, i2, j1, j2 in reversed(ops):
                if tag == "replace" and (i2 - i1) == (j2 - j1):
                    for offset in range(i2 - i1):
                        block = document.findBlockByNumber(i1 + offset)
                        if not block.isValid():
                            return False
                        cursor = QTextCursor(block)
                        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                        cursor.insertText(new_lines[j1 + offset])
                    continue
                cur_count = document.blockCount()
                cursor = QTextCursor(document)
                if i1 < i2:
                    if i2 < cur_count:
                        start_pos = document.findBlockByNumber(i1).position()
                        end_pos = document.findBlockByNumber(i2).position()
                        cursor.setPosition(start_pos)
                        cursor.setPosition(end_pos, QTextCursor.MoveMode.KeepAnchor)
                        replacement = ("\n".join(new_lines[j1:j2]) + "\n") if j2 > j1 else ""
                        cursor.insertText(replacement)
                    else:
                        if i1 == 0:
                            return False
                        prev_block = document.findBlockByNumber(i1 - 1)
                        start_pos = prev_block.position() + len(prev_block.text())
                        cursor.setPosition(start_pos)
                        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
                        replacement = ("\n" + "\n".join(new_lines[j1:j2])) if j2 > j1 else ""
                        cursor.insertText(replacement)
                else:
                    if i1 < cur_count:
                        cursor.setPosition(document.findBlockByNumber(i1).position())
                        cursor.insertText("\n".join(new_lines[j1:j2]) + "\n")
                    else:
                        cursor.movePosition(QTextCursor.MoveOperation.End)
                        cursor.insertText("\n" + "\n".join(new_lines[j1:j2]))
        finally:
            self._patching = False
        return document.blockCount() == len(new_lines)

    def show_error(self, sentence: str) -> None:
        """The reason the code cannot be shown, in place of the code."""
        self._error = sentence
        self._marked = ()
        self._last_text = None
        self._last_lines = []
        self._marks_applied = False
        self._patching = True
        try:
            self.editor.setPlainText(sentence)
        finally:
            self._patching = False
        self._apply_marks()

    # ---- marks

    def mark(self, lines: Sequence[int], scroll_to: Optional[int]) -> None:
        """Mark ``lines`` (0-based) and scroll so ``scroll_to`` is in view."""
        wanted = tuple(lines)
        if wanted == self._marked and scroll_to is None and self._marks_applied:
            return
        self._marked = wanted
        self._apply_marks()
        if scroll_to is None or self._error:
            return
        block = self.editor.document().findBlockByNumber(scroll_to)
        if not block.isValid():
            return
        self._marking = True
        try:
            self.editor.setTextCursor(QTextCursor(block))
            self.editor.centerCursor()
        finally:
            self._marking = False
        self._apply_marks()

    def marked_lines(self) -> Tuple[int, ...]:
        return self._marked

    def first_visible_line(self) -> int:
        return self.editor.firstVisibleBlock().blockNumber()

    def last_visible_line(self) -> int:
        view = self.editor.viewport().rect()
        block = self.editor.cursorForPosition(view.bottomLeft()).block()
        return block.blockNumber()

    def _apply_marks(self) -> None:
        chrome = self._chrome
        fill = QColor(chrome.selected) if chrome is not None else QColor(207, 227, 255)
        selections: List[QTextEdit.ExtraSelection] = []
        document = self.editor.document()
        for number in self._marked:
            block = document.findBlockByNumber(number)
            if not block.isValid():
                continue
            found = QTextEdit.ExtraSelection()
            found.format.setBackground(fill)
            found.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            found.cursor = QTextCursor(block)
            found.cursor.clearSelection()
            selections.append(found)
        self.editor.setExtraSelections(selections)
        self._marks_applied = True

    def _cursor_moved(self) -> None:
        if self._patching:
            self._marks_applied = False
            return
        # The shell's editor clears its extra selections when a read-only cursor moves; marks are ours.
        self._apply_marks()
        if self.editor.hasFocus() and not self._error and not self._marking:
            self.line_clicked.emit(self.editor.textCursor().blockNumber())

    # ---- look

    def apply_chrome(self, chrome: FormChrome) -> None:
        self._chrome = chrome
        self._header.setStyleSheet(
            "QFrame#formBuilder\\.codeViewHeader { background: %s; border-bottom: 1px solid %s; }"
            "QLabel#formBuilder\\.codeViewTitle { color: %s; background: transparent; border: none; }"
            "QPushButton#formBuilder\\.codeViewOpen { color: %s; background: %s;"
            " border: 1px solid %s; border-radius: 3px; padding: 2px 10px; }"
            "QPushButton#formBuilder\\.codeViewOpen:focus { border: %dpx solid %s; }"
            % (
                chrome.panel,
                chrome.border,
                chrome.text,
                chrome.text,
                chrome.input,
                chrome.border,
                chrome.focus_width or 2,
                chrome.accent,
            )
        )
        self.setStyleSheet("QFrame#formBuilder\\.codeView { border-left: 1px solid %s; }" % chrome.border)
        self._apply_marks()


__all__ = ["CodeViewPanel", "OPEN_FILE", "header_text"]
