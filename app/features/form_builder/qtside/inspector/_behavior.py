"""The Behavior tab: a host for registered sections (UX-BEH-001, M6.0s).

``behavior_ext`` holds the sections. This host owns the order, the colors and
the layout, builds a section's widget the first time it applies, and calls the
optional hooks a section defines (see ``behavior_ext``). The inspector pane
talks to this class only: ``paint``, ``apply_colors``, ``set_refresh``,
``has_draft``, ``discard_draft`` and ``note_focus``.
"""

from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional

from app.features.form_builder.qtside.inspector._services import Services
from app.features.form_builder.qtside.inspector.behavior_ext import (
    BehaviorSection,
    SectionHost,
    SectionInputs,
    SectionRegistry,
    default_registry,
)
from app.features.form_builder.qtside.inspector.model import BehaviorView
from app.features.form_builder.qtside.realize import Realizer
from app.qt.QtGui import QShowEvent
from app.qt.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

logger = logging.getLogger(__name__)


def _formula_only(document: object) -> bool:
    """True when every edit since the last non-formula write was a formula.

    The event list, the checks and the method list do not change on those
    writes. The State rows do.
    """

    held = getattr(document, "_formula_edits", None)
    if getattr(document, "_formula_pending", False):
        return True
    if not isinstance(held, tuple) or len(held) != 2:
        return False
    before, edits = held
    revision = getattr(document, "revision", None)
    if not isinstance(before, int) or revision == before or not edits:
        return False
    from app.features.form_builder.engine.logic.storage import FORMULA_KEYS

    return all(key in FORMULA_KEYS for _node, key in edits)


def _legacy_section() -> Optional[BehaviorSection]:
    """The M3 list, until M6.1b deletes its file."""
    try:
        from app.features.form_builder.qtside.inspector.behavior_ext import _legacy_connections
    except ImportError:
        return None
    return _legacy_connections.SECTION


class BehaviorPage(QWidget):
    def __init__(
        self,
        services: Services,
        realizer: Realizer,
        parent: QWidget,
        registry: Optional[SectionRegistry] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("formBuilder.behaviorBody")
        names = getattr(QSizePolicy, "Policy", QSizePolicy)
        # Ignored on the width so a 236 px inspector can narrow the page.
        # Minimum on the height so a short page scrolls instead of crushing rows.
        self.setSizePolicy(getattr(names, "Ignored"), getattr(names, "Minimum"))
        self.setMinimumWidth(0)
        self._services = services
        self._realizer = realizer
        self._registry = registry if registry is not None else default_registry()
        self._widgets: Dict[str, QWidget] = {}
        self._failed: Dict[str, bool] = {}
        self._colors: Optional[tuple] = None
        self._refresh: Optional[Callable[[], None]] = None
        self._pending_view: Optional[BehaviorView] = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._layout.addStretch(1)

    # -------------------------------------------------------------- sections

    def sections(self) -> List[BehaviorSection]:
        """The registered sections in display order, with the M3 list standing in for Events."""
        found = list(self._registry.sections())
        if self._registry.get("events") is None:
            legacy = _legacy_section()
            if legacy is not None and all(section.section_id != legacy.section_id for section in found):
                found.append(legacy)
                found.sort(key=lambda section: (section.order, section.section_id))
        return found

    def section_widget(self, section_id: str) -> Optional[QWidget]:
        if self._pending_view is not None and section_id not in self._widgets:
            self.flush_deferred()
        return self._widgets.get(section_id)

    def defer(self, view: BehaviorView) -> None:
        """Remember the latest view while the Behavior tab is hidden."""
        self._pending_view = view
        if not self._widgets:
            inputs = SectionInputs(view, self._services, tuple(self._services.session.selection.state.ids))
            for section in self.sections():
                self._widget_for(section, inputs)

    def flush_deferred(self) -> None:
        pending = self._pending_view
        if pending is None:
            return
        self._pending_view = None
        self.paint(pending)

    def has_deferred(self) -> bool:
        return self._pending_view is not None

    def shown_sections(self) -> List[str]:
        return [section_id for section_id, widget in self._widgets.items() if not widget.isHidden()]

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        # Sections stay hidden until this page is the current tab. A click on
        # the tab does not flush by itself, so ask the pane to paint now.
        refresh = self._refresh
        if refresh is not None and (self._widgets or self._pending_view is not None):
            refresh()

    def paint(self, view: BehaviorView) -> None:
        self._pending_view = None
        document = self._services.session.document
        formula = _formula_only(document)
        inputs = SectionInputs(view, self._services, tuple(self._services.session.selection.state.ids))
        position = 0
        for section in self.sections():
            widget = self._widget_for(section, inputs)
            if widget is None:
                continue
            try:
                shown = bool(section.applies(inputs))
            except Exception:
                logger.exception("behavior section %s predicate failed", section.section_id)
                shown = False
            if shown:
                if self._layout.indexOf(widget) != position:
                    self._layout.removeWidget(widget)
                    self._layout.insertWidget(position, widget)
                position += 1
                # Showing a section under a hidden tab clears focus. The
                # canvas timer then takes it. Keep the widget until the page
                # is actually on screen.
                if self.isVisible():
                    widget.show()
                else:
                    widget.hide()
                if formula and section.section_id != "state" and getattr(widget, "_cbcs_paint_rev", None) is not None:
                    continue
                self._call(section, widget, "paint", inputs)
                setattr(widget, "_cbcs_paint_rev", document.revision)
            else:
                self._layout.removeWidget(widget)
                widget.hide()

    def _widget_for(self, section: BehaviorSection, inputs: SectionInputs) -> Optional[QWidget]:
        found = self._widgets.get(section.section_id)
        if found is not None:
            return found
        if self._failed.get(section.section_id):
            return None
        try:
            if not section.applies(inputs):
                return None
            widget = section.create(SectionHost(self._services, self._realizer, self))
        except Exception:
            logger.exception("behavior section %s could not be built", section.section_id)
            self._failed[section.section_id] = True
            return None
        self._widgets[section.section_id] = widget
        widget.hide()
        refresh = self._refresh
        if refresh is not None:
            self._call(section, widget, "set_refresh", refresh)
        colors = self._colors
        if colors is not None:
            self._call(section, widget, "apply_colors", *colors)
        return widget

    def _call(self, section: BehaviorSection, widget: QWidget, hook: str, *args: object) -> object:
        method = getattr(widget, hook, None)
        if not callable(method):
            return None
        try:
            return method(*args)
        except Exception:
            logger.exception("behavior section %s: %s failed", section.section_id, hook)
            return None

    # ----------------------------------------------------------------- hooks

    def apply_colors(self, panel: str, text: str) -> None:
        self.setStyleSheet(
            "QWidget#formBuilder\\.behaviorBody { background: %s; color: %s; }"
            "QLabel { color: %s; background: transparent; }"
            % (panel, text, text)
        )
        self._colors = (panel, text)
        for section in self.sections():
            widget = self._widgets.get(section.section_id)
            if widget is not None:
                self._call(section, widget, "apply_colors", panel, text)

    def set_refresh(self, refresh: Callable[[], None]) -> None:
        self._refresh = refresh
        for section in self.sections():
            widget = self._widgets.get(section.section_id)
            if widget is not None:
                self._call(section, widget, "set_refresh", refresh)

    def has_draft(self) -> bool:
        return any(
            bool(self._call(section, widget, "has_draft"))
            for section in self.sections()
            for widget in (self._widgets.get(section.section_id),)
            if widget is not None
        )

    def discard_draft(self) -> bool:
        discarded = False
        for section in self.sections():
            widget = self._widgets.get(section.section_id)
            if widget is not None and self._call(section, widget, "discard_draft"):
                discarded = True
        return discarded

    def note_focus(self, focus: object) -> None:
        for section in self.sections():
            widget = self._widgets.get(section.section_id)
            if widget is not None:
                self._call(section, widget, "note_focus", focus)
