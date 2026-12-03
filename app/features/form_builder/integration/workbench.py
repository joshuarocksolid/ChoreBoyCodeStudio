"""Workbench panes and responsive layout orchestration (UX-WB-001..003, UX-RESP).

Widths come from a ``LayoutPlan``. This module does not decide breakpoints.
``FormToolbar`` and ``NoticeBar`` live in ``toolbar.py``; ``OutlinePane`` lives
in ``outline_pane.py``; all are re-exported here for callers.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, cast

from app.qt.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from app.qt.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.features.form_builder.engine.commands.base import CommandRejected
from app.features.form_builder.engine.commands.catalog_ext.drop import InsertFormRow
from app.features.form_builder.engine.commands.drop_plan import auto_commands, auto_target
from app.features.form_builder.engine.ids import NodeId
from app.features.form_builder.engine.query import actions as q_actions
from app.features.form_builder.engine.query.drop_target import (
    CENTRAL_NOTE,
    DropPayload,
    RefusedDrop,
    central_redirect,
)
from app.features.form_builder.engine.query.selection import SelectionSource
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.document import UiDocument
from app.features.form_builder.integration.canvas import FormCanvas
from app.features.form_builder.integration.chrome import chrome_for
from app.features.form_builder.integration.clipboard_actions import publish_xml
from app.features.form_builder.integration.insert_memory import LazyInsertMemory
from app.features.form_builder.integration.layout import (
    INSPECTOR_MAX,
    INSPECTOR_MIN,
    LEFT_MAX,
    LEFT_MIN,
    LayoutPlan,
    RAIL_WIDTH,
    SHORT_MAX,
    fit_beside,
)
from app.features.form_builder.integration.outline_pane import OutlinePane, _row_caption
from app.features.form_builder.integration.overlay_ext import default_registry as overlay_kinds
from app.features.form_builder.integration.pieces import (
    piece_for_ids,
    renamed_pieces,
    without_piece,
)
from app.features.form_builder.integration.toast import CommandToast, ToastNote, undo_matches
from app.features.form_builder.integration.toolbar import (
    Choice,
    FormToolbar,
    NoticeBar,
    _CANVAS_MIN,
    _RAIL_GLYPHS,
    _SHORT_HEIGHT,
    _UNDER_MIN,
    _align,
    _button,
    _button_style,
    _center,
    _dpr,
    _glyph_icon,
    _name_tabs,
    _paint_glyph,
    _policy,
    _splitter_qss,
    _strong,
    _tool,
    _top_left,
    _transparent,
    problems_link_color,
)
from app.features.form_builder.integration.workbench_ext import LeftSection, WorkbenchSlots, default_slots
from app.features.form_builder.qtside.canvas.controller import CanvasHost
from app.features.form_builder.qtside.canvas.core.gesture import EditTextAsked, PlaceDrop
from app.features.form_builder.qtside.canvas.core.palette import fragment_for, tile_for
from app.features.form_builder.qtside.canvas.core.space import CanvasPoint
from app.features.form_builder.qtside.insert.catalog import in_sentence, load_catalog
from app.features.form_builder.qtside.insert.pane import InsertPane
from app.features.form_builder.qtside.inspector import InspectorPane, TabId
from app.features.form_builder.qtside.inspector.api import GroupId
from app.features.form_builder.qtside.realize.api import Realizer
from app.features.form_builder.qtside.theme.chrome import scrollbar_qss
from app.features.form_builder.qtside.theme.metrics import ICON, ICON_BUTTON_HEADER, S1, S2
from app.shell.theme_tokens import ShellThemeTokens
from app.shell.toolbar_style import flat_tool_button_qss

logger = logging.getLogger(__name__)


class _PieceOps:
    """Saved-piece operations for the Insert pane: the settings store and the clipboard stay here."""

    def renamed(self, pieces: Sequence[object], index: int, name: str) -> Tuple[object, ...]:
        return renamed_pieces(pieces, index, name)  # type: ignore[arg-type,return-value]

    def without(self, pieces: Sequence[object], index: int) -> Tuple[object, ...]:
        return without_piece(pieces, index)  # type: ignore[arg-type,return-value]

    def for_ids(self, document: object, ids: Sequence[NodeId], taken: Sequence[str]) -> Optional[object]:
        return piece_for_ids(document, ids, taken)  # type: ignore[arg-type]

    def publish(self, xml: str) -> None:
        publish_xml(xml)


def _state_root_of(widget: QWidget) -> Optional[str]:
    root = getattr(widget.window(), "_state_root", None)
    return str(root) if root else None


class _RailButton(QToolButton):
    """Keeps a 36 px rail from growing to the width of the button's words."""

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(32, 40)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(24, 32)


class _Rail(QWidget):
    def __init__(self, name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(2, 4, 2, 4)
        self._layout.setSpacing(2)
        self._layout.addStretch(1)

    def add_button(self, name: str, label: str, on_click: Callable[[], None]) -> QToolButton:
        button = _RailButton(self)
        button.setObjectName(name)
        button.setText("")
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setFocusPolicy(_strong())
        button.setAutoRaise(True)
        button.setToolButtonStyle(_button_style("ToolButtonIconOnly"))
        button.setIconSize(QSize(20, 20))
        button.setSizePolicy(_policy("Ignored"), _policy("Fixed"))
        button.setFixedSize(32, 40)
        caption = QLabel(label, button)
        caption.setObjectName("formBuilder.railLabel")
        caption.hide()
        caption.setWordWrap(True)
        caption.setAlignment(_center())
        caption.setAttribute(_transparent(), True)
        caption.setGeometry(0, 2, 32, 36)
        button.clicked.connect(lambda _checked=False, call=on_click: call())
        self._layout.insertWidget(self._layout.count() - 1, button)
        return button


class _LeftColumnScroll(QScrollArea):
    """Scroll the left sections instead of crushing them."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWidgetResizable(False)

    def sizeHint(self) -> QSize:  # noqa: N802
        widget = self.widget()
        if widget is None:
            return QSize(220, SHORT_MAX)
        hint = widget.sizeHint()
        return QSize(max(220, hint.width()), min(SHORT_MAX, max(240, hint.height())))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, 120)

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)  # type: ignore[arg-type]
        widget = self.widget()
        if widget is not None:
            self.fit(widget.minimumHeight())

    def fit(self, needed: int) -> None:
        """Keep the column at least ``needed`` tall and as wide as the viewport."""
        widget = self.widget()
        if widget is None:
            return
        width = self.viewport().width()
        if width < 40:
            width = max(widget.width(), 200)
        tall = max(needed, self.viewport().height())
        widget.setMinimumHeight(needed)
        if widget.width() != width or widget.height() != tall:
            widget.resize(width, tall)


class FormWorkbench(QWidget):
    """Outline, insert, canvas, and inspector. Drawers reparent the same panes."""

    def __init__(
        self,
        session: FormSession,
        realizer: Realizer,
        on_pick: Callable[[NodeId], None],
        on_pin_left: Callable[[], None],
        on_pin_inspector: Callable[[], None],
        on_widths: Callable[[int, int], None],
        on_collapsed: Callable[[str, bool], None],
        host: CanvasHost,
        parent: QWidget,
        slots: Optional[WorkbenchSlots] = None,
    ) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setObjectName("formBuilder.workbench")
        self.session = session
        self._session = session
        self._on_pin_left = on_pin_left
        self._on_pin_inspector = on_pin_inspector
        self._on_widths = on_widths
        self._on_collapsed = on_collapsed
        self._plan: Optional[LayoutPlan] = None
        self._applying = False
        self._left_open = False
        self._right_open = False
        self._drawer_listener: Optional[Callable[[], None]] = None
        self._slots = slots if slots is not None else default_slots()
        self._stacked = False
        self._sections: List[Tuple[LeftSection, QWidget]] = []
        self._section_shown: Tuple[str, ...] = ()
        self._connect_button: Optional[QPushButton] = None
        self._under_key = ""
        self._under_widget: Optional[QWidget] = None
        self._under_height = 0
        self._under_listener: Optional[Callable[[int], None]] = None
        self._beside_key = ""
        self._beside_widget: Optional[QWidget] = None
        self._beside_rails: Tuple[bool, bool] = (False, False)
        self._given_plan: Optional[LayoutPlan] = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._splitter = QSplitter(self)
        self._splitter.setObjectName("formBuilder.splitter")
        self._splitter.setHandleWidth(6)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.splitterMoved.connect(self._remember_widths)
        orient = getattr(Qt, "Orientation", Qt)
        self._splitter.setOrientation(getattr(orient, "Horizontal"))
        outer.addWidget(self._splitter, 1)

        self._left_stack = QStackedWidget(self._splitter)
        self.outline = OutlinePane(on_pick, lambda collapsed: on_collapsed("outline", collapsed), self._left_stack)
        self._insert_memory = LazyInsertMemory(lambda: _state_root_of(self))
        self._return_to_insert = False
        self._field_after_label: Optional[NodeId] = None
        self.insert = InsertPane(
            lambda collapsed: on_collapsed("insert", collapsed),
            self._left_stack,
            memory=self._insert_memory,
            pieces=_PieceOps(),
        )
        self.insert.bind_session(session)
        self._left_body = QWidget(self._left_stack)
        self._left_split = QSplitter(self._left_body)
        self._left_split.setObjectName("formBuilder.leftSplitter")
        self._left_split.setHandleWidth(6)
        self._left_split.setChildrenCollapsible(False)
        self._left_split.setOrientation(getattr(orient, "Vertical"))
        self._left_body.setObjectName("formBuilder.leftBody")
        left_layout = QVBoxLayout(self._left_body)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self._left_scroll = _LeftColumnScroll(self._left_body)
        self._left_scroll.setObjectName("formBuilder.leftScroll")
        self._left_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._left_scroll.setAccessibleName("Form sections")
        self._left_scroll.setFrameShape(getattr(getattr(QFrame, "Shape", QFrame), "NoFrame"))
        self._left_scroll.setMinimumHeight(0)
        self._left_scroll.setWidget(self._left_split)
        left_layout.addWidget(self._left_scroll)
        self._left_tabs = QTabWidget(self._left_body)
        self._left_tabs.setObjectName("formBuilder.leftTabs")
        # The shell splitter only honors a minimum on a visible widget. The
        # tabs are the left pane at every height, so they hold the floor that
        # keeps a 900px editor out of the short header.
        self._left_tabs.setMinimumHeight(SHORT_MAX)
        _name_tabs(self._left_tabs, "Outline, Insert, and Logic")
        self._left_tabs.currentChanged.connect(lambda _index: self._sync_left_headers())
        self._left_tabs.hide()
        left_layout.addWidget(self._left_tabs)
        self._left_split.addWidget(self.outline)
        self._left_split.addWidget(self.insert)
        self._left_rail = _Rail("formBuilder.leftRail", self._left_stack)
        self._left_rail.add_button("formBuilder.leftRail.outline", "Outline", self.focus_outline)
        self._left_rail.add_button("formBuilder.leftRail.insert", "Insert", self.focus_insert)
        self._left_stack.addWidget(self._left_body)
        self._left_stack.addWidget(self._left_rail)

        # The canvas column: the canvas with an optional split beside it (a
        # horizontal row), and an optional drawer under both.
        self._canvas_col = QSplitter(self._splitter)
        self._canvas_col.setObjectName("formBuilder.canvasColumn")
        self._canvas_col.setOrientation(getattr(orient, "Vertical"))
        self._canvas_col.setHandleWidth(6)
        self._canvas_col.setChildrenCollapsible(False)
        self._canvas_col.splitterMoved.connect(self._under_moved)
        self._canvas_row = QSplitter(self._canvas_col)
        self._canvas_row.setObjectName("formBuilder.canvasRow")
        self._canvas_row.setOrientation(getattr(orient, "Horizontal"))
        self._canvas_row.setHandleWidth(6)
        self._canvas_row.setChildrenCollapsible(False)
        self._canvas_col.addWidget(self._canvas_row)
        self.canvas = FormCanvas(session, realizer, host, self._canvas_row)
        self._canvas_row.addWidget(self.canvas)
        self._under = QFrame(self._canvas_col)
        self._under.setObjectName("formBuilder.underCanvas")
        under_layout = QVBoxLayout(self._under)
        under_layout.setContentsMargins(0, 0, 0, 0)
        self._under_layout = under_layout
        self._under.hide()
        self.outline.set_hover_target(self.canvas.send)
        self.outline.set_drop_bridge(self.canvas.send, self.canvas.place_payload)
        self.insert.set_place(self._place_tile)
        self.insert.set_preview(self._preview_insert)
        self.insert.set_drag_finished(self._cancel_place)
        self.insert.set_leave(self.canvas.setFocus)
        application = QApplication.instance()
        self._focus_hooked = False
        if application is not None:
            application.focusChanged.connect(self._on_focus_changed)
            self._focus_hooked = True
            self.destroyed.connect(self.dispose)
        self.insert.set_report(self.outline.report)
        self.insert.set_open_window(self._open_window_kind)
        self.outline.set_quick_recent(self._insert_memory.recent)
        self.outline.attach(session, self._place_from_outline, self._preview_insert)

        self._right_stack = QStackedWidget(self._splitter)
        self.inspector = InspectorPane(
            session,
            realizer,
            data_tab=True,
            on_leave=self.canvas.setFocus,
            parent=self._right_stack,
        )
        self._right_rail = _Rail("formBuilder.rightRail", self._right_stack)
        self._right_rail.add_button(
            "formBuilder.rightRail.properties",
            "Properties",
            lambda: self._focus_inspector_tab(TabId.PROPERTIES),
        )
        self._right_rail.add_button(
            "formBuilder.rightRail.behavior",
            "Behavior",
            lambda: self._focus_inspector_tab(TabId.BEHAVIOR),
        )
        self._right_stack.addWidget(self.inspector)
        self._right_stack.addWidget(self._right_rail)
        self._splitter.addWidget(self._left_stack)
        self._splitter.addWidget(self._canvas_col)
        self._splitter.addWidget(self._right_stack)

        self._drawer = QFrame(self)
        self._drawer.setObjectName("formBuilder.drawer")
        drawer_layout = QVBoxLayout(self._drawer)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        pin_row = QHBoxLayout()
        drawer_layout.addLayout(pin_row)
        self._pin = _tool("", "formBuilder.pin", "Keep this pane open", self._drawer)
        self._pin.setToolButtonStyle(_button_style("ToolButtonIconOnly"))
        self._pin.clicked.connect(self._pin_clicked)
        pin_row.addStretch(1)
        pin_row.addWidget(self._pin)
        self._drawer_host = QWidget(self._drawer)
        self._drawer_host_layout = QVBoxLayout(self._drawer_host)
        self._drawer_host_layout.setContentsMargins(0, 0, 0, 0)
        drawer_layout.addWidget(self._drawer_host, 1)
        self._drawer.hide()
        self._drawer_side = ""
        self._build_sections()
        self._slots.attach(self)

    def canvas_view(self) -> FormCanvas:
        return self.canvas

    def refresh(
        self,
        selected: Optional[NodeId],
        outline: str = "rebuild",
        touched: Sequence[NodeId] = (),
        change: object = None,
    ) -> None:
        document = self._session.document
        if change is not None:
            self.outline.apply_change(document, selected, change)
        elif outline == "patch":
            self.outline.patch_rows(document, selected, touched)
        elif outline == "keep":
            self.outline.show_current(selected)
        else:
            self.outline.rebuild(document, selected)
        self.canvas.refresh_chip()
        self.insert.refresh_custom()
        self._sync_sections()
        self._sync_connect_button()

    def set_drawer_listener(self, callback: Callable[[], None]) -> None:
        self._drawer_listener = callback

    def apply_plan(self, plan: LayoutPlan) -> None:
        self._given_plan = plan
        rail_left, rail_right = self._beside_rails
        if rail_left and plan.left_docked:
            plan = dataclasses.replace(plan, left_docked=False, left_width=RAIL_WIDTH)
        if rail_right and plan.inspector_docked:
            plan = dataclasses.replace(plan, inspector_docked=False, inspector_width=RAIL_WIDTH)
        self._plan = plan
        self.inspector.set_short(plan.short)
        self.inspector.set_compact(plan.density == "compact")
        self._apply_padding(plan.padding)
        self._apply_short(plan.stack_left)
        if plan.left_docked:
            self._dock("left")
        else:
            self._show_rail("left")
        if plan.inspector_docked:
            self._dock("right")
        else:
            self._show_rail("right")
        self._size_panes(plan)
        self._place_drawer()
        self._place_under()

    def apply_theme(self, tokens: ShellThemeTokens) -> None:
        from app.features.form_builder.integration.chrome import shell_dialog_parts

        self.dialog_chrome = shell_dialog_parts()
        window = self.window()
        if window is not None:
            setattr(window, "dialog_chrome", self.dialog_chrome)
        code_view = getattr(self, "code_view", None)
        if code_view is not None:
            code_view.apply_theme(tokens)
        for _spec, widget in self._sections:
            paint = getattr(widget, "apply_theme", None)
            if callable(paint):
                paint(tokens)
        self.outline.set_hover_fill(tokens.tree_hover_bg)
        self.outline.set_drop_color(tokens.accent)
        self.outline.apply_colors(tokens)
        for name, glyph in _RAIL_GLYPHS.items():
            button = self.findChild(QToolButton, name)
            if isinstance(button, QToolButton):
                _paint_glyph(button, glyph, tokens, 16 if name == "formBuilder.pin" else 20)
        for spec, _widget in self._sections:
            button = self.findChild(QToolButton, "formBuilder.leftRail.%s" % spec.key)
            if isinstance(button, QToolButton) and spec.glyph:
                _paint_glyph(button, spec.glyph, tokens, 20)
        width = tokens.focus_border_width
        sheet = (
            "QWidget#formBuilder\\.workbench, QWidget#formBuilder\\.outline,"
            " QWidget#formBuilder\\.insert, QWidget#formBuilder\\.inspector,"
            " QWidget#formBuilder\\.leftBody, QWidget#formBuilder\\.leftRail,"
            " QWidget#formBuilder\\.rightRail { background: %s; color: %s; }"
            "QTreeWidget#formBuilder\\.structure { background: %s; color: %s; border: 1px solid %s; }"
            "QTreeWidget#formBuilder\\.structure::item:selected { background: %s; color: %s; }"
            "QTreeWidget#formBuilder\\.structure:focus { border: %dpx solid %s; }"
            "QLabel#formBuilder\\.noticeText { color: %s; background: transparent; }"
            "QLabel#formBuilder\\.insertBody { color: %s; background: transparent; border: none; }"
            "QListWidget#formBuilder\\.insertBody { background: %s; color: %s; border: 1px solid %s; }"
            "QListWidget#formBuilder\\.insertBody::item:selected { background: %s; color: %s; }"
            "QListWidget#formBuilder\\.insertBody:focus { border: %dpx solid %s; }"
            "QLineEdit#formBuilder\\.insertFilter { background: %s; color: %s; border: 1px solid %s; }"
            "QLineEdit#formBuilder\\.insertFilter:focus { border: %dpx solid %s; }"
            "QWidget#formBuilder\\.sectionHeader { background: transparent; color: %s; border: none; }"
            "QWidget#formBuilder\\.sectionHeader:focus { border: %dpx solid %s; }"
            "QLabel#formBuilder\\.sectionTitle {"
            " color: %s; background: transparent; border: none;"
            " font-size: 10px; font-weight: 600; letter-spacing: 0.5px; }"
            "QToolButton#formBuilder\\.sectionExtra { font-size: 14px; min-width: 24px; min-height: 24px;"
            " border: none; background: transparent; padding: 0; }"
            "QToolButton#formBuilder\\.pin { border: none; background: transparent; padding: 2px 8px; }"
            "QLabel#formBuilder\\.railLabel {"
            " color: %s; background: transparent; border: none; font-size: 8px; }"
            "QFrame#formBuilder\\.notice, QFrame#formBuilder\\.drawer {"
            " background: %s; color: %s; border: 1px solid %s; }"
            "QTabWidget#formBuilder\\.inspectorTabs::pane, QTabWidget#formBuilder\\.leftTabs::pane {"
            " background: %s; color: %s; border: 1px solid %s; }"
            "QTabWidget#formBuilder\\.inspectorTabs QTabBar::tab,"
            " QTabWidget#formBuilder\\.leftTabs QTabBar::tab {"
            " background: %s; color: %s; border: 1px solid %s; padding: 4px 8px; }"
            "QTabWidget#formBuilder\\.inspectorTabs QTabBar::tab:selected,"
            " QTabWidget#formBuilder\\.leftTabs QTabBar::tab:selected {"
            " background: %s; color: %s; }"
            "%s"
            "%s"
            % (
                tokens.panel_bg,
                tokens.text_primary,
                tokens.editor_bg,
                tokens.text_primary,
                tokens.border,
                tokens.tree_selected_bg,
                tokens.text_primary,
                width,
                tokens.accent,
                tokens.text_primary,
                tokens.text_muted,
                tokens.editor_bg,
                tokens.text_primary,
                tokens.border,
                tokens.tree_selected_bg,
                tokens.text_primary,
                width,
                tokens.accent,
                tokens.editor_bg,
                tokens.text_primary,
                tokens.border,
                width,
                tokens.accent,
                tokens.text_primary,
                width,
                tokens.accent,
                tokens.text_muted,
                tokens.text_primary,
                tokens.panel_bg,
                tokens.text_primary,
                tokens.border,
                tokens.panel_bg,
                tokens.text_primary,
                tokens.border,
                tokens.panel_bg,
                tokens.text_primary,
                tokens.border,
                tokens.tree_selected_bg,
                tokens.text_primary,
                _splitter_qss(tokens),
                flat_tool_button_qss(
                    tokens,
                    (
                        "QToolButton#formBuilder\\.leftRail\\.outline",
                        "QToolButton#formBuilder\\.leftRail\\.insert",
                        "QToolButton#formBuilder\\.rightRail\\.properties",
                        "QToolButton#formBuilder\\.rightRail\\.behavior",
                        "QToolButton#formBuilder\\.sectionExtra",
                    ),
                ),
            )
        )
        from app.features.form_builder.qtside.theme.items import item_view_qss
        from app.features.form_builder.qtside.theme.tabs import tab_bar_qss

        chrome = chrome_for(tokens)
        self.setStyleSheet(
            sheet
            + tab_bar_qss(chrome)
            + item_view_qss("QTreeWidget#formBuilder\\.structure", chrome)
            + item_view_qss("QListWidget#formBuilder\\.insertBody", chrome)
        )
        shapes = getattr(QFrame, "Shape", QFrame)
        self.outline.tree.setFrameShape(getattr(shapes, "NoFrame"))
        self.insert.apply_chrome(chrome)
        self.canvas.apply_theme(tokens)
        self.inspector.apply_chrome(chrome)
        self.inspector.set_link_color(problems_link_color(tokens))
        self._theme_tokens = tokens
        self._paint_connect(tokens)

    def dispose(self, *_args: object) -> None:
        """Drop the focus watch. A closed form must not keep the application signal."""
        if not self._focus_hooked:
            return
        self._focus_hooked = False
        application = QApplication.instance()
        if application is None:
            return
        try:
            application.focusChanged.disconnect(self._on_focus_changed)
        except (RuntimeError, TypeError):
            return

    def open_left(self) -> None:
        self._open_drawer("left")

    def open_right(self) -> None:
        self._open_drawer("right")

    def close_drawers(self) -> None:
        if not self._left_open and not self._right_open:
            return
        self._park_drawer_child()
        self._left_open = False
        self._right_open = False
        self._drawer.hide()
        plan = self._plan
        if plan is not None:
            self.apply_plan(plan)
        self._notify_drawer()

    def drawer_open(self) -> bool:
        return self._left_open or self._right_open

    def focus_outline(self) -> None:
        if self._plan is not None and not self._plan.left_docked:
            self.open_left()
        self._left_tabs.setCurrentWidget(self.outline)
        self.outline.tree.setFocus()

    def focus_insert(self) -> None:
        if self._plan is not None and not self._plan.left_docked:
            self.open_left()
        self._left_tabs.setCurrentWidget(self.insert)
        self.insert.body.setFocus()

    def _place_tile(self, key: str) -> None:
        tile = tile_for(key)
        fragment = fragment_for(key)
        if tile is None or fragment is None:
            return
        entry = load_catalog().get(key)
        name = in_sentence(entry.friendly if entry is not None else tile[2])
        payload = DropPayload(tile[1], dock=key == "QDockWidget", wizard_page=key == "QWizardPage")
        current = self._session.selection.state.current
        redirected = central_redirect(self._session.document, current) is not None
        commands = auto_commands(self._session.document, current, payload, fragment)
        if not commands:
            self._report_refusal(payload, current)
            return
        try:
            with self._session.log.transaction("Insert %s" % name) as txn:
                for command in commands:
                    txn.execute(command)
        except CommandRejected:
            self._report_refusal(payload, current)
            return
        self._insert_memory.note_used(key)
        self.insert.refresh_recent()
        if redirected:
            self.outline.report(CENTRAL_NOTE)
        if any(isinstance(command, InsertFormRow) for command in commands):
            # UX-CAT-011: a keyboard insert's label editor hands focus back to the Insert tile when it closes.
            self._return_to_insert = self._insert_has_focus()
            state = self._session.selection.state
            others = [node for node in state.ids if node != state.current]
            self._field_after_label = others[0] if len(others) == 1 and state.current is not None else None
            self.canvas.setFocus()
            self.canvas.send(EditTextAsked())
            return
        if not self._insert_has_focus():
            self.canvas.setFocus()

    def _on_focus_changed(self, old: object, now: object) -> None:
        """The label editor (a line or text box on the canvas) closed: return to the Insert tile once."""
        if not self._return_to_insert and self._field_after_label is None:
            return
        if not isinstance(old, (QLineEdit, QPlainTextEdit)) or not self.canvas.isAncestorOf(old):
            return
        if now is not None and now is not self.canvas and not self.canvas.isAncestorOf(now):
            return
        field = self._field_after_label
        self._field_after_label = None
        if field is not None and self._session.document.contains(field):
            # The new row's label editor closed: the field is the selection, not the label and field pair,
            # so the inspector shows the field's own rows.
            self._session.selection.set((field,), current=field, source=SelectionSource.CANVAS)
        if not self._return_to_insert:
            return
        self._return_to_insert = False
        self.insert.focus_list()

    def _insert_has_focus(self) -> bool:
        focus = QApplication.focusWidget()
        if focus is None:
            return False
        return focus is self.insert.body or focus is self.insert.filter or self.insert.isAncestorOf(focus)

    def _report_refusal(self, payload: DropPayload, anchor: Optional[NodeId]) -> None:
        """UX-CAT-011 and UX-CAT-014: a keyboard insert that cannot go here says why, and inserts nothing."""
        target = auto_target(self._session.document, anchor, payload)
        if isinstance(target, RefusedDrop):
            self.outline.report(target.sentence)
            return
        if payload.kind == "spacer":
            self.outline.report("A spacer can't go in a form row. Use a gap instead.")
            return
        self.outline.report("Nothing to insert here. Select a place first.")

    def _open_window_kind(self, key: str) -> None:
        if key.startswith("part:"):
            self._add_main_window_part(key[len("part:"):])
            return
        opener = getattr(self.window(), "_open_new_form_card", None)
        if callable(opener):
            opener(key)

    def _add_main_window_part(self, part: str) -> None:
        """Insert search rows "Menu bar · add to this window" ... (UX-MAIN-002): this form, not New form."""
        from app.features.form_builder.engine.commands.base import CommandRejected
        from app.features.form_builder.engine.commands.catalog_ext.main_window import AddMainWindowPart

        try:
            self._session.log.execute(AddMainWindowPart(part))
        except CommandRejected as refusal:
            sentence = str(refusal)
            doc = self._session.document
            if not q_actions.is_main_window(doc):
                friendly = load_catalog().friendly_for_class(q_actions.root_class(doc)) or "widget"
                sentence = "%s This form is a %s." % (sentence, friendly.lower())
            self.outline.report(sentence)

    def _place_from_outline(self, key: str) -> None:
        self._place_tile(key)
        if self.outline._insert_return is not None:
            return
        focus = QApplication.focusWidget()
        if focus is not None and focus is not self.canvas and self.canvas.isAncestorOf(focus):
            return
        self.outline.focus_tree()

    def _preview_insert(self, key: Optional[str]) -> None:
        self.canvas.set_insert_preview(key)
        self.insert.set_caption("" if key is None else self.canvas.preview_sentence())

    def _cancel_place(self) -> None:
        self.canvas.send(PlaceDrop(CanvasPoint(0, 0), True, None, True))

    def _focus_inspector_tab(self, tab: TabId) -> None:
        if self._plan is not None and not self._plan.inspector_docked:
            self.open_right()
        self.inspector.focus_tab(tab)

    def focus_inspector_tab(self, tab: TabId) -> None:
        """Open the inspector (a closed side panel opens) on ``tab``, as Alt+4 and Alt+5 do."""
        self._focus_inspector_tab(tab)

    def focus_share(self, axis: str) -> None:
        """Open the Size group on the current selection and focus its share spin for ``axis``."""
        self._focus_inspector_tab(TabId.PROPERTIES)
        self.inspector.set_group_expanded(GroupId.SIZE, True)
        self.inspector.flush()
        spin = self.inspector.findChild(QSpinBox, "formBuilder.size.share.%s.value" % axis)
        if spin is not None and spin.isVisibleTo(self.inspector):
            spin.setFocus()
            spin.selectAll()

    def resizeEvent(self, event: object) -> None:  # noqa: N802
        super().resizeEvent(event)  # type: ignore[arg-type]
        if self._plan is not None:
            self._size_panes(self._plan)
        self._place_drawer()
        self._place_under()

    def _apply_short(self, stacked: bool) -> None:
        del stacked
        self._stacked = True
        self._arrange_left()

    def _arrange_left(self) -> None:
        """Outline, Insert and Logic fill the left pane. Data is a button on Logic."""
        if getattr(self, "_arranging_left", False):
            return
        self._arranging_left = True
        try:
            self._arrange_left_now()
        finally:
            self._arranging_left = False

    def _arrange_left_now(self) -> None:
        shown = [
            (spec, widget)
            for spec, widget in self._sections
            if spec.key in self._section_shown and spec.key != "data"
        ]
        logic_present = self.section_widget("logic") is not None
        for spec, widget in self._sections:
            on_rail = spec.key in self._section_shown and spec.key != "data"
            if spec.key == "data":
                if not logic_present:
                    self._park_section(widget)
            elif spec.key not in self._section_shown:
                self._park_section(widget)
            self._rail_button(spec.key).setVisible(on_rail)
        self._fill_left_tabs(shown)
        self._mount_connect()
        self._left_scroll.hide()
        self._left_split.hide()
        self._left_split.setMinimumHeight(0)
        self._left_tabs.show()
        self._sync_left_headers()

    def _fill_left_tabs(self, shown: List[Tuple[Any, QWidget]]) -> None:
        current = self._left_tabs.currentWidget()
        wanted = [self.outline, self.insert] + [widget for _spec, widget in shown]
        titles = ["Outline", "Insert"] + [spec.title for spec, _widget in shown]
        index = 0
        while index < self._left_tabs.count():
            widget = self._left_tabs.widget(index)
            if widget not in wanted:
                self._left_tabs.removeTab(index)
                continue
            index += 1
        for position, widget in enumerate(wanted):
            found = self._left_tabs.indexOf(widget)
            if found < 0:
                self._left_tabs.insertTab(position, widget, titles[position])
            elif found != position:
                text = self._left_tabs.tabText(found)
                self._left_tabs.removeTab(found)
                self._left_tabs.insertTab(position, widget, text)
            self._left_tabs.setTabText(position, titles[position])
        if current is not None and self._left_tabs.indexOf(current) >= 0:
            self._left_tabs.setCurrentWidget(current)

    def _sync_left_headers(self) -> None:
        """The tab is the header. Outline keeps + and filter. Logic keeps Read as text."""
        outline_header = getattr(self.outline, "header", None)
        insert_header = getattr(self.insert, "header", None)
        if outline_header is None or insert_header is None:
            return
        outline_header.hide()
        insert_header.hide()
        self._release_left_corner()
        current = self._left_tabs.currentWidget()
        buttons: List[QToolButton] = []
        if current is self.outline:
            buttons = list(outline_header.detach_actions())
        elif current is self.insert:
            for button in insert_header.detach_actions():
                if button is self.insert.more_button:
                    buttons.append(button)
                else:
                    button.hide()
        elif current is self.section_widget("logic"):
            read = current.findChild(QToolButton, "formBuilder.logic.readAsText")
            if isinstance(read, QToolButton):
                buttons = [read]
        if not buttons:
            return
        corner = QWidget(self._left_tabs)
        corner.setObjectName("formBuilder.leftTabCorner")
        row = QHBoxLayout(corner)
        row.setContentsMargins(0, 0, S1, 0)
        row.setSpacing(0)
        for button in buttons:
            button.setFixedSize(ICON_BUTTON_HEADER, ICON_BUTTON_HEADER)
            button.show()
            row.addWidget(button)
        corner_enum = getattr(getattr(Qt, "Corner", Qt), "TopRightCorner")
        self._left_tabs.setCornerWidget(corner, corner_enum)

    def _release_left_corner(self) -> None:
        self._park_read_button()
        for pane in (self.outline, self.insert):
            header = getattr(pane, "header", None)
            reclaim = getattr(header, "reclaim_actions", None)
            if callable(reclaim):
                reclaim()
        corner = self._left_tabs.cornerWidget()
        if corner is None:
            return
        self._left_tabs.setCornerWidget(None)
        corner.deleteLater()

    def _park_read_button(self) -> None:
        logic = self.section_widget("logic")
        if logic is None:
            return
        button = self.findChild(QToolButton, "formBuilder.logic.readAsText")
        if not isinstance(button, QToolButton) or button.parent() is logic:
            return
        button.setParent(logic)
        layout = logic.layout()
        if layout is None:
            return
        link = layout.itemAt(0)
        row = link.layout() if link is not None else None
        if row is not None and row.indexOf(button) < 0:
            row.addWidget(button)
        elif layout.indexOf(button) < 0:
            layout.insertWidget(0, button)

    def _mount_connect(self) -> None:
        logic = self.section_widget("logic")
        data = self.section_widget("data")
        if logic is None:
            return
        button = logic.findChild(QPushButton, "formBuilder.data.connect")
        if button is None and data is not None:
            found = data.findChild(QPushButton, "formBuilder.data.connect")
            button = found if isinstance(found, QPushButton) else None
        if button is None:
            button = QPushButton("Connect to a table\u2026", logic)
            button.setObjectName("formBuilder.data.connect")
            button.setAccessibleName("Connect to a table")
            button.clicked.connect(lambda: self._open_table_connect())
        layout = logic.layout()
        if layout is not None and layout.indexOf(button) < 0:
            button.setParent(logic)
            layout.addWidget(button)
        self._connect_button = button
        self._quiet_data_copy()
        self._sync_connect_button()
        tokens = getattr(self, "_theme_tokens", None)
        if tokens is not None:
            self._paint_connect(tokens)

    def _quiet_data_copy(self) -> None:
        data = self.section_widget("data")
        if data is None:
            return
        for name in ("formBuilder.data.sentence", "formBuilder.data.addConnection"):
            widget = data.findChild(QWidget, name)
            if widget is not None:
                widget.hide()

    def _sync_connect_button(self) -> None:
        button = self._connect_button
        if button is None:
            return
        from app.features.form_builder.engine.codegen.eject import ejected_method
        from app.features.form_builder.engine.data.source import has_data_source

        document = self._session.document
        button.setVisible(not has_data_source(document) and ejected_method(document) is None)
        self._place_data_body()

    def _open_table_connect(self) -> None:
        data = self.section_widget("data")
        if data is None:
            return
        from app.features.form_builder.qtside.data_panel.sheets import open_connect_sheet

        open_connect_sheet(data)

    def _paint_connect(self, tokens: ShellThemeTokens) -> None:
        chrome = chrome_for(tokens)
        scroll = getattr(self, "_data_body_scroll", None)
        if scroll is not None:
            scroll.setStyleSheet(
                "QScrollArea#formBuilder\\.dataPanel\\.scroll,"
                " QScrollArea#formBuilder\\.dataPanel\\.scroll > QWidget {"
                " background: %s; border: none; }" % chrome.panel
            )
        button = self._connect_button
        if button is None:
            return
        from app.features.form_builder.qtside.theme.info_bar import secondary_button_qss

        button.setStyleSheet(secondary_button_qss(chrome, "QPushButton#formBuilder\\.data\\.connect"))

    def _place_data_body(self) -> None:
        """A connected form keeps its column list on Logic inside a vertical scroll area."""
        logic = self.section_widget("logic")
        data = self.section_widget("data")
        if logic is None or data is None:
            return
        from app.features.form_builder.engine.codegen.eject import ejected_method
        from app.features.form_builder.engine.data.source import has_data_source

        document = self._session.document
        layout = logic.layout()
        connected = has_data_source(document) and ejected_method(document) is None
        scroll = getattr(self, "_data_body_scroll", None)
        if not connected or layout is None:
            self._park_section(data)
            return
        if scroll is None:
            scroll = QScrollArea(logic)
            scroll.setObjectName("formBuilder.dataPanel.scroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(getattr(getattr(QFrame, "Shape", QFrame), "NoFrame"))
            scroll.setHorizontalScrollBarPolicy(
                getattr(getattr(Qt, "ScrollBarPolicy", Qt), "ScrollBarAlwaysOff")
            )
            scroll.setFocusPolicy(getattr(getattr(Qt, "FocusPolicy", Qt), "NoFocus"))
            scroll.setMinimumHeight(180)
            viewport = scroll.viewport()
            if viewport is not None:
                viewport.setFocusPolicy(getattr(getattr(Qt, "FocusPolicy", Qt), "NoFocus"))
            self._data_body_scroll = scroll
        viewport = scroll.viewport()
        if scroll.widget() is not data or (viewport is not None and data.parent() is not viewport):
            if scroll.widget() is data:
                scroll.takeWidget()
            scroll.setWidget(data)
        if layout.indexOf(scroll) < 0:
            if isinstance(layout, QVBoxLayout):
                layout.addWidget(scroll, 2)
            else:
                layout.addWidget(scroll)
        tokens = getattr(self, "_theme_tokens", None)
        if tokens is not None:
            self._paint_connect(tokens)
        scroll.show()
        data.show()

    def _focus_connect(self) -> bool:
        if "data" not in self._section_shown:
            return False
        logic = self.section_widget("logic")
        if logic is None:
            return False
        if self._plan is not None and not self._plan.left_docked:
            self.open_left()
        self._left_tabs.setCurrentWidget(logic)
        button = self._connect_button
        if button is not None and button.isVisible():
            button.setFocus()
            return True
        data = self.section_widget("data")
        if data is not None and data.isVisible():
            spec_focus = None
            for spec, widget in self._sections:
                if widget is data:
                    spec_focus = spec.focus
                    break
            if spec_focus is not None:
                spec_focus(data)
            else:
                data.setFocus()
            return True
        field = logic.findChild(QWidget, "formBuilder.logic.filter")
        if field is not None:
            field.setFocus()
            return True
        logic.setFocus()
        return True

    def _park_section(self, widget: QWidget) -> None:
        scroll = getattr(self, "_data_body_scroll", None)
        if scroll is not None and scroll.widget() is widget:
            scroll.takeWidget()
            scroll.hide()
        index = self._left_tabs.indexOf(widget)
        if index >= 0:
            self._left_tabs.removeTab(index)
        if widget.parent() is not self._left_body:
            widget.setParent(self._left_body)
        widget.hide()

    def _build_sections(self) -> None:
        for spec in self._slots.sections():
            try:
                widget = spec.build(self)
            except Exception:
                logger.exception("left section %s could not be built", spec.key)
                continue
            widget.setParent(self._left_body)
            widget.hide()
            self._sections.append((spec, widget))
            button = self._left_rail.add_button(
                "formBuilder.leftRail.%s" % spec.key,
                spec.title,
                lambda key=spec.key: self.focus_section(key),
            )
            if not spec.glyph:
                button.setToolButtonStyle(_button_style("ToolButtonTextOnly"))
                button.setText(spec.title[:1])
            button.hide()
            # ``spec.keys`` becomes a keys_ext row; the form tab binds it, so
            # Settings can rebind it and the collision test sees it.
        self._sync_sections()

    def _rail_button(self, key: str) -> QToolButton:
        button = self._left_rail.findChild(QToolButton, "formBuilder.leftRail.%s" % key)
        assert isinstance(button, QToolButton)
        return button

    def _sync_sections(self) -> None:
        """Ask each section if it shows for this form. Rearranges only when the answer changed."""
        if not self._sections:
            return
        shown = []
        for spec, _widget in self._sections:
            try:
                if spec.shown(self._session):
                    shown.append(spec.key)
            except Exception:
                logger.exception("left section %s could not say if it shows", spec.key)
        wanted = tuple(shown)
        if wanted == self._section_shown:
            return
        self._section_shown = wanted
        self._arrange_left()

    def section_widget(self, key: str) -> Optional[QWidget]:
        """The widget of a registered left section, shown or not."""
        for spec, widget in self._sections:
            if spec.key == key:
                return widget
        return None

    def focus_section(self, key: str) -> bool:
        """Alt+N for a lane section. False when the section is absent for this form."""
        if key == "data":
            return self._focus_connect()
        if key not in self._section_shown:
            return False
        found = [(spec, widget) for spec, widget in self._sections if spec.key == key]
        spec, widget = found[0]
        if self._plan is not None and not self._plan.left_docked:
            self.open_left()
        self._left_tabs.setCurrentWidget(widget)
        if spec.focus is not None:
            spec.focus(widget)
        else:
            widget.setFocus()
        return True

    def open_under_canvas(self, key: str, widget: QWidget, *, height: int = 240) -> bool:
        """The drawer under the canvas (UX-STYLE-002). One at a time; ``key`` names its owner.

        The height is clamped to 160 px through 60% of the workbench. The
        canvas keeps 200 px: when it could not, or at heights under 560 (the
        short layout), the drawer covers the canvas instead of pushing it.
        Returns False when the workbench has no room to show it at all.
        """
        if self.height() < _UNDER_MIN * 2 and self.height() > 0:
            return False
        self.close_under_canvas()
        self._under_key = key
        self._under_widget = widget
        self._under_height = max(_UNDER_MIN, min(height, self.height() * 6 // 10 or height))
        self._under_layout.addWidget(widget)
        widget.show()
        self._under.show()
        self._place_under()
        return True

    def close_under_canvas(self) -> None:
        widget = self._under_widget
        if widget is None:
            return
        self._under.hide()
        self._under_layout.removeWidget(widget)
        widget.hide()
        widget.setParent(self)
        self._under_widget = None
        self._under_key = ""

    def under_canvas_key(self) -> str:
        return self._under_key

    def under_canvas_height(self) -> int:
        return self._under_height

    def set_under_canvas_listener(self, callback: Optional[Callable[[int], None]]) -> None:
        """Called with the new height after the user drags the drawer's top edge."""
        self._under_listener = callback

    def _under_covers(self) -> bool:
        column = self._canvas_col.height()
        return self.height() < _SHORT_HEIGHT or column - self._under_height - self._canvas_col.handleWidth() < _CANVAS_MIN

    def _place_under(self) -> None:
        if self._under_widget is None:
            return
        column = self._canvas_col
        if self._under_covers():
            if self._under.parentWidget() is not self:
                self._under.setParent(self)
            height = min(self._under_height, column.height())
            origin = column.mapTo(self, QPoint(0, 0))
            self._under.setMinimumHeight(0)
            self._under.setMaximumHeight(16777215)
            self._under.setGeometry(origin.x(), origin.y() + column.height() - height, column.width(), height)
            self._under.show()
            self._under.raise_()
            return
        if column.indexOf(self._under) < 0:
            column.addWidget(self._under)
        self._under.setMinimumHeight(_UNDER_MIN)
        self._under.setMaximumHeight(max(_UNDER_MIN, column.height() * 6 // 10))
        self._under.show()
        total = max(column.height(), self._under_height + _CANVAS_MIN)
        column.setSizes([total - self._under_height, self._under_height])

    def _under_moved(self, _pos: int, _index: int) -> None:
        if self._under_widget is None or self._under_covers():
            return
        sizes = self._canvas_col.sizes()
        if len(sizes) < 2:
            return
        self._under_height = max(_UNDER_MIN, sizes[1])
        if self._under_listener is not None:
            self._under_listener(self._under_height)

    def open_beside_canvas(
        self, key: str, widget: QWidget, *, share: float = 0.45, min_canvas: int = 360, readable: int = 0
    ) -> bool:
        """The split at the right of the canvas (UX-PREV-004). One at a time.

        It takes ``share`` of the canvas row, or less down to ``BESIDE_MIN``, so
        the canvas keeps ``min_canvas`` px. When the row is still too narrow (a
        1366 px ChoreBoy screen), the Outline pane and then the inspector go to
        their rails while the split is open and come back when it closes. With
        ``readable`` (px), a step that gives the split that much wins over an
        earlier one that merely fits.
        Returns False, and opens nothing, when even that does not fit; the
        caller says why in its own words.
        """
        self.close_beside_canvas()
        row = self._canvas_row
        plan = self._given_plan
        left_gain = plan.left_width - RAIL_WIDTH if plan is not None and plan.left_docked else 0
        right_gain = plan.inspector_width - RAIL_WIDTH if plan is not None and plan.inspector_docked else 0
        fit = fit_beside(
            row.width(),
            row.handleWidth(),
            share=share,
            min_canvas=min_canvas,
            left_gain=max(0, left_gain),
            right_gain=max(0, right_gain),
            readable=readable,
        )
        if fit is None:
            return False
        width = row.width()
        if fit.rail_left or fit.rail_right:
            self._beside_rails = (fit.rail_left, fit.rail_right)
            width += (left_gain if fit.rail_left else 0) + (right_gain if fit.rail_right else 0)
            if plan is not None:
                self.apply_plan(plan)
        self._beside_key = key
        self._beside_widget = widget
        row.addWidget(widget)
        widget.show()
        row.setSizes([width - fit.beside - row.handleWidth(), fit.beside])
        return True

    def beside_width(self) -> int:
        """Width in px of the split beside the canvas, 0 when none is open."""
        sizes = self._canvas_row.sizes()
        return int(sizes[1]) if self._beside_widget is not None and len(sizes) > 1 else 0

    def beside_rails(self) -> Tuple[bool, bool]:
        """Which panes (Outline, inspector) are on their rails because the split is open."""
        return self._beside_rails

    def close_beside_canvas(self) -> None:
        widget = self._beside_widget
        if widget is None:
            return
        widget.hide()
        widget.setParent(self)
        self._beside_widget = None
        self._beside_key = ""
        if self._beside_rails != (False, False):
            self._beside_rails = (False, False)
            if self._given_plan is not None:
                self.apply_plan(self._given_plan)

    def beside_canvas_key(self) -> str:
        return self._beside_key

    def _show_rail(self, side: str) -> None:
        if side == "left" and not self._left_open:
            self._left_stack.setCurrentWidget(self._left_rail)
        if side == "right" and not self._right_open:
            self._right_stack.setCurrentWidget(self._right_rail)

    def _dock(self, side: str) -> None:
        if side == "left":
            self._left_open = False
            self._return_body("left")
            self._left_stack.setCurrentWidget(self._left_body)
        else:
            self._right_open = False
            self._return_body("right")
            self._right_stack.setCurrentWidget(self.inspector)
        if not self._left_open and not self._right_open:
            self._drawer.hide()
        self._notify_drawer()

    def _open_drawer(self, side: str) -> None:
        self._park_drawer_child()
        self._left_open = side == "left"
        self._right_open = side == "right"
        self._drawer_side = side
        body = self._left_body if side == "left" else self.inspector
        self._drawer_host_layout.addWidget(body)
        body.show()
        if side == "left":
            self._left_stack.setCurrentWidget(self._left_rail)
        else:
            self._right_stack.setCurrentWidget(self._right_rail)
        self._drawer.show()
        self._drawer.raise_()
        self._place_drawer()
        self._notify_drawer()

    def _notify_drawer(self) -> None:
        listener = self._drawer_listener
        if listener is not None:
            listener()

    def _apply_padding(self, padding: int) -> None:
        for pane in (self.outline, self.insert, self.inspector):
            layout = pane.layout()
            if layout is not None:
                layout.setContentsMargins(padding, padding, padding, padding)

    def _park_drawer_child(self) -> None:
        if self._drawer_host_layout.count() == 0:
            return
        self._return_body(self._drawer_side)

    def _return_body(self, side: str) -> None:
        if side == "left":
            if self._left_body.parent() is not self._left_stack:
                self._left_stack.insertWidget(0, self._left_body)
        elif side == "right":
            if self.inspector.parent() is not self._right_stack:
                self._right_stack.insertWidget(0, self.inspector)

    def _pin_clicked(self) -> None:
        if self._drawer_side == "left":
            self._on_pin_left()
        elif self._drawer_side == "right":
            self._on_pin_inspector()

    def _place_drawer(self) -> None:
        if self._drawer.isHidden() or self._plan is None:
            return
        width = self._plan.drawer_width if self._drawer_side == "left" else self._plan.inspector_drawer
        x = RAIL_WIDTH if self._drawer_side == "left" else max(0, self.width() - RAIL_WIDTH - width)
        self._drawer.setGeometry(x, 0, width, self.height())
        self._drawer.raise_()

    def _remember_widths(self, _pos: int, _index: int) -> None:
        if self._applying:
            return
        plan = self._plan
        if plan is None or plan.density != "wide" or not plan.left_docked or not plan.inspector_docked:
            return
        sizes = self._splitter.sizes()
        if len(sizes) < 3:
            return
        self._on_widths(sizes[0], sizes[2])

    def _size_panes(self, plan: LayoutPlan) -> None:
        left = self._left_stack
        right = self._right_stack
        left_width = plan.left_width
        view = self._left_scroll.viewport().height()
        # The column scrollbar sits inside the pane. Give that width back so a
        # scrolling column keeps the same room for outline names.
        if (
            plan.left_docked
            and view > 40
            and self._left_split.minimumHeight() > view
        ):
            left_width += self._left_scroll.verticalScrollBar().sizeHint().width()
        if plan.density == "wide" and plan.left_docked:
            left.setMinimumWidth(LEFT_MIN)
            left.setMaximumWidth(LEFT_MAX)
        else:
            left.setMinimumWidth(left_width)
            left.setMaximumWidth(left_width)
        if plan.density == "wide" and plan.inspector_docked:
            right.setMinimumWidth(INSPECTOR_MIN)
            right.setMaximumWidth(INSPECTOR_MAX)
        else:
            right.setMinimumWidth(plan.inspector_width)
            right.setMaximumWidth(plan.inspector_width)
        handle = self._splitter.handleWidth()
        canvas = max(0, self.width() - left_width - plan.inspector_width - handle * 2)
        self._applying = True
        try:
            self._splitter.setSizes([left_width, canvas, plan.inspector_width])
        finally:
            self._applying = False


__all__ = ["FormToolbar", "FormWorkbench", "NoticeBar", "OutlinePane", "problems_link_color"]
