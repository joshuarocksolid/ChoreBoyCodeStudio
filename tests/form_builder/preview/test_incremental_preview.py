# pyright: reportAttributeAccessIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
"""Incremental Form Builder preview tests: planner, director coalescing, child differential parity, and end-to-end routing."""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from app.features.form_builder.engine.commands.catalog import (
    DeleteNodes,
    Rename,
    SetLayoutStretch,
    SetLogic,
    SetProperty,
)
from app.features.form_builder.engine.ipc.director import Deliver, PreviewDirector, WriteFrame
from app.features.form_builder.engine.ipc.protocol import (
    Appearance,
    LayoutPatch,
    LoadForm,
    PropertyPatch,
    Ready,
    Response,
    UpdateForm,
    decode_line,
    encode_frame,
)
from app.features.form_builder.engine.ipc.refresh import plan_incremental_update
from app.features.form_builder.engine.ipc.timing import DirectorConfig
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.values import (
    BoolValue,
    ColorValue,
    EnumValue,
    FontValue,
    NumberValue,
    PaletteValue,
    RectValue,
    SizeValue,
    StringValue,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_FORM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>OrderForm</class>
 <widget class="QWidget" name="OrderForm">
  <property name="geometry"><rect><x>0</x><y>0</y><width>480</width><height>360</height></rect></property>
  <property name="windowTitle"><string>Order</string></property>
  <layout class="QVBoxLayout" name="mainLayout">
   <property name="spacing"><number>6</number></property>
   <property name="leftMargin"><number>12</number></property>
   <property name="topMargin"><number>12</number></property>
   <property name="rightMargin"><number>12</number></property>
   <property name="bottomMargin"><number>12</number></property>
   <item>
    <widget class="QLabel" name="titleLabel">
     <property name="text"><string>Customer Order</string></property>
    </widget>
   </item>
   <item>
    <widget class="QLineEdit" name="nameEdit">
     <property name="placeholderText"><string>Enter name</string></property>
    </widget>
   </item>
   <item>
    <widget class="QPushButton" name="saveButton">
     <property name="text"><string>Save</string></property>
    </widget>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""


def _open_session(tmp_path: Path, xml: str = _FORM_XML) -> FormSession:
    forms = tmp_path / "forms"
    forms.mkdir(parents=True, exist_ok=True)
    path = forms / "order.ui"
    path.write_text(xml, encoding="utf-8")
    scope = FormScope(
        kind="project",
        ui_path=str(path),
        project_root=str(tmp_path),
        generated_path=str(forms / "ui_order.py"),
        window_path=str(forms / "order_window.py"),
        module_name="forms.ui_order",
    )
    return FormSession.open(xml, path=str(path), scope=scope)


# =============================================================================
# 1. Protocol codec & pure engine planner
# =============================================================================


def test_layout_patch_and_update_form_protocol_round_trip() -> None:
    msg = UpdateForm(
        request_id="r1",
        view_id="v1",
        base_revision=2,
        revision=3,
        patches=(PropertyPatch("titleLabel", "text", {"kind": "string", "text": "Updated"}),),
        layout_patches=(
            LayoutPatch("mainLayout", "property", "spacing", {"kind": "number", "value": 16}),
            LayoutPatch("mainLayout", "field", "stretch", "1,2,0"),
        ),
        raise_window=True,
    )
    decoded = decode_line(encode_frame(msg).rstrip("\n"))
    assert decoded == msg


def test_planner_produces_update_for_properties_and_layouts_and_rejects_structural(tmp_path: Path) -> None:
    session = _open_session(tmp_path)
    try:
        doc = session.document
        captured: List[Any] = []
        sub = session.log.subscribe(captured.append, priority=40)
        base_rev = doc.revision
        lbl = doc.by_name("titleLabel")[0]
        layout_id = doc.root.layout.id
        session.log.execute(SetProperty(lbl, "text", StringValue("Invoice Header")))
        session.log.execute(SetProperty(layout_id, "spacing", NumberValue(18)))
        session.log.execute(SetLayoutStretch(layout_id, "stretch", "1,2,1"))

        planned = plan_incremental_update(doc, captured, base_revision=base_rev, view_id="v1")
        assert planned is not None
        assert planned.base_revision == base_rev
        assert planned.revision == doc.revision
        assert len(planned.patches) == 1
        assert planned.patches[0].object_name == "titleLabel"
        assert planned.patches[0].name == "text"
        assert len(planned.layout_patches) == 2
        assert {(p.object_name, p.kind, p.name) for p in planned.layout_patches} == {
            ("mainLayout", "property", "spacing"),
            ("mainLayout", "field", "stretch"),
        }

        # Rename forces full reload.
        captured.clear()
        rev2 = doc.revision
        session.log.execute(Rename(lbl, "headerLabel"))
        assert plan_incremental_update(doc, captured, base_revision=rev2, view_id="v1") is None

        # Structural delete forces full reload.
        captured.clear()
        rev3 = doc.revision
        btn = doc.by_name("saveButton")[0]
        session.log.execute(DeleteNodes((btn,)))
        assert plan_incremental_update(doc, captured, base_revision=rev3, view_id="v1") is None
        sub.close()
    finally:
        session.dispose()


def test_planner_try_mode_allows_cosmetic_and_blocks_logic_or_formula_value(tmp_path: Path) -> None:
    session = _open_session(tmp_path)
    try:
        doc = session.document
        lbl = doc.by_name("titleLabel")[0]
        btn = doc.by_name("saveButton")[0]
        edit = doc.by_name("nameEdit")[0]
        # Give saveButton an enabled-when formula referencing nameEdit.
        session.log.execute(SetLogic(btn, "cbcsEnabledWhen", "nameEdit != ''"))

        captured: List[Any] = []
        sub = session.log.subscribe(captured.append, priority=40)

        # Cosmetic tooltip/font change on nameEdit is safe in Try mode.
        rev0 = doc.revision
        session.log.execute(SetProperty(edit, "toolTip", StringValue("Customer full name")))
        planned = plan_incremental_update(doc, captured, base_revision=rev0, view_id="v1", try_mode=True)
        assert planned is not None and len(planned.patches) == 1

        # Value-bearing text edit on referenced widget nameEdit forces full Try reload.
        captured.clear()
        rev1 = doc.revision
        session.log.execute(SetProperty(edit, "text", StringValue("Alice")))
        assert plan_incremental_update(doc, captured, base_revision=rev1, view_id="v1", try_mode=True) is None

        # Unreferenced label text is safe in Try mode.
        captured.clear()
        rev2 = doc.revision
        session.log.execute(SetProperty(lbl, "text", StringValue("Order Details")))
        planned2 = plan_incremental_update(doc, captured, base_revision=rev2, view_id="v1", try_mode=True)
        assert planned2 is not None and len(planned2.patches) == 1

        # Logic change itself forces full Try reload.
        captured.clear()
        rev3 = doc.revision
        session.log.execute(SetLogic(btn, "cbcsEnabledWhen", "True"))
        assert plan_incremental_update(doc, captured, base_revision=rev3, view_id="v1", try_mode=True) is None
        sub.close()
    finally:
        session.dispose()


# =============================================================================
# 2. Director coalescing of consecutive pending UpdateForms
# =============================================================================


def test_director_coalesces_consecutive_update_forms_without_dropping_patches() -> None:
    director = PreviewDirector(host_pid=1, config=DirectorConfig(prewarm=True))
    effects = director.note_form_opened(0.0)
    hello_frame = next(e for e in effects if isinstance(e, WriteFrame))
    hello = decode_line(hello_frame.text.rstrip("\n"))
    director.on_stdout(0.1, encode_frame(Ready(10, "3.11", "6.8", "6.8", False)))
    director.on_stdout(0.1, encode_frame(Response(request_id=hello.request_id, ok=True, result={})))
    assert director.state == "ready"

    # Send initial LoadForm at revision 1 and ACK it.
    load = LoadForm(
        request_id="load1",
        view_id="v1",
        form_path="f.ui",
        module_name="ui_f",
        module_source="class Ui_F: pass",
        ui_xml=None,
        project_root=None,
        sys_path=(),
        appearance=Appearance(),
        keep_values=False,
        revision=1,
    )
    director.request(0.2, load)
    director.on_stdout(0.25, encode_frame(Response(request_id="load1", ok=True, result={"revision": 1})))

    # Send u1 (in flight: rev 1 -> 2).
    u1 = UpdateForm("u1", "v1", 1, 2, (PropertyPatch("a", "text", "1"),))
    eff1 = director.request(0.3, u1)
    assert any(isinstance(e, WriteFrame) for e in eff1)

    # While u1 is in flight, queue u2 (rev 2 -> 3) then u3 (rev 3 -> 4).
    u2 = UpdateForm("u2", "v1", 2, 3, (PropertyPatch("b", "text", "2"),))
    u3 = UpdateForm("u3", "v1", 3, 4, (PropertyPatch("c", "text", "3"),))
    director.request(0.31, u2)
    eff3 = director.request(0.32, u3)
    # u2 must be marked coalesced.
    assert any(isinstance(e, Deliver) and isinstance(e.message, Response) and e.message.request_id == "u2" for e in eff3)

    # When u1 completes, the director must dispatch ONE merged UpdateForm with base_revision=2, revision=4, and BOTH b & c!
    after = director.on_stdout(0.35, encode_frame(Response(request_id="u1", ok=True, result={"revision": 2})))
    sent_frames = [decode_line(e.text.rstrip("\n")) for e in after if isinstance(e, WriteFrame)]
    assert len(sent_frames) == 1
    merged = sent_frames[0]
    assert isinstance(merged, UpdateForm)
    assert merged.base_revision == 2
    assert merged.revision == 4
    assert [(p.object_name, p.value) for p in merged.patches] == [("b", "2"), ("c", "3")]


# =============================================================================
# 3. Differential verification: incremental UpdateForm vs fresh LoadForm
# =============================================================================


def _snapshot_qt_view(widget: Any) -> Dict[str, Any]:
    from app.qt.QtWidgets import QLayout, QWidget

    snap: Dict[str, Any] = {"widgets": {}, "layouts": {}}
    all_widgets = [widget] + list(widget.findChildren(QWidget))
    for w in all_widgets:
        name = w.objectName()
        if not name:
            continue
        info: Dict[str, Any] = {
            "enabled": w.isEnabled(),
            "toolTip": w.toolTip(),
            "styleSheet": w.styleSheet(),
            "font_family": w.font().family(),
            "font_pt": w.font().pointSize(),
            "font_bold": w.font().bold(),
            "min_size": (w.minimumWidth(), w.minimumHeight()),
        }
        if hasattr(w, "text") and callable(w.text):
            info["text"] = w.text()
        if hasattr(w, "placeholderText") and callable(w.placeholderText):
            info["placeholderText"] = w.placeholderText()
        if w is widget:
            info["size"] = (w.width(), w.height())
            info["windowTitle"] = w.windowTitle()
        snap["widgets"][name] = info
    for lay in widget.findChildren(QLayout):
        name = lay.objectName()
        if not name:
            continue
        m = lay.contentsMargins()
        linfo: Dict[str, Any] = {
            "spacing": lay.spacing(),
            "margins": (m.left(), m.top(), m.right(), m.bottom()),
        }
        if hasattr(lay, "stretch") and hasattr(lay, "count"):
            linfo["stretch"] = [lay.stretch(i) for i in range(lay.count())]
        snap["layouts"][name] = linfo
    return snap


def test_differential_incremental_update_matches_fresh_load_form(tmp_path: Path) -> None:
    pytest.importorskip("app.qt.QtWidgets", exc_type=ImportError)
    from app.features.form_builder.integration.preview_notice import build_load_form
    from app.features.form_builder.qtside.preview.child.session import ChildSession
    from app.qt.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    session = _open_session(tmp_path)
    sent: List[Any] = []

    class _Writer:
        def send(self, msg: Any) -> None:
            sent.append(msg)

    child = ChildSession(_Writer(), app)  # type: ignore[arg-type]
    try:
        path = str(tmp_path / "forms" / "order.ui")
        # Initial LoadForm on view "inc".
        load0 = build_load_form(session, path, "inc", request_id="l0")
        child._dispatch(load0)
        assert sent[-1].ok, sent[-1].detail

        # Apply a rich set of property + reset + layout edits to the document.
        doc = session.document
        captured: List[Any] = []
        sub = session.log.subscribe(captured.append, priority=40)
        base_rev = doc.revision
        lbl = doc.by_name("titleLabel")[0]
        edit = doc.by_name("nameEdit")[0]
        btn = doc.by_name("saveButton")[0]
        lay = doc.root.layout.id

        session.log.execute(SetProperty(lbl, "text", StringValue("Updated Title")))
        session.log.execute(SetProperty(lbl, "font", FontValue(family="Courier", pointsize=14, bold=True)))
        session.log.execute(SetProperty(edit, "toolTip", StringValue("Type customer name")))
        session.log.execute(SetProperty(btn, "enabled", BoolValue(False)))
        session.log.execute(SetProperty(btn, "minimumSize", SizeValue(120, 36)))
        session.log.execute(SetProperty(doc.root.id, "windowTitle", StringValue("Order #42")))
        session.log.execute(SetProperty(doc.root.id, "geometry", RectValue(0, 0, 540, 400)))
        session.log.execute(SetProperty(lay, "spacing", NumberValue(20)))
        session.log.execute(SetProperty(lay, "leftMargin", NumberValue(24)))
        session.log.execute(SetProperty(lay, "topMargin", None))
        session.log.execute(SetLayoutStretch(lay, "stretch", "1,3,0"))

        update = plan_incremental_update(doc, captured, base_revision=base_rev, view_id="inc", request_id="u1")
        assert update is not None
        child._dispatch(update)
        resp_u = sent[-1]
        assert resp_u.ok, resp_u.detail
        assert resp_u.result["incremental"] is True

        # Now test property reset back to default as a second UpdateForm.
        captured.clear()
        rev_mid = doc.revision
        session.log.execute(SetProperty(btn, "enabled", None))
        session.log.execute(SetProperty(edit, "toolTip", None))
        update2 = plan_incremental_update(doc, captured, base_revision=rev_mid, view_id="inc", request_id="u2")
        assert update2 is not None
        child._dispatch(update2)
        assert sent[-1].ok, sent[-1].detail

        # Build a brand new LoadForm on view "fresh" from the final document and compare!
        load_fresh = build_load_form(session, path, "fresh", request_id="lf")
        child._dispatch(load_fresh)
        assert sent[-1].ok, sent[-1].detail
        app.processEvents()

        inc_snap = _snapshot_qt_view(child._views["inc"].widget)
        fresh_snap = _snapshot_qt_view(child._views["fresh"].widget)
        assert inc_snap == fresh_snap
        sub.close()
    finally:
        for vid in list(child._views):
            child._views.pop(vid).widget.deleteLater()
        app.processEvents()
        session.dispose()


# =============================================================================
# 4. End-to-end warm PreviewControl routing + crash fallback + timing
# =============================================================================


def _pump_until(app: Any, predicate: Callable[[], bool], seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.002)
    return False


def test_end_to_end_preview_control_uses_update_form_and_falls_back_on_crash(tmp_path: Path) -> None:
    pytest.importorskip("app.qt.QtWidgets", exc_type=ImportError)
    from app.features.form_builder.integration.preview_control import PreviewControl
    from app.features.form_builder.integration.preview_notice import PreviewNotices
    from app.features.form_builder.qtside.preview.launch import (
        current_runtime_python,
        python_preview_command,
        repo_root,
    )
    from app.features.form_builder.qtside.preview.pool import PreviewPool
    from app.qt.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    session = _open_session(tmp_path)
    path = str(tmp_path / "forms" / "order.ui")
    pool = PreviewPool(
        command=python_preview_command(current_runtime_python(), repo_root()),
        config=DirectorConfig(
            backoff=(0.0, 0.2, 0.2),
            handshake_timeout=20.0,
            request_timeout=15.0,
            shutdown_grace=0.4,
            ping_interval=30.0,
            prewarm=False,
        ),
        root=repo_root(),
    )

    class _Surface:
        def __init__(self) -> None:
            self.session = session
            self.said: List[str] = []

        def form_path(self) -> str:
            return path

        def window(self) -> object:
            return object()

        def narrate(self, text: str) -> None:
            self.said.append(text)

    surface = _Surface()
    notices = PreviewNotices(surface, session, pool)
    control = PreviewControl(surface, notices)
    try:
        # Cold open -> full LoadForm.
        control.preview()
        assert _pump_until(app, lambda: notices.last_response is not None, 30.0), pool.status()
        assert notices.last_response.ok, notices.last_response.detail
        assert notices.last_refresh_kind == "load"
        spawns_after_cold = len(pool.spawn_monotonic)
        child_pid = pool.status().child_pid
        assert child_pid is not None

        # Property edit -> PreviewControl.preview() routes through fast incremental UpdateForm!
        lbl = session.document.by_name("titleLabel")[0]
        notices.last_response = None
        t0 = time.perf_counter()
        session.log.execute(SetProperty(lbl, "text", StringValue("Fast Patch")))
        control.preview()
        assert _pump_until(app, lambda: notices.last_response is not None, 10.0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert notices.last_response.ok, notices.last_response.detail
        assert notices.last_refresh_kind == "update"
        assert notices.last_response.result.get("incremental") is True
        assert len(pool.spawn_monotonic) == spawns_after_cold
        assert elapsed_ms < 250.0, "expected fast incremental update, took %.2f ms" % elapsed_ms

        # Structural edit -> automatically falls back to full LoadForm.
        notices.last_response = None
        btn = session.document.by_name("saveButton")[0]
        session.log.execute(DeleteNodes((btn,)))
        control.preview()
        assert _pump_until(app, lambda: notices.last_response is not None, 15.0)
        assert notices.last_response.ok, notices.last_response.detail
        assert notices.last_refresh_kind == "load"
        assert "saveButton" not in notices.last_response.result["object_names"]

        # Abrupt child termination -> next edit + preview recovers seamlessly via full LoadForm!
        os.kill(child_pid, signal.SIGKILL)
        assert _pump_until(app, lambda: pool.status().crashes_in_window >= 1, 10.0)
        notices.last_response = None
        session.log.execute(SetProperty(lbl, "text", StringValue("After Crash")))
        control.preview()
        assert _pump_until(app, lambda: notices.last_response is not None, 30.0), pool.status()
        assert notices.last_response.ok, notices.last_response.detail
        assert notices.last_refresh_kind == "load"
        assert notices.last_response.result["texts"]["titleLabel"] == "After Crash"
    finally:
        control.close()
        pool.shutdown()
        session.dispose()
