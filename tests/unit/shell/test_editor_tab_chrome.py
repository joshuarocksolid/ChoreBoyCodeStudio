"""A second edit of an already-dirty tab does not ask the host to lay out."""

from __future__ import annotations

import pytest

from app.editors.editor_tab import EditorTabState
from app.qt.QtCore import QEvent, QObject
from app.qt.QtWidgets import QTabWidget, QWidget
from app.shell.editor_tabs_coordinator import EditorTabsCoordinator

pytestmark = pytest.mark.usefixtures("qapp")


def test_second_dirty_present_sends_no_layout_request() -> None:
    host = QWidget()
    host.setObjectName("shell.editorGroupsHost")
    tabs = QTabWidget(host)
    tabs.addTab(QWidget(tabs), "form.ui")
    tab = EditorTabState("/tmp/form.ui", "form.ui", "saved", "edited")
    assert tab.is_dirty
    coordinator = EditorTabsCoordinator(object())
    coordinator.present_tab_at(0, tab, tabs=tabs)

    requests = {"n": 0}
    kind = getattr(getattr(QEvent, "Type", QEvent), "LayoutRequest")

    class _Count(QObject):
        def eventFilter(self, _watched: object, event: object) -> bool:  # noqa: N802
            if event.type() == kind:  # type: ignore[attr-defined]
                requests["n"] += 1
            return False

    counter = _Count()
    host.installEventFilter(counter)
    tabs.installEventFilter(counter)
    coordinator.present_tab_at(0, tab, tabs=tabs)
    assert tabs.tabText(0) == "form.ui *"
    assert requests["n"] == 0
    host.deleteLater()


def test_tab_bar_tracks_pressed_tab_index_across_qt_reorder() -> None:
    """Mid-drag QTabBar reordering must not cause group drag to grab the wrong tab."""
    from app.qt.QtCore import QPoint, Qt
    from app.qt.QtGui import QMouseEvent
    from app.qt.QtWidgets import QApplication
    from app.shell.editor_tab_bar import MiddleClickTabBar

    bar = MiddleClickTabBar()
    bar.addTab("alpha.py")
    bar.addTab("beta.py")
    bar.resize(300, 32)
    bar.show()
    QApplication.processEvents()

    started: list[int] = []
    bar.set_group_drag_callbacks(
        started=lambda index: started.append(index),
        moved=lambda _pos: None,
        finished=lambda _pos: None,
    )
    start = bar.tabRect(0).center()
    QApplication.sendEvent(
        bar,
        QMouseEvent(
            QEvent.MouseButtonPress,
            start,
            bar.mapToGlobal(start),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        ),
    )
    # Simulate Qt's built-in tab reorder moving alpha.py from index 0 to index 1 mid-drag.
    bar.moveTab(0, 1)
    assert bar.tabText(1) == "alpha.py"

    outside = QPoint(bar.width() + QApplication.startDragDistance() + 20, start.y())
    QApplication.sendEvent(
        bar,
        QMouseEvent(
            QEvent.MouseMove,
            outside,
            bar.mapToGlobal(outside),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        ),
    )
    QApplication.sendEvent(
        bar,
        QMouseEvent(
            QEvent.MouseButtonRelease,
            outside,
            bar.mapToGlobal(outside),
            Qt.LeftButton,
            Qt.NoButton,
            Qt.NoModifier,
        ),
    )
    assert started == [1]
    assert bar.tabText(started[0]) == "alpha.py"
    bar.deleteLater()
