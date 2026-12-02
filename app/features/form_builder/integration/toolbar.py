"""Form Builder tab toolbar, notice bar, and shared toolbar widget helpers."""

from __future__ import annotations

import logging
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.qt.QtCore import QSize, Qt
from app.qt.QtGui import QColor, QIcon, QPainter, QPalette
from app.qt.QtWidgets import (
    QActionGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from app.features.form_builder.integration.chrome import chrome_for
from app.features.form_builder.integration.overlay_ext import default_registry as overlay_kinds
from app.features.form_builder.qtside.icons import paint_glyph
from app.features.form_builder.qtside.theme.metrics import (
    CHEVRON_SMALL,
    DIVIDER,
    ICON,
    ICON_BUTTON,
    S1,
    S2,
    TOOLBAR,
    ZOOM_READOUT,
)
from app.shell.theme_tokens import ShellThemeTokens
from app.shell.toolbar_style import flat_tool_button_qss, mode_group_qss

logger = logging.getLogger(__name__)

Choice = Tuple[str, Callable[[], None]]


def _overlay_registry() -> Any:
    """Resolve overlay kinds, honoring tests that monkeypatch workbench.overlay_kinds."""
    workbench_mod = sys.modules.get("app.features.form_builder.integration.workbench")
    hook = getattr(workbench_mod, "overlay_kinds", None) if workbench_mod is not None else None
    if callable(hook):
        return hook()
    return overlay_kinds()


def _strong() -> Qt.FocusPolicy:
    return getattr(getattr(Qt, "FocusPolicy", Qt), "StrongFocus")


def _transparent() -> Qt.WidgetAttribute:
    return getattr(getattr(Qt, "WidgetAttribute", Qt), "WA_TransparentForMouseEvents")


def _align(*names: str) -> Qt.Alignment:
    flag = getattr(Qt, "AlignmentFlag", Qt)
    value = getattr(flag, names[0])
    for name in names[1:]:
        value = value | getattr(flag, name)
    return value


def _top_left() -> Qt.Alignment:
    return _align("AlignLeft", "AlignTop")


def _center() -> Qt.Alignment:
    return _align("AlignHCenter", "AlignVCenter")


def _policy(name: str) -> QSizePolicy.Policy:
    return getattr(getattr(QSizePolicy, "Policy", QSizePolicy), name)


def _without_shortcut(tip: str) -> str:
    cut = tip.rfind(" (")
    if cut > 0 and tip.endswith(")"):
        return tip[:cut]
    return tip


def _assign_tool(button: QToolButton, enabled: bool, tip: str) -> None:
    """Skip setters that would emit for a value the button already has."""
    if button.isEnabled() != enabled:
        button.setEnabled(enabled)
    if button.toolTip() != tip:
        button.setToolTip(tip)
    name = _control_name(button.text(), tip)
    if button.accessibleName() != name:
        button.setAccessibleName(name)


def _control_name(text: str, tip: str) -> str:
    # A glyph has no letters. Its name is the tooltip, and the shortcut parenthesis is not part of that name.
    if any(ch.isalnum() for ch in text):
        return text
    return _without_shortcut(tip or text)


def _name_tabs(tabs: QTabWidget, name: str) -> None:
    from app.features.form_builder.qtside.theme.tabs import configure_tab_widget

    tabs.setAccessibleName(name)
    tabs.tabBar().setAccessibleName(name)
    configure_tab_widget(tabs)


def _button_style(name: str) -> Qt.ToolButtonStyle:
    return getattr(getattr(Qt, "ToolButtonStyle", Qt), name)


def _dpr(widget: QWidget) -> float:
    reader = getattr(widget, "devicePixelRatioF", None)
    if callable(reader):
        return float(reader())
    return float(widget.devicePixelRatio())


def _glyph_icon(glyph: str, color: str, faint: str, logical: int, dpr: float) -> QIcon:
    try:
        normal = paint_glyph(glyph, color, logical, dpr)
        quiet = paint_glyph(glyph, faint, logical, dpr)
    except KeyError:
        return QIcon()
    icon = QIcon()
    mode = getattr(QIcon, "Mode", QIcon)
    icon.addPixmap(normal, getattr(mode, "Normal"))
    icon.addPixmap(normal, getattr(mode, "Active"))
    icon.addPixmap(quiet, getattr(mode, "Disabled"))
    return icon


def _paint_glyph(button: QToolButton, glyph: str, tokens: ShellThemeTokens, logical: int) -> None:
    color = tokens.icon_primary or tokens.text_primary
    faint = tokens.gutter_text or color
    icon = _glyph_icon(glyph, color, faint, logical, _dpr(button))
    if icon.isNull():
        return
    button.setIcon(icon)
    button.setIconSize(QSize(logical, logical))


_NAME_ROW_PX = 24

_TOOL_GLYPHS = (
    ("undo", "undo"),
    ("redo", "redo"),
    ("zoom_out", "minus"),
    ("zoom_in", "plus"),
    ("preview", "play"),
    ("overflow", "more"),
    ("tab_order", "tab_order"),
    ("buddies", "buddy"),
)
_SHORT_HEIGHT = 560
_UNDER_MIN = 160
_CANVAS_MIN = 200
_RAIL_GLYPHS = {
    "formBuilder.leftRail.outline": "outline",
    "formBuilder.leftRail.insert": "insert",
    "formBuilder.rightRail.properties": "properties",
    "formBuilder.rightRail.behavior": "behavior",
    "formBuilder.pin": "pin",
}


def _button(text: str, name: str, tip: str, parent: QWidget) -> QPushButton:
    button = QPushButton(text, parent)
    button.setObjectName(name)
    button.setToolTip(tip)
    button.setAccessibleName(_control_name(text, tip))
    button.setFocusPolicy(_strong())
    return button


def _tool(text: str, name: str, tip: str, parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setObjectName(name)
    button.setText(text)
    button.setToolTip(tip)
    button.setAccessibleName(_control_name(text, tip))
    button.setFocusPolicy(_strong())
    button.setAutoRaise(True)
    button.setToolButtonStyle(getattr(Qt, "ToolButtonTextOnly"))
    return button


class _ChevronTool(QToolButton):
    """A toolbar menu button with an 8 px chevron and a 4 px gap. The style arrow stays hidden."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._ink = ""
        pad = CHEVRON_SMALL + S1 + S1
        self.setStyleSheet(
            "QToolButton { padding-right: %dpx; }"
            "QToolButton::menu-indicator { image: none; width: 0px; height: 0px; }"
            % pad
        )

    def set_chevron_ink(self, color: str) -> None:
        self._ink = color
        self.update()

    def paintEvent(self, event: object) -> None:  # noqa: N802
        super().paintEvent(event)  # type: ignore[arg-type]
        if not self._ink:
            return
        painter = QPainter(self)
        try:
            dpr = float(self.devicePixelRatioF()) if hasattr(self, "devicePixelRatioF") else 1.0
            pixmap = paint_glyph("chevron_down", self._ink, CHEVRON_SMALL, dpr)
            painter.drawPixmap(
                self.width() - CHEVRON_SMALL - S1,
                max(0, (self.height() - CHEVRON_SMALL) // 2),
                pixmap,
            )
        finally:
            painter.end()


def _chevron_tool(text: str, name: str, tip: str, parent: QWidget) -> _ChevronTool:
    button = _ChevronTool(parent)
    button.setObjectName(name)
    button.setText(text)
    button.setToolTip(tip)
    button.setAccessibleName(_control_name(text, tip))
    button.setFocusPolicy(_strong())
    button.setAutoRaise(True)
    button.setToolButtonStyle(getattr(Qt, "ToolButtonTextOnly"))
    return button


def problems_link_color(tokens: ShellThemeTokens) -> str:
    """Body text colour: it clears 4.5:1 (7:1 in high contrast) on the panel in every theme."""
    return tokens.text_primary


class NoticeBar(QFrame):
    """One info bar for a recovered draft or a file that changed on disk."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("formBuilder.notice")
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(8, 4, 4, 4)
        self._row.setSpacing(6)
        self._label = QLabel(self)
        self._label.setObjectName("formBuilder.noticeText")
        self._label.setWordWrap(True)
        self._row.addWidget(self._label, 1)
        self._buttons: List[QPushButton] = []
        self.hide()

    def show_choices(self, text: str, choices: Sequence[Choice]) -> None:
        self._label.setText(text)
        self._label.setAccessibleName(text)
        for button in self._buttons:
            self._row.removeWidget(button)
            button.deleteLater()
        self._buttons = []
        for label, callback in choices:
            button = _button(label, "formBuilder.noticeButton", label, self)
            button.clicked.connect(callback)
            self._row.addWidget(button, 0)
            self._buttons.append(button)
        self.show()

    def dismiss(self) -> None:
        self.hide()

    def apply_theme(self, tokens: ShellThemeTokens) -> None:
        """Body text on the panel, like the rest of the tab: 4.5:1, 7:1 in high contrast.

        The bar is the surface's child, not the workbench's, so the workbench sheet never reached it.
        """
        self.setStyleSheet(
            "QFrame#formBuilder\\.notice { background: %s; border: 1px solid %s; }"
            "QLabel#formBuilder\\.noticeText { color: %s; background: transparent; border: none; }"
            "QPushButton#formBuilder\\.noticeButton {"
            " color: %s; background: %s; border: 1px solid %s; padding: 2px 8px; }"
            "QPushButton#formBuilder\\.noticeButton:focus { border: %dpx solid %s; }"
            % (
                tokens.panel_bg,
                tokens.border,
                tokens.text_primary,
                tokens.text_primary,
                tokens.input_bg,
                tokens.border,
                tokens.focus_border_width,
                tokens.accent,
            )
        )


class FormToolbar(QWidget):
    """36 px bar. Design | XML replaces the single View XML toggle."""

    def __init__(
        self,
        parent: QWidget,
        *,
        on_design: Callable[[], None],
        on_xml: Callable[[bool], None],
        on_undo: Callable[[], None],
        on_redo: Callable[[], None],
        on_zoom_out: Optional[Callable[[], None]] = None,
        on_zoom_in: Optional[Callable[[], None]] = None,
        on_zoom_to: Optional[Callable[[float], None]] = None,
        on_zoom_fit: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._run_behavior: Optional[QToolButton] = None
        self.setObjectName("formBuilder.toolbar")
        self.setFixedHeight(TOOLBAR)
        row = QHBoxLayout(self)
        row.setContentsMargins(S2, 0, S2, 0)
        row.setSpacing(S1)

        self._mode = QWidget(self)
        self._mode.setObjectName("formBuilder.modeGroup")
        self._mode.setAccessibleName("Design or XML")
        mode_row = QHBoxLayout(self._mode)
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(0)
        self.design = _tool("Design", "formBuilder.design", "Design", self._mode)
        self.design.setCheckable(True)
        self.design.setChecked(True)
        self.design.clicked.connect(on_design)
        self.xml = _tool("XML", "formBuilder.viewXml", "View XML (Ctrl+Shift+V)", self._mode)
        self.xml.setCheckable(True)
        self.xml.toggled.connect(on_xml)
        mode_row.addWidget(self.design)
        mode_row.addWidget(self.xml)
        row.addWidget(self._mode, 0)
        row.addWidget(_toolbar_divider(self))

        self.tab_order = _tool("Tab order", "formBuilder.tabOrder", "Tab order (F8)", self)
        self.tab_order.setCheckable(True)
        self.tab_order.setProperty("formBuilder.fullLabel", "Tab order")
        self.buddies = _tool("Buddies", "formBuilder.buddies", "Buddies (F7)", self)
        self.buddies.setCheckable(True)
        self.buddies.setProperty("formBuilder.fullLabel", "Buddies")
        row.addWidget(self.tab_order)
        row.addWidget(self.buddies)
        # Registered overlay kinds (integration/overlay_ext, M6.0s) add a toggle after Buddies.
        self.overlay_toggles: Dict[str, QToolButton] = {}
        for kind in _overlay_registry().kinds():
            if kind.toggle is None:
                continue
            toggle = _tool(kind.toggle.label, "formBuilder.overlay.%s" % kind.kind, kind.toggle.tooltip, self)
            toggle.setCheckable(True)
            toggle.setProperty("formBuilder.fullLabel", kind.toggle.label)
            toggle.setToolButtonStyle(_button_style("ToolButtonTextBesideIcon"))
            self.overlay_toggles[kind.kind] = toggle
            row.addWidget(toggle)
        row.addWidget(_toolbar_divider(self))

        self.undo = _tool("", "formBuilder.undo", "Undo (Ctrl+Z)", self)
        self.redo = _tool("", "formBuilder.redo", "Redo (Ctrl+Shift+Z)", self)
        self.undo.clicked.connect(on_undo)
        self.redo.clicked.connect(on_redo)
        row.addWidget(self.undo)
        row.addWidget(self.redo)
        row.addWidget(_toolbar_divider(self))

        zoom_ready = None not in (on_zoom_out, on_zoom_in, on_zoom_to, on_zoom_fit)
        self.zoom_out = _tool(
            "",
            "formBuilder.zoomOut",
            "Zoom out" if zoom_ready else "Zoom is not available yet",
            self,
        )
        self.zoom_label = _chevron_tool(
            "100%",
            "formBuilder.zoomLabel",
            "Choose a zoom" if zoom_ready else "Zoom is not available yet",
            self,
        )
        self.zoom_in = _tool(
            "",
            "formBuilder.zoomIn",
            "Zoom in" if zoom_ready else "Zoom is not available yet",
            self,
        )
        if zoom_ready:
            assert on_zoom_out is not None and on_zoom_in is not None
            assert on_zoom_to is not None and on_zoom_fit is not None
            self.zoom_out.clicked.connect(on_zoom_out)
            self.zoom_in.clicked.connect(on_zoom_in)
            self.zoom_label.setPopupMode(getattr(QToolButton, "ToolButtonPopupMode", QToolButton).InstantPopup)
            zoom_menu = QMenu(self.zoom_label)
            zoom_menu.setObjectName("formBuilder.zoomMenu")
            zoom_menu.addAction("Fit").triggered.connect(on_zoom_fit)
            for percent in (50, 75, 100, 150, 200):
                action = zoom_menu.addAction("%d%%" % percent)
                action.triggered.connect(lambda _checked=False, value=percent: on_zoom_to(value / 100.0))
            self.zoom_label.setMenu(zoom_menu)
        else:
            for button in (self.zoom_out, self.zoom_label, self.zoom_in):
                button.setEnabled(False)
        for button in (self.zoom_out, self.zoom_label, self.zoom_in):
            row.addWidget(button)
        row.addWidget(_toolbar_divider(self))
        self.text_size = _chevron_tool("Aa", "formBuilder.textSize", "Text size is not available yet", self)
        self.two_widths = _chevron_tool("Widths", "formBuilder.twoWidths", "Two widths is not available yet", self)
        self.text_size.setEnabled(False)
        self.two_widths.setEnabled(False)
        row.addWidget(self.text_size)
        row.addWidget(self.two_widths)
        row.addWidget(_toolbar_divider(self))

        self.preview = _tool("Preview", "formBuilder.preview", "Preview (Ctrl+Shift+R)", self)
        self.preview.setEnabled(False)
        row.addWidget(self.preview)

        self.overflow = QToolButton(self)
        self.overflow.setObjectName("formBuilder.overflow")
        self.overflow.setText("")
        self.overflow.setToolTip("More")
        self.overflow.setAccessibleName("More")
        self.overflow.setAutoRaise(True)
        self.overflow.setToolButtonStyle(_button_style("ToolButtonIconOnly"))
        self.overflow.setFocusPolicy(_strong())
        self.overflow.setPopupMode(getattr(QToolButton, "ToolButtonPopupMode", QToolButton).InstantPopup)
        self._menu = QMenu(self.overflow)
        self._text_menu_action = self._menu.addAction("Text size")
        self._text_menu_action.setEnabled(False)
        self._widths_menu_action = self._menu.addAction("Two widths")
        self._widths_menu_action.setEnabled(False)
        self.overflow.setMenu(self._menu)
        self.overflow.hide()
        row.addWidget(self.overflow)

        row.addStretch(1)
        self.save_state = QLabel(self)
        self.save_state.setObjectName("formBuilder.saveState")
        self.save_state.setAccessibleName("Save state")
        self.save_state.setMinimumWidth(0)
        self._save_full = ""
        row.addWidget(self.save_state, 0)
        self._tokens: Optional[ShellThemeTokens] = None
        self._compact = False
        icon_only = _button_style("ToolButtonIconOnly")
        for button in (self.undo, self.redo, self.zoom_out, self.zoom_in, self.overflow):
            button.setToolButtonStyle(icon_only)
            button.setFixedSize(ICON_BUTTON, ICON_BUTTON)
        self.zoom_label.setFixedWidth(ZOOM_READOUT)
        self.zoom_label.setFixedHeight(ICON_BUTTON)
        beside = _button_style("ToolButtonTextBesideIcon")
        self.tab_order.setToolButtonStyle(beside)
        self.buddies.setToolButtonStyle(beside)
        self.preview.setToolButtonStyle(beside)
        self._lock_mode_labels()

    def attach_preview(self, preview: object) -> None:
        """Turn on text size and two widths. Both stay off the document."""
        self.text_size.setEnabled(True)
        self.text_size.setToolTip("Text size")
        self.text_size.setAccessibleName("Text size")
        self.two_widths.setEnabled(True)
        self.two_widths.setToolTip("Two widths")
        self.two_widths.setAccessibleName("Two widths")
        menu = QMenu(self.text_size)
        menu.setObjectName("formBuilder.textSizeMenu")
        _add_heading(menu, "Text size")
        text_actions = []
        for label, factor in (("Smaller", 0.85), ("Normal", 1.0), ("Larger", 1.25), ("Largest", 1.5)):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, value=factor, target=preview: target.set_text_factor(value))
            text_actions.append((action, factor))
        menu.addSeparator()
        _add_heading(menu, "Screen scale")
        screen_actions = []
        for percent in (100, 125, 150, 200):
            action = menu.addAction("%d%%" % percent)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, value=percent, target=preview: target.set_screen(value))
            screen_actions.append((action, percent))

        def _mark_preview() -> None:
            choice = preview.preview_choice()
            factor, screen, absolute = choice
            for item, value in text_actions:
                item.setChecked(absolute is None and abs(float(factor) - float(value)) < 0.001)
            for item, value in screen_actions:
                item.setChecked(int(screen) == int(value))

        menu.aboutToShow.connect(_mark_preview)
        _mark_preview()
        self.text_size.setMenu(menu)
        popup = getattr(getattr(QToolButton, "ToolButtonPopupMode", QToolButton), "InstantPopup")
        self.text_size.setPopupMode(popup)
        self.two_widths.clicked.connect(preview.toggle_widths)
        wide = QMenu(self.two_widths)
        wide.setObjectName("formBuilder.wideMenu")
        for pixels in (1280, 1366, 1920):
            action = wide.addAction("Wide · %d px" % pixels)
            action.triggered.connect(lambda _checked=False, value=pixels, target=preview: target.set_wide(value))
        self._text_menu_action.setEnabled(True)
        self._text_menu_action.triggered.connect(self.text_size.showMenu)
        self._widths_menu_action.setEnabled(True)
        self._widths_menu_action.triggered.connect(preview.toggle_widths)
        self.two_widths.setMenu(wide)
        delayed = getattr(getattr(QToolButton, "ToolButtonPopupMode", QToolButton), "DelayedPopup")
        self.two_widths.setPopupMode(delayed)

    def attach_preview_options(self, control: object, on_preview: Callable[[], None]) -> None:
        """Style and Screen in the Aa menu (UX-PREV-001, R3 178 and 179), and the Preview button (UX-WB-003).

        Both submenus start with the caption that says the canvas never changes (D21). They are
        built each time the menu opens (not when the tab opens, so no settings are read until then), so the
        styles the preview runtime reported and the user's screens are always current.
        """
        menu = self.text_size.menu()
        if menu is None:
            return
        self.preview.setEnabled(True)
        self.preview.setText("Preview")
        self.preview.setToolTip("Preview (Ctrl+Shift+R)")
        self.preview.setAccessibleName("Preview")
        self.preview.setToolButtonStyle(_button_style("ToolButtonTextBesideIcon"))
        self.preview.clicked.connect(lambda _checked=False: on_preview())
        if self._run_behavior is None:
            box = QToolButton(self)
            box.setObjectName("formBuilder.runBehavior")
            box.setText("Run behavior")
            box.setAccessibleName("Run behavior")
            box.setToolTip(
                "Starts checked. Runs checks, steps, and rules, and undoes database changes. Uncheck to see the layout only."
            )
            box.setCheckable(True)
            box.setChecked(True)
            box.setAutoRaise(True)
            box.setFocusPolicy(_strong())
            box.setToolButtonStyle(_button_style("ToolButtonTextOnly"))
            parent = self.preview.parentWidget()
            layout = parent.layout() if parent is not None else None
            if layout is not None:
                layout.insertWidget(layout.indexOf(self.preview) + 1, box)
            self._run_behavior = box
            box.toggled.connect(lambda on: control.set_run_behavior(bool(on)))
        menu.addSeparator()
        _add_heading(menu, "Preview")
        menu.addMenu("Style").setObjectName("formBuilder.previewStyleMenu")
        menu.addMenu("Screen").setObjectName("formBuilder.previewScreenMenu")

        def rebuild() -> None:
            # Looked up each time: the menus belong to Qt, and a Python wrapper kept from addMenu can go stale.
            reload = getattr(control, "reload", None)
            if callable(reload):
                reload()
            style_menu = menu.findChild(QMenu, "formBuilder.previewStyleMenu")
            screen_menu = menu.findChild(QMenu, "formBuilder.previewScreenMenu")
            if style_menu is not None:
                _fill_style_menu(style_menu, control)
            if screen_menu is not None:
                _fill_screen_menu(screen_menu, control)

        menu.aboutToShow.connect(rebuild)

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        self._fit_labels()

    def _fold_targets(self) -> List[QToolButton]:
        return [self.tab_order, self.buddies, *self.overlay_toggles.values()]

    def _lock_mode_labels(self) -> None:
        """Design and XML keep the width of their words. The bar must not middle-elide them."""
        total = 0
        for button, text in ((self.design, "Design"), (self.xml, "XML")):
            if button.text() != text:
                button.setText(text)
            width = button.fontMetrics().horizontalAdvance(text) + 18
            button.setMinimumWidth(width)
            total += width
        self._mode.setMinimumWidth(total)

    def _labeled_width(self) -> int:
        """Width the bar needs when Tab order, Buddies and Connections still show their words."""
        total = self._mode.minimumWidth()
        for button in self._fold_targets():
            label = str(button.property("formBuilder.fullLabel") or "")
            total += button.fontMetrics().horizontalAdvance(label) + ICON + 24
        total += self.preview.fontMetrics().horizontalAdvance(self.preview.text() or "Preview") + ICON + 24
        run = self._run_behavior
        if run is not None:
            total += run.fontMetrics().horizontalAdvance(run.text() or "Run behavior") + 24
        total += ICON_BUTTON * 4 + ZOOM_READOUT
        if self.text_size.isVisible():
            total += self.text_size.sizeHint().width() + self.two_widths.sizeHint().width()
        total += 5 * (1 + S2 + S2) + S2 + S2
        return total

    def _fit_labels(self) -> None:
        """Glyph-only Tab order, Buddies and Connections when the words do not fit.

        Design, XML, Preview and Run behavior keep their words.
        """
        self._lock_mode_labels()
        glyph = self._compact or (self.width() > 0 and self.width() < self._labeled_width())
        icon_style = _button_style("ToolButtonIconOnly")
        text_style = _button_style("ToolButtonTextBesideIcon")
        for button in self._fold_targets():
            label = str(button.property("formBuilder.fullLabel") or "")
            button.setText("" if glyph else label)
            button.setToolButtonStyle(icon_style if glyph else text_style)
            if glyph:
                button.setFixedSize(ICON_BUTTON, ICON_BUTTON)
            else:
                button.setMinimumSize(0, 0)
                button.setMaximumSize(16777215, 16777215)
            button.setAccessibleName(_control_name(button.text(), button.toolTip()))

    def set_undo(self, enabled: bool, tip: str) -> None:
        # The icon already carries a disabled pixmap. Repainting every edit
        # walked the toolbar glyphs for a state Qt already has.
        _assign_tool(self.undo, enabled, tip)

    def set_redo(self, enabled: bool, tip: str) -> None:
        _assign_tool(self.redo, enabled, tip)

    def set_save(self, text: str, *, error: bool, tokens: Optional[ShellThemeTokens]) -> None:
        self._save_full = text
        shown = self._elide_save(text)
        if self.save_state.text() != shown:
            self.save_state.setText(shown)
        tip = text if shown != text else ""
        if self.save_state.toolTip() != tip:
            self.save_state.setToolTip(tip)
        if tokens is None:
            return
        # A saved file that could not write its neighbor is not an error colour.
        color = (tokens.diag_error_color or tokens.accent) if error else (tokens.gutter_text or tokens.text_muted or tokens.text_primary)
        style = "QLabel#formBuilder\\.saveState { color: %s; background: transparent; border: none; }" % color
        if self.save_state.styleSheet() != style:
            self.save_state.setStyleSheet(style)

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._fit_labels()
        full = getattr(self, "_save_full", "")
        if not full:
            return
        shown = self._elide_save(full)
        if self.save_state.text() != shown:
            self.save_state.setText(shown)
        tip = full if shown != full else ""
        if self.save_state.toolTip() != tip:
            self.save_state.setToolTip(tip)

    def _elide_save(self, text: str) -> str:
        if not text:
            return ""
        width = self.save_state.width()
        if width < 48:
            return text
        mode = getattr(getattr(Qt, "TextElideMode", Qt), "ElideRight")
        return self.save_state.fontMetrics().elidedText(text, mode, width)

    def apply_theme(self, tokens: ShellThemeTokens) -> None:
        self._tokens = tokens
        self.setStyleSheet(_toolbar_qss(tokens))
        fill = QColor(tokens.panel_bg)
        ink = QColor(tokens.text_primary)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, fill)
        palette.setColor(QPalette.ColorRole.WindowText, ink)
        palette.setColor(QPalette.ColorRole.Button, fill)
        palette.setColor(QPalette.ColorRole.ButtonText, ink)
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        self._paint_glyphs()
        self._paint_label_ink(tokens)
        from app.features.form_builder.integration.context_menu import paint_menu

        for menu in (self.text_size.menu(), self.two_widths.menu(), self.zoom_label.menu()):
            if menu is not None:
                paint_menu(menu, chrome_for(tokens))

    def _paint_label_ink(self, tokens: ShellThemeTokens) -> None:
        """Button text follows the tokens. A raised tool button otherwise keeps the palette ink."""
        ink = QColor(tokens.text_primary)
        quiet = QColor(tokens.text_muted or tokens.text_primary)
        for button in self.findChildren(QToolButton):
            palette = button.palette()
            palette.setColor(QPalette.ColorRole.ButtonText, ink)
            palette.setColor(QPalette.ColorRole.WindowText, ink)
            palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, quiet)
            palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, quiet)
            button.setPalette(palette)

    def _paint_glyphs(self) -> None:
        tokens = self._tokens
        if tokens is None:
            return
        for attr, glyph in _TOOL_GLYPHS:
            button = getattr(self, attr)
            _paint_glyph(button, glyph, tokens, 16)
        for kind in _overlay_registry().kinds():
            button = self.overlay_toggles.get(kind.kind)
            if button is not None and kind.glyph:
                _paint_glyph(button, kind.glyph, tokens, 16)
        ink = tokens.icon_muted or tokens.text_muted or tokens.text_primary
        for button in (self.zoom_label, self.text_size, self.two_widths):
            if isinstance(button, _ChevronTool):
                button.set_chevron_ink(ink)


def _toolbar_divider(parent: QWidget) -> QWidget:
    """A 1 by 16 px rule with 8 px of air on each side."""
    wrap = QWidget(parent)
    layout = QHBoxLayout(wrap)
    layout.setContentsMargins(S2, 0, S2, 0)
    layout.setSpacing(0)
    line = QFrame(wrap)
    line.setObjectName("formBuilder.toolbarDivider")
    line.setFixedWidth(1)
    line.setFixedHeight(DIVIDER)
    layout.addWidget(line)
    return wrap


def _splitter_qss(tokens: ShellThemeTokens) -> str:
    """A 1 px line. The 6 px handle is only the hit area."""
    return (
        "QSplitter#formBuilder\\.splitter::handle, QSplitter#formBuilder\\.leftSplitter::handle {"
        " background: transparent; image: none; }"
        "QSplitter#formBuilder\\.splitter::handle:horizontal {"
        " width: 6px; margin: 0; border: none; border-left: 1px solid %s; }"
        "QSplitter#formBuilder\\.leftSplitter::handle:vertical {"
        " height: 6px; margin: 0; border: none; border-top: 1px solid %s; }"
        % (tokens.border, tokens.border)
    )


def _toolbar_qss(tokens: ShellThemeTokens) -> str:
    names = (
        "tabOrder",
        "buddies",
        "undo",
        "redo",
        "zoomOut",
        "zoomLabel",
        "zoomIn",
        "textSize",
        "twoWidths",
        "preview",
        "runBehavior",
        "overflow",
    )
    selectors = ["QToolButton#formBuilder\\.%s" % name for name in names]
    selectors += ["QToolButton#formBuilder\\.overlay\\.%s" % kind.kind for kind in _overlay_registry().kinds() if kind.toggle]
    faint = tokens.gutter_text or tokens.text_primary
    # Disabled Aa and Widths were gutter ink, which sits on the 4.5:1 floor in dark.
    # text_muted clears that floor, and 7:1 in high contrast.
    quiet = tokens.text_muted or tokens.text_primary
    disabled = ",\n".join("%s:disabled" % selector for selector in selectors)
    return "".join(
        (
            "QWidget#formBuilder\\.toolbar { background: %s; color: %s; border-bottom: 1px solid %s; }"
            % (tokens.panel_bg, tokens.text_primary, tokens.border),
            "QWidget#formBuilder\\.toolbar QToolButton { color: %s; }" % tokens.text_primary,
            mode_group_qss(tokens, "formBuilder\\.modeGroup"),
            "QWidget#formBuilder\\.modeGroup QToolButton#formBuilder\\.viewXml { border-right: none; }",
            "QFrame#formBuilder\\.toolbarDivider { background: %s; border: none; }" % tokens.border,
            flat_tool_button_qss(tokens, selectors),
            ", ".join(selectors) + " { padding: 4px; }\n",
            "%s { border-color: transparent; }\n"
            % ",\n".join("%s:checked" % selector for selector in selectors),
            "%s { color: %s; }\n" % (disabled, quiet),
            "QLabel#formBuilder\\.saveState { color: %s; background: transparent; border: none; }" % faint,
            "QLabel#formBuilder\\.menuCaption { color: %s; background: transparent; border: none; }"
            % tokens.text_primary,
            "QLabel#formBuilder\\.menuHeading { color: %s; background: transparent; border: none;"
            " font-weight: 600; }" % tokens.text_primary,
        )
    )


def _add_menu_words(menu: QMenu, text: str, name: str, *, wrap: bool) -> None:
    """Words in a menu that are never a choice: shown in every style, skipped by the arrow keys.

    ``addSection`` shows its words only in some styles (not in Windows or macOS, nor under
    a style sheet), and these words have to be readable wherever the editor runs.
    """
    label = QLabel(text, menu)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    if wrap:
        label.setFixedWidth(280)
    label.setContentsMargins(12, 6, 12, 2 if not wrap else 6)
    label.setAccessibleName(text)
    action = QWidgetAction(menu)
    action.setObjectName(name + "Action")
    action.setDefaultWidget(label)
    menu.addAction(action)
    action.setEnabled(False)
    label.setEnabled(True)


def _add_caption(menu: QMenu, text: str) -> None:
    """The sentence at the top of the Style and Screen submenus (D21)."""
    _add_menu_words(menu, text, "formBuilder.menuCaption", wrap=True)


def _add_heading(menu: QMenu, text: str) -> None:
    """A group title in the Aa menu ("Text size", "Screen scale", "Preview")."""
    _add_menu_words(menu, text, "formBuilder.menuHeading", wrap=False)


def _fill_style_menu(menu: QMenu, control: Any) -> None:
    """Fusion first (checked by default), then every style the preview runtime reports."""
    from app.features.form_builder.engine.preview_options import CAPTION, style_label

    menu.clear()
    _add_caption(menu, CAPTION)
    group = QActionGroup(menu)
    group.setExclusive(True)
    chosen = control.choices.style.lower()
    for name in control.styles():
        action = menu.addAction(style_label(name))
        action.setCheckable(True)
        action.setChecked(name.lower() == chosen)
        action.setObjectName("formBuilder.previewStyle.%s" % name)
        group.addAction(action)
        action.triggered.connect(lambda _checked=False, value=name: control.set_style(value))


def _fill_screen_menu(menu: QMenu, control: Any) -> None:
    """The built-in and the user's screens, then Add a screen\u2026."""
    from app.features.form_builder.engine.preview_options import ADD_SCREEN, CAPTION

    menu.clear()
    _add_caption(menu, CAPTION)
    group = QActionGroup(menu)
    group.setExclusive(True)
    chosen = control.current_profile().name
    for profile in control.profiles:
        action = menu.addAction(profile.label)
        action.setCheckable(True)
        action.setChecked(profile.name == chosen)
        action.setObjectName("formBuilder.previewScreen.%s" % profile.name)
        group.addAction(action)
        action.triggered.connect(lambda _checked=False, value=profile.name: control.set_screen(value))
    menu.addSeparator()
    add = menu.addAction(ADD_SCREEN)
    add.setObjectName("formBuilder.previewScreenAdd")
    add.triggered.connect(lambda _checked=False: control.add_screen_dialog())



__all__ = ["Choice", "FormToolbar", "NoticeBar", "problems_link_color"]
