"""Frameless popup hosting the completion list, its footer and the docs pane."""

from __future__ import annotations

from app.qt.QtCore import Qt, Signal
from app.qt.QtGui import QFont, QHideEvent, QShowEvent
from app.qt.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.editors.completion_popup.completion_docs_panel import CompletionDocsPanel
from app.editors.completion_popup.completion_list_view import CompletionListView
from app.shell.theme_tokens import ShellThemeTokens

OUTER_MARGINS = (0, 0, 0, 0)


class CompletionPopupContainer(QFrame):
    """Top-level ``Qt.Popup`` window; the host widget keeps keyboard focus."""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CompletionPopupContainer")
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        # No translucent margin or drop shadow: ChoreBoy's fluxbox desktop has no
        # compositor, so a translucent shadow margin paints as a black frame.
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        self._chrome = QFrame(self)
        self._chrome.setObjectName("CompletionPopupChrome")
        outer_layout = QHBoxLayout(self)
        outer_layout.setContentsMargins(*OUTER_MARGINS)
        outer_layout.addWidget(self._chrome)

        chrome_layout = QHBoxLayout(self._chrome)
        chrome_layout.setContentsMargins(1, 1, 1, 1)
        chrome_layout.setSpacing(0)

        left = QVBoxLayout()
        left.setContentsMargins(0, 2, 0, 0)
        left.setSpacing(0)
        self._list_view = CompletionListView(self._chrome)
        left.addWidget(self._list_view, 0)
        self._footer = QLabel(self._chrome)
        self._footer.setObjectName("CompletionPopupFooter")
        footer_font = QFont(self._footer.font())
        footer_font.setPointSizeF(max(7.5, footer_font.pointSizeF() - 1.0))
        self._footer.setFont(footer_font)
        left.addWidget(self._footer, 0)
        left.addStretch(1)
        chrome_layout.addLayout(left, 0)

        self._separator = QFrame(self._chrome)
        self._separator.setObjectName("CompletionPopupSeparator")
        self._separator.setFrameShape(QFrame.VLine)
        self._separator.setFrameShadow(QFrame.Plain)
        self._separator.setFixedWidth(1)
        chrome_layout.addWidget(self._separator)

        self._docs_panel = CompletionDocsPanel(self._chrome)
        chrome_layout.addWidget(self._docs_panel, 0)

        self._docs_visible = True
        self._pending_theme_tokens: ShellThemeTokens | None = None
        self._applied_theme_tokens: ShellThemeTokens | None = None
        self._list_view.current_item_changed.connect(self._docs_panel.set_item)

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        pending = self._pending_theme_tokens
        if pending is not None:
            self._pending_theme_tokens = None
            self._apply_theme_now(pending)

    def hideEvent(self, event: QHideEvent) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.closed.emit()

    def apply_theme(self, tokens: ShellThemeTokens) -> None:
        if not self.isVisible():
            self._pending_theme_tokens = tokens
            return
        self._pending_theme_tokens = None
        self._apply_theme_now(tokens)

    def _apply_theme_now(self, tokens: ShellThemeTokens) -> None:
        if tokens == self._applied_theme_tokens:
            return
        self._applied_theme_tokens = tokens
        bg = tokens.popup_bg or tokens.panel_bg
        border = tokens.popup_border or tokens.border
        self.setStyleSheet(
            f"""
            QFrame#CompletionPopupChrome {{
                background-color: {bg};
                border: 1px solid {border};
            }}
            QFrame#CompletionPopupSeparator {{
                background-color: {border};
                border: none;
            }}
            QLabel#CompletionPopupFooter {{
                color: {tokens.text_muted};
                background: transparent;
                padding: 2px 8px 4px 8px;
            }}
            """
        )
        self._list_view.apply_theme(tokens)
        self._docs_panel.apply_theme(tokens)

    def set_docs_visible(self, visible: bool) -> None:
        self._docs_visible = visible
        self._docs_panel.setVisible(visible)
        self._separator.setVisible(visible)

    def docs_visible(self) -> bool:
        return self._docs_visible

    def set_footer_text(self, text: str) -> None:
        self._footer.setText(text)

    def footer_text(self) -> str:
        return self._footer.text()

    def list_view(self) -> CompletionListView:
        return self._list_view

    def docs_panel(self) -> CompletionDocsPanel:
        return self._docs_panel
