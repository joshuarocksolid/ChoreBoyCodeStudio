# pyright: reportAttributeAccessIssue=false
"""Program D UI resilience: differential realizer parity, rapid tab/close switching, and 200-cycle soak."""

from __future__ import annotations

import gc
import random
import weakref
from pathlib import Path
from typing import List, Tuple

import pytest

from app.features.form_builder.engine.commands.catalog import (
    DeleteNodes,
    InsertFragment,
    Rename,
    SetProperty,
)
from app.features.form_builder.engine.commands.placement import InBoxLayout
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.nodes import LayoutNode
from app.features.form_builder.engine.ui4.spec import Fragment, NodeSpec, PropertyEntry
from app.features.form_builder.engine.ui4.values import BoolValue, NumberValue, StringValue
from app.features.form_builder.integration.provider import FormTabProvider
from app.features.form_builder.qtside.realize import Realizer
from app.qt.QtCore import QCoreApplication, QEvent
from app.qt.QtWidgets import QApplication, QPlainTextEdit, QWidget
from app.shell.tab_content_providers import TabSurfaceRequest
from app.shell.theme_tokens import tokens_from_palette

pytestmark = pytest.mark.unit

_BASE_UI = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>DiffForm</class>
 <widget class="QWidget" name="DiffForm">
  <layout class="QVBoxLayout" name="rootLayout">
   <item>
    <widget class="QLabel" name="titleLabel">
     <property name="text"><string>Initial</string></property>
    </widget>
   </item>
   <item>
    <widget class="QLineEdit" name="nameEdit"/>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""


def _scope(tmp_path: Path, stem: str = "diff") -> FormScope:
    forms = tmp_path / "forms"
    forms.mkdir(parents=True, exist_ok=True)
    return FormScope(
        kind="project",
        ui_path=str(forms / ("%s.ui" % stem)),
        project_root=str(tmp_path),
        generated_path=str(forms / ("ui_%s.py" % stem)),
        window_path=str(forms / ("%s_window.py" % stem)),
        module_name="forms.ui_%s" % stem,
    )


def _open_surface(qapp: QApplication, ui_path: Path, project_root: Path):
    return FormTabProvider().create_surface(
        TabSurfaceRequest(
            file_path=str(ui_path),
            initial_text=ui_path.read_text(encoding="utf-8"),
            parent=None,
            theme=tokens_from_palette(qapp.palette(), force_mode="light"),
            create_source_editor=lambda: QPlainTextEdit(),  # type: ignore[return-value]
            open_linked_file=lambda _p: None,
            project_root=str(project_root),
        )
    )


def _widget_signature(root: QWidget) -> List[Tuple[str, str, bool, str]]:
    found: List[Tuple[str, str, bool, str]] = []
    for widget in [root] + list(root.findChildren(QWidget)):
        name = widget.objectName()
        if not name or name.startswith("qt_"):
            continue
        text = ""
        if hasattr(widget, "text") and callable(widget.text):
            try:
                text = str(widget.text())
            except Exception:
                text = ""
        found.append((type(widget).__name__, name, bool(widget.isEnabled()), text))
    return sorted(found)


def test_differential_incremental_realizer_matches_fresh_full_rebuild(tmp_path: Path, qapp: QApplication) -> None:
    scope = _scope(tmp_path, "diff_realize")
    session = FormSession.open(_BASE_UI, path=scope.ui_path, scope=scope)
    inc_realizer = Realizer(session)
    rng = random.Random(777)

    try:
        inc_realizer.build()
        for step in range(40):
            layout = session.document.root.layout
            assert isinstance(layout, LayoutNode)
            children = [
                n for n in session.document.iter_widgets() if n.id != session.document.root.id and n.object_name
            ]
            op = rng.choice(("insert", "prop", "rename", "delete"))
            if op == "insert" or not children:
                cls = rng.choice(("QPushButton", "QLabel", "QCheckBox", "QLineEdit", "QSpinBox"))
                spec = NodeSpec(
                    "widget",
                    None,
                    (("class_name", cls), ("object_name", "d_%d" % step)),
                    (PropertyEntry("property", "enabled", BoolValue(True)),),
                )
                idx = rng.randint(0, len(layout.children("layout_items")))
                session.log.execute(InsertFragment(InBoxLayout(layout.id, idx), Fragment((spec,))))
            elif op == "prop":
                target = rng.choice(children)
                if target.class_name in ("QPushButton", "QLabel", "QCheckBox"):
                    session.log.execute(SetProperty(target.id, "text", StringValue("Label %d" % step)))
                elif target.class_name == "QSpinBox":
                    session.log.execute(SetProperty(target.id, "value", NumberValue(step % 50)))
                else:
                    session.log.execute(SetProperty(target.id, "enabled", BoolValue(step % 2 == 0)))
            elif op == "rename":
                target = rng.choice(children)
                session.log.execute(Rename(target.id, "r_%d" % step))
            elif op == "delete" and len(children) > 1:
                target = rng.choice(children)
                session.log.execute(DeleteNodes((target.id,)))
            qapp.processEvents()

        inc_root = inc_realizer.root_widget
        assert inc_root is not None
        inc_sig = _widget_signature(inc_root)

        # Fresh rebuild from saved XML must match incremental realizer exactly.
        fresh_session = FormSession.open(session.text(), path=scope.ui_path, scope=scope)
        fresh_realizer = Realizer(fresh_session)
        try:
            fresh_realizer.build()
            qapp.processEvents()
            fresh_root = fresh_realizer.root_widget
            assert fresh_root is not None
            assert inc_sig == _widget_signature(fresh_root)
        finally:
            fresh_realizer.dispose()
    finally:
        inc_realizer.dispose()


def test_rapid_mode_switching_and_close_during_pending_work(tmp_path: Path, qapp: QApplication) -> None:
    ui_path = tmp_path / "forms" / "rapid.ui"
    ui_path.parent.mkdir(parents=True, exist_ok=True)
    ui_path.write_text(_BASE_UI, encoding="utf-8")

    surface = _open_surface(qapp, ui_path, tmp_path)
    try:
        surface.resize(1100, 760)
        surface.show()
        layout = surface.session.document.root.layout
        assert isinstance(layout, LayoutNode)
        # Interleave edits + rapid Design <-> XML mode toggles without letting timers drain first.
        for i in range(10):
            spec = NodeSpec(
                "widget",
                None,
                (("class_name", "QPushButton"), ("object_name", "rapidBtn_%d" % i)),
                (PropertyEntry("property", "text", StringValue("Btn %d" % i)),),
            )
            surface.session.log.execute(InsertFragment(InBoxLayout(layout.id, 0), Fragment((spec,))))
            if hasattr(surface, "show_xml") and hasattr(surface, "show_design"):
                surface.show_xml()
                surface.show_design()
        # Close immediately while deferred inspector/canvas/codegen timers are still hot!
    finally:
        surface.close()
        surface.release()
    for _ in range(6):
        qapp.processEvents()


@pytest.mark.slow
@pytest.mark.timeout(180)
def test_200_cycle_form_surface_open_edit_close_retention_soak(tmp_path: Path, qapp: QApplication) -> None:
    """Program D 200-cycle FormSurface soak: both unedited and edited/undone cycles retain 0 surfaces."""
    ui_path = tmp_path / "forms" / "soak.ui"
    ui_path.parent.mkdir(parents=True, exist_ok=True)
    ui_path.write_text(_BASE_UI, encoding="utf-8")

    ev_del = getattr(getattr(QEvent, "Type", QEvent), "DeferredDelete")
    ev_del_int = int(getattr(ev_del, "value", ev_del))
    refs: List[weakref.ref] = []
    session_refs: List[weakref.ref] = []
    for cycle in range(200):
        surface = _open_surface(qapp, ui_path, tmp_path)
        refs.append(weakref.ref(surface))
        session_refs.append(weakref.ref(surface.session))
        if cycle % 2 == 1:
            layout = surface.session.document.root.layout
            if isinstance(layout, LayoutNode):
                spec = NodeSpec(
                    "widget",
                    None,
                    (("class_name", "QPushButton"), ("object_name", "soakBtn_%d" % cycle)),
                    (PropertyEntry("property", "text", StringValue("Click")),),
                )
                surface.session.log.execute(InsertFragment(InBoxLayout(layout.id, 0), Fragment((spec,))))
                surface.session.log.undo()
            del layout
        surface.close()
        surface.release()
        surface.deleteLater()
        del surface
        if cycle % 25 == 24:
            qapp.processEvents()
            QCoreApplication.sendPostedEvents(None, ev_del_int)
            gc.collect()

    for _ in range(4):
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, ev_del_int)
        gc.collect()
    retained = sum(1 for ref in refs if ref() is not None)
    retained_sessions = sum(1 for ref in session_refs if ref() is not None)
    assert retained == 0, "Expected 0 retained FormSurface instances across 200 cycles, got %d" % retained
    assert retained_sessions == 0, "Expected 0 retained FormSession instances across 200 cycles, got %d" % retained_sessions


def test_outline_pane_focus_in_after_session_dispose_does_not_raise(tmp_path: Path, qapp: QApplication) -> None:
    from app.features.form_builder.integration.outline_pane import OutlinePane
    from app.qt.QtGui import QFocusEvent

    scope = _scope(tmp_path, "focus_dispose.ui")
    session = FormSession.open(_BASE_UI, path=scope.ui_path, scope=scope)
    host = QWidget()
    pane = OutlinePane(lambda _node: None, lambda _collapsed: None, host)
    try:
        pane.attach(session, lambda _kind: None)
        session.dispose()
        ev_type = getattr(getattr(QEvent, "Type", QEvent), "FocusIn")
        ev = QFocusEvent(ev_type)
        assert pane.eventFilter(pane.tree, ev) is False
        pane._drop_unasked_current()
        qapp.processEvents()
    finally:
        pane.close()
        host.close()
        host.deleteLater()
        qapp.processEvents()
