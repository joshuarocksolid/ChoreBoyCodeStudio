"""Modern Run Log panel with metadata toolbar and rich-text output."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from app.qt.QtCore import QEvent, QObject, Signal
from app.qt.QtGui import QColor, QFont, QHelpEvent, QPalette, QTextCharFormat, QTextCursor
from app.qt.qt_compat import event_pos
from app.qt.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from app.shell.theme_tokens import ShellThemeTokens


@dataclass(frozen=True)
class RunInfo:
    """Lightweight summary of a completed run for toolbar display."""

    run_id: str = ""
    mode: str = ""
    entry_file: str = ""
    exit_code: int | None = None


_TB_START_RE = re.compile(r"^Traceback \(most recent call last\):")
_TB_FILE_RE = re.compile(r"^\s+File \".+\", line \d+")
_TB_EXCEPTION_RE = re.compile(r"^\w[\w.]*(?:Error|Exception|Warning|Exit)(?::\s|$)")


# Known FreeCAD startup noise. Shown dimmed with an explanation, never hidden.
# AppRun echoes the LD_LIBRARY_PATH it sets: HERE/usr/lib/x86_64-linux-gnu:HERE/usr/lib.
_APPRUN_LIBRARY_PATH_RE = re.compile(r"^(?:\[stderr\] )?(/\S*)/usr/lib/x86_64-linux-gnu:\1/usr/lib(?::\S*)?$")
# libspnav (3D mouse support) prints this when a GUI FreeCAD starts with no spacenavd.
_SPNAV_CONNECT_FAILED_RE = re.compile(r"^(?:\[stderr\] )?connect failed: No such file or directory$")

APPRUN_LIBRARY_PATH_TOOLTIP = (
    "FreeCAD startup message, not an error. FreeCAD's AppRun prints the library "
    "path (LD_LIBRARY_PATH) it sets every time a FreeCAD process starts."
)
SPNAV_CONNECT_FAILED_TOOLTIP = (
    "FreeCAD startup message, not an error. When a FreeCAD window opens it looks "
    "for a 3D mouse (spacenav). ChoreBoy has no 3D mouse service, so it prints "
    "this. It is harmless."
)


def startup_noise_tooltip(line: str) -> str | None:
    """Return the explanation for a known, harmless FreeCAD startup line, else ``None``."""
    stripped = line.rstrip()
    if _APPRUN_LIBRARY_PATH_RE.match(stripped):
        return APPRUN_LIBRARY_PATH_TOOLTIP
    if _SPNAV_CONNECT_FAILED_RE.match(stripped):
        return SPNAV_CONNECT_FAILED_TOOLTIP
    return None


def _classify_line(line: str, in_traceback: bool) -> tuple[str, bool]:
    """Return (category, still_in_traceback) for a single log line.

    Categories: 'meta', 'noise', 'error', 'normal'.
    """
    if startup_noise_tooltip(line) is not None:
        return "noise", in_traceback
    if line.startswith("[runner]") or line.startswith("[system]"):
        return "meta", False
    if _TB_START_RE.match(line):
        return "error", True
    if in_traceback:
        if _TB_FILE_RE.match(line) or line.startswith("    "):
            return "error", True
        if _TB_EXCEPTION_RE.match(line):
            return "error", False
        return "normal", False
    if _TB_EXCEPTION_RE.match(line):
        return "error", False
    return "normal", False


_MAX_LOG_BLOCKS = 5000
_TRIM_HIGH_WATER_BLOCKS = 6000


class RunLogPanel(QWidget):
    """Run Log panel with a metadata toolbar and rich-text output area."""

    open_log_requested: Any = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("shell.bottom.runLog")

        self._log_path: str | None = None
        self._in_traceback = False
        self._saw_freecad_window_start = False
        self._col_text = "#E9ECEF"
        self._col_muted = "#ADB5BD"
        self._col_error = "#FF6B6B"
        self._col_success = "#3FB950"
        self._fmt_normal = QTextCharFormat()
        self._fmt_meta = QTextCharFormat()
        self._fmt_error = QTextCharFormat()
        self._rebuild_cached_formats()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # -- toolbar --
        self._toolbar = QWidget(self)
        self._toolbar.setObjectName("shell.bottom.runLog.toolbar")
        tb = QHBoxLayout(self._toolbar)
        tb.setContentsMargins(8, 3, 8, 3)
        tb.setSpacing(8)

        self._status_dot = QLabel(self._toolbar)
        self._status_dot.setObjectName("shell.bottom.runLog.statusDot")
        self._status_dot.setFixedSize(8, 8)
        self._status_dot.setProperty("runLogState", "idle")
        tb.addWidget(self._status_dot)

        self._meta_label = QLabel("", self._toolbar)
        self._meta_label.setObjectName("shell.bottom.runLog.metaLabel")
        self._meta_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(self._meta_label)

        self._open_btn = QToolButton(self._toolbar)
        self._open_btn.setText("Open Log")
        self._open_btn.setObjectName("shell.bottom.runLog.openBtn")
        self._open_btn.setAutoRaise(True)
        self._open_btn.setToolTip("Open the log file in the editor")
        self._open_btn.clicked.connect(self._on_open_clicked)
        self._open_btn.setVisible(False)
        tb.addWidget(self._open_btn)

        self._clear_btn = QToolButton(self._toolbar)
        self._clear_btn.setText("Clear")
        self._clear_btn.setObjectName("shell.bottom.runLog.clearBtn")
        self._clear_btn.setAutoRaise(True)
        self._clear_btn.setToolTip("Clear the Run Log display")
        self._clear_btn.clicked.connect(self.clear)
        tb.addWidget(self._clear_btn)

        root.addWidget(self._toolbar)

        # -- text area --
        self._text = QTextEdit(self)
        self._text.setObjectName("shell.bottom.runLog.textArea")
        self._text.setReadOnly(True)
        self._text.setLineWrapMode(QTextEdit.WidgetWidth)
        mono = QFont("Monospace", 10)
        mono.setStyleHint(QFont.Monospace)
        self._text.setFont(mono)
        self._text.viewport().installEventFilter(self)
        root.addWidget(self._text, 1)

    # -- public API --------------------------------------------------------

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if watched is self._text.viewport() and event.type() == QEvent.MouseButtonRelease:
            if self._activate_anchor(event):
                return True
        if watched is self._text.viewport() and event.type() == QEvent.ToolTip:
            assert isinstance(event, QHelpEvent)
            tip = self._text.cursorForPosition(event.pos()).charFormat().toolTip()
            if tip:
                QToolTip.showText(event.globalPos(), tip, self._text)
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        return super().eventFilter(watched, event)

    def apply_theme(self, tokens: "ShellThemeTokens") -> None:
        self._col_text = tokens.text_primary
        self._col_muted = tokens.text_muted
        self._col_error = tokens.diag_error_color
        self._col_success = tokens.debug_running_color
        self._rebuild_cached_formats()

        pal = self._text.palette()
        pal.setColor(QPalette.Base, QColor(tokens.editor_bg))
        pal.setColor(QPalette.Text, QColor(tokens.text_primary))
        self._text.setPalette(pal)

        self._reformat_current_content()

    @property
    def saw_freecad_window_start(self) -> bool:
        """True once the current run printed libspnav's line, i.e. it opened a FreeCAD window.

        ChoreBoy's AppArmor profile denies ``/proc``, so this output is the only
        sign CBCS gets that a run started a GUI FreeCAD.
        """
        return self._saw_freecad_window_start

    def begin_run(self, run_info: RunInfo | None = None) -> None:
        """Clear display and set toolbar to 'running' for a new session."""
        self._in_traceback = False
        self._saw_freecad_window_start = False
        self._log_path = None
        self._open_btn.setVisible(False)
        self._text.clear()
        self._update_toolbar(run_info)
        self._set_status("running")

    def append_live_line(self, text: str, *, stream: str = "stdout") -> None:
        """Append one or more output lines with color classification and auto-scroll."""
        raw_lines = text.rstrip().splitlines()
        if not raw_lines:
            return
        prefix = ""
        if stream == "stderr":
            prefix = "[stderr] "
        elif stream == "system":
            prefix = "[system] "

        runs: list[tuple[QTextCharFormat, list[str]]] = []
        has_link_resolver = _RUN_LINK_RESOLVER is not None
        for raw_line in raw_lines:
            display = f"{prefix}{raw_line}" if prefix else raw_line
            category, self._in_traceback = _classify_line(display, self._in_traceback)
            if category == "noise":
                fmt = self._format_for_category("noise", display)
                if _SPNAV_CONNECT_FAILED_RE.match(display):
                    self._saw_freecad_window_start = True
            elif category == "meta":
                fmt = self._fmt_meta
            elif category == "error":
                fmt = self._fmt_error
            else:
                fmt = self._fmt_normal
            if has_link_resolver:
                fmt = self._with_run_link(fmt, display)
            if runs and runs[-1][0] is fmt:
                runs[-1][1].append(display)
            else:
                runs.append((fmt, [display]))

        cursor = self._text.textCursor()
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.End)
        needs_leading_newline = cursor.position() > 0
        for fmt, batch in runs:
            chunk = "\n".join(batch)
            if needs_leading_newline:
                chunk = "\n" + chunk
            else:
                needs_leading_newline = True
            cursor.insertText(chunk, fmt)
        self._trim_excess_blocks(cursor)
        cursor.endEditBlock()

        self._text.moveCursor(QTextCursor.End)

    def _trim_excess_blocks(self, cursor: QTextCursor) -> None:
        doc = self._text.document()
        excess = doc.blockCount() - _TRIM_HIGH_WATER_BLOCKS
        if excess <= 0:
            return
        drop_count = doc.blockCount() - _MAX_LOG_BLOCKS
        cutoff_block = doc.findBlockByNumber(drop_count)
        if not cutoff_block.isValid():
            return
        cursor.setPosition(0)
        cursor.setPosition(cutoff_block.position(), QTextCursor.KeepAnchor)
        cursor.removeSelectedText()

    def end_run(self, run_info: RunInfo | None = None, *, log_path: str | None = None) -> None:
        """Update toolbar status after a run finishes, keeping streamed content."""
        self._in_traceback = False
        if log_path:
            self._log_path = log_path
            self._open_btn.setVisible(True)
        self._update_toolbar(run_info)

    def set_log_content(
        self,
        text: str,
        *,
        run_info: RunInfo | None = None,
        log_path: str | None = None,
    ) -> None:
        self._log_path = log_path
        self._open_btn.setVisible(bool(log_path))
        self._update_toolbar(run_info)
        self._render_log_text(text)

    def set_empty(self, message: str = "(No run log available)") -> None:
        self._log_path = None
        self._open_btn.setVisible(False)
        self._meta_label.setText("")
        self._set_status("idle")
        self._text.clear()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self._col_muted))
        cursor = self._text.textCursor()
        cursor.insertText(message, fmt)

    def clear(self) -> None:
        self._log_path = None
        self._open_btn.setVisible(False)
        self._meta_label.setText("")
        self._set_status("idle")
        self._text.clear()

    # -- internals ---------------------------------------------------------

    def _rebuild_cached_formats(self) -> None:
        self._fmt_normal = self._format_for_category("normal")
        self._fmt_meta = self._format_for_category("meta")
        self._fmt_error = self._format_for_category("error")

    def _format_for_category(self, category: str, line: str = "") -> QTextCharFormat:
        fmt = QTextCharFormat()
        if category == "noise":
            fmt.setForeground(QColor(self._col_muted))
            fmt.setFontItalic(True)
            fmt.setToolTip(startup_noise_tooltip(line) or "")
        elif category == "meta":
            fmt.setForeground(QColor(self._col_muted))
        elif category == "error":
            fmt.setForeground(QColor(self._col_error))
        else:
            fmt.setForeground(QColor(self._col_text))
        return fmt

    def _update_toolbar(self, info: RunInfo | None) -> None:
        if info is None:
            self._meta_label.setText("")
            self._set_status("idle")
            return

        parts: list[str] = []
        if info.mode:
            parts.append(info.mode.replace("_", " ").title())
        if info.entry_file:
            parts.append(info.entry_file)
        if info.run_id:
            short_id = info.run_id[-8:] if len(info.run_id) > 8 else info.run_id
            parts.append(f"({short_id})")
        self._meta_label.setText("  \u2022  ".join(parts))

        if info.exit_code is None:
            self._set_status("idle")
        elif info.exit_code == 0:
            self._set_status("success")
        else:
            self._set_status("error")

    def _set_status(self, state: str) -> None:
        self._status_dot.setProperty("runLogState", state)
        self._status_dot.style().unpolish(self._status_dot)
        self._status_dot.style().polish(self._status_dot)

    def _render_log_text(self, text: str) -> None:
        self._text.clear()
        if not text:
            return

        fmt_normal = self._fmt_normal
        fmt_meta = self._fmt_meta
        fmt_error = self._fmt_error
        has_link_resolver = _RUN_LINK_RESOLVER is not None

        in_traceback = False
        runs: list[tuple[QTextCharFormat, list[str]]] = []
        for line in text.splitlines():
            category, in_traceback = _classify_line(line, in_traceback)
            if category == "noise":
                fmt = self._format_for_category("noise", line)
            elif category == "meta":
                fmt = fmt_meta
            elif category == "error":
                fmt = fmt_error
            else:
                fmt = fmt_normal
            if has_link_resolver:
                fmt = self._with_run_link(fmt, line)
            if runs and runs[-1][0] is fmt:
                runs[-1][1].append(line)
            else:
                runs.append((fmt, [line]))

        cursor = self._text.textCursor()
        cursor.beginEditBlock()
        first = True
        for fmt, batch in runs:
            chunk = "\n".join(batch)
            if not first:
                chunk = "\n" + chunk
            first = False
            cursor.insertText(chunk, fmt)
        cursor.endEditBlock()
        self._text.moveCursor(QTextCursor.Start)

    def _reformat_current_content(self) -> None:
        """Re-render existing text with updated theme colors."""
        raw = self._text.toPlainText()
        if raw:
            self._render_log_text(raw)

    def _on_open_clicked(self) -> None:
        if self._log_path:
            self.open_log_requested.emit(self._log_path)

    def activate_run_link(self, line: str) -> bool:
        """Run the first registered run-link whose ``match`` accepts ``line``."""
        found = _first_run_link(line)
        if found is None:
            return False
        link, target = found
        link.activate(target)
        return True

    def _with_run_link(self, fmt: QTextCharFormat, line: str) -> QTextCharFormat:
        found = _first_run_link(line)
        if found is None:
            return fmt
        _link, target = found
        linked = QTextCharFormat(fmt)
        linked.setAnchor(True)
        linked.setAnchorHref(target)
        return linked

    def _activate_anchor(self, event: QEvent) -> bool:
        cursor = self._text.cursorForPosition(event_pos(event))
        if not cursor.charFormat().anchorHref():
            return False
        return self.activate_run_link(cursor.block().text())


_RunLinkResolver = Optional[Callable[[str], Optional[tuple]]]
_RUN_LINK_RESOLVER: _RunLinkResolver = None


def set_run_link_resolver(resolver: _RunLinkResolver) -> None:
    """Install the form builder's run-link lookup. The shell does not import it."""
    global _RUN_LINK_RESOLVER
    _RUN_LINK_RESOLVER = resolver


def _first_run_link(line: str) -> Optional[tuple]:
    resolver = _RUN_LINK_RESOLVER
    if resolver is None:
        return None
    try:
        return resolver(line)
    except Exception:
        return None
