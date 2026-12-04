# pyright: reportAttributeAccessIssue=false
"""Wait on the Qt event loop on both bindings.

PySide2's ``QTest`` has no ``qWait``. ``processEvents`` also skips
``DeferredDelete`` posted while no loop is running, so a popup that
closes with ``WA_DeleteOnClose`` stays reachable until a loop turn.
"""

from __future__ import annotations


def qt_wait(milliseconds: int) -> None:
    """Run the event loop for ``milliseconds`` so timers and deletes happen."""
    from app.qt.QtCore import QEventLoop, QTimer
    from app.qt.qt_compat import exec_qt

    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    exec_qt(loop)


def run_pending_deletes() -> None:
    """Run the ``deleteLater`` calls already made. Nothing else is deleted.

    Outside ``exec`` Qt only delivers ``DeferredDelete`` on request. A widget
    tree left pending is otherwise freed by Python's cyclic collector, which
    PySide6 6.8 can turn into a double free.
    """
    import sys

    if "app.qt.QtCore" not in sys.modules:
        return
    from app.qt.QtCore import QCoreApplication, QEvent
    from app.qt.qt_compat import enum_value

    if QCoreApplication.instance() is None:
        return
    kind = getattr(getattr(QEvent, "Type", QEvent), "DeferredDelete")
    QCoreApplication.sendPostedEvents(None, enum_value(kind))
