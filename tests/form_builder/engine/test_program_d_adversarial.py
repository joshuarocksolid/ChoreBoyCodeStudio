# pyright: reportAttributeAccessIssue=false
"""Program D adversarial correctness suite: randomized state-machine, undo/redo, fuzzing, and rollback."""

from __future__ import annotations

import random
import sqlite3
from pathlib import Path
from typing import List

import pytest

from app.features.form_builder.engine.codegen.api import generate_form_module
from app.features.form_builder.engine.commands.base import CommandRejected
from app.features.form_builder.engine.commands.catalog import (
    DeleteNodes,
    InsertFragment,
    Rename,
    SetLogic,
    SetProperty,
)
from app.features.form_builder.engine.commands.catalog_ext.drop import InsertFormRow
from app.features.form_builder.engine.commands.placement import InBoxLayout
from app.features.form_builder.engine.data.source import RecordSource
from app.features.form_builder.engine.ids import IdAllocator
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.project.fs import OsFileSystem
from app.features.form_builder.engine.project.save import opening_diagnostics, write_generated
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.nodes import LayoutNode, WidgetNode
from app.features.form_builder.engine.ui4.reader import UiReadError, read_ui
from app.features.form_builder.engine.ui4.spec import Fragment, NodeSpec, PropertyEntry
from app.features.form_builder.engine.ui4.values import BoolValue, NumberValue, StringValue
from app.features.form_builder.engine.ui4.writer import write_ui
from tests.form_builder.engine.test_m8_2_scenario import _xml, record_window

pytestmark = pytest.mark.unit


_BOX_FORM = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>RandForm</class>
 <widget class="QWidget" name="RandForm">
  <layout class="QVBoxLayout" name="rootLayout">
   <item>
    <widget class="QLineEdit" name="seedEdit"/>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""

_FORM_LAYOUT_UI = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>RowForm</class>
 <widget class="QWidget" name="RowForm">
  <layout class="QFormLayout" name="formLayout"/>
 </widget>
 <resources/>
 <connections/>
</ui>
"""


def _scope(tmp_path: Path, stem: str = "rand_form") -> FormScope:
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


@pytest.mark.parametrize("seed", [101, 202, 303, 404, 505])
def test_seeded_randomized_editing_undo_redo_lossless_and_differential_codegen(
    tmp_path: Path, seed: int
) -> None:
    rng = random.Random(seed)
    scope = _scope(tmp_path, "rand_%d" % seed)
    session = FormSession.open(_BOX_FORM, path=scope.ui_path, scope=scope)
    initial_xml = session.text()
    snapshots: List[str] = [initial_xml]
    widgets_pool = ("QLineEdit", "QPushButton", "QLabel", "QCheckBox", "QSpinBox")

    for step in range(80):
        layout = session.document.root.layout
        assert isinstance(layout, LayoutNode)
        children = [
            n
            for n in session.document.iter_widgets()
            if n.id != session.document.root.id and n.object_name
        ]
        op = rng.choice(("insert", "insert", "set_prop", "rename", "set_logic", "delete"))
        executed = False
        before_step = session.text()
        try:
            with session.log.transaction("Rand %d" % step) as txn:
                if op == "insert" or not children:
                    cls = rng.choice(widgets_pool)
                    spec = NodeSpec(
                        "widget",
                        None,
                        (("class_name", cls), ("object_name", "w_%d_%d" % (seed, step))),
                        (PropertyEntry("property", "enabled", BoolValue(True)),),
                    )
                    idx = rng.randint(0, len(layout.children("layout_items")))
                    txn.execute(InsertFragment(InBoxLayout(layout.id, idx), Fragment((spec,))))
                    executed = True
                elif op == "set_prop":
                    target = rng.choice(children)
                    if target.class_name in ("QPushButton", "QLabel", "QCheckBox"):
                        txn.execute(SetProperty(target.id, "text", StringValue("V_%d" % step)))
                    elif target.class_name == "QSpinBox":
                        txn.execute(SetProperty(target.id, "maximum", NumberValue(100 + step)))
                    else:
                        txn.execute(SetProperty(target.id, "enabled", BoolValue(step % 2 == 0)))
                    executed = True
                elif op == "rename":
                    target = rng.choice(children)
                    txn.execute(Rename(target.id, "ren_%d_%d" % (seed, step)))
                    executed = True
                elif op == "set_logic":
                    target = rng.choice(children)
                    txn.execute(SetLogic(target.id, "cbcsEnabledWhen", "true" if step % 2 == 0 else "false"))
                    executed = True
                elif op == "delete" and len(children) > 1:
                    target = rng.choice(children)
                    txn.execute(DeleteNodes((target.id,)))
                    executed = True
        except CommandRejected:
            continue
        if executed and session.text() != before_step:
            snapshots.append(session.text())

    final_xml = session.text()
    assert len(snapshots) > 25

    # Differential codegen: live mutated document vs freshly parsed XML must match byte-for-byte.
    live_gen = generate_form_module(session.document, scope=scope, source_bytes=final_xml.encode("utf-8"))
    reloaded = read_ui(final_xml, allocator=IdAllocator()).document
    fresh_gen = generate_form_module(reloaded, scope=scope, source_bytes=final_xml.encode("utf-8"))
    assert live_gen.text is not None
    assert live_gen.text == fresh_gen.text
    assert write_ui(reloaded).text == final_xml

    # Full undo all the way back to initial XML.
    steps_done = len(snapshots) - 1
    for expected_idx in range(steps_done - 1, -1, -1):
        assert session.log.undo() is True
        assert session.text() == snapshots[expected_idx]
    assert session.text() == initial_xml
    assert session.log.undo() is False

    # Full redo all the way back to final XML.
    for expected_idx in range(1, len(snapshots)):
        assert session.log.redo() is True
        assert session.text() == snapshots[expected_idx]
    assert session.text() == final_xml


def test_failed_commands_leave_document_and_history_byte_identical(tmp_path: Path) -> None:
    scope = _scope(tmp_path, "rollback_test")
    session = FormSession.open(_FORM_LAYOUT_UI, path=scope.ui_path, scope=scope)
    layout = session.document.root.layout
    assert isinstance(layout, LayoutNode)

    # Seed one valid row so we have a real undo stack entry.
    spec = NodeSpec("widget", None, (("class_name", "QLineEdit"), ("object_name", "alphaEdit")), ())
    with session.log.transaction("Add alpha") as txn:
        _lbl, alpha_id = txn.execute(InsertFormRow(layout.id, 0, fragment=Fragment((spec,))))
    before_xml = session.text()
    before_rev = session.document.revision
    before_undo = session.log.undo_label()

    # 1. Deleting the root widget is rejected cleanly.
    with pytest.raises(CommandRejected):
        session.log.execute(DeleteNodes((session.document.root.id,)))
    assert session.text() == before_xml
    assert session.document.revision == before_rev
    assert session.log.undo_label() == before_undo

    # 2. Renaming to an invalid Python/Qt identifier is rejected cleanly.
    with pytest.raises(CommandRejected):
        session.log.execute(Rename(alpha_id, "123 not valid!"))
    assert session.text() == before_xml
    assert session.document.revision == before_rev

    # 3. Multi-step transaction that fails mid-way rolls back the first command too.
    with pytest.raises(CommandRejected):
        with session.log.transaction("Partial doomed edit") as txn:
            txn.execute(SetProperty(alpha_id, "text", StringValue("should-revert")))
            txn.execute(DeleteNodes((session.document.root.id,)))
    assert session.text() == before_xml
    assert session.log.undo_label() == before_undo


def test_stale_external_change_and_hand_edit_backup_diagnostics(tmp_path: Path) -> None:
    fs = OsFileSystem()
    scope = _scope(tmp_path, "ext_watch")
    ui_path = Path(scope.ui_path)
    ui_path.write_text(_BOX_FORM, encoding="utf-8")
    doc = read_ui(_BOX_FORM, allocator=IdAllocator()).document
    res = write_generated(scope, doc, _BOX_FORM.encode("utf-8"), fs)
    assert res.text_written is True
    assert opening_diagnostics(scope, _BOX_FORM.encode("utf-8"), fs) == ()

    # External edit to .ui makes existing ui_ext_watch.py stale -> FB505.
    modified_ui = _BOX_FORM.replace("seedEdit", "changedEdit")
    diags = opening_diagnostics(scope, modified_ui.encode("utf-8"), fs)
    assert any(d.code == "FB505" for d in diags)

    # Hand edit to generated ui_ext_watch.py triggers FB501 backup on next regenerate.
    assert scope.generated_path is not None
    gen_path = Path(scope.generated_path)
    gen_path.write_text(gen_path.read_text(encoding="utf-8") + "\n# hand edit\n", encoding="utf-8")
    doc2 = read_ui(modified_ui, allocator=IdAllocator()).document
    res2 = write_generated(scope, doc2, modified_ui.encode("utf-8"), fs)
    assert res2.text_written is True
    assert any(d.code == "FB501" for d in res2.diagnostics)
    backups = list((tmp_path / "cbcs" / "form_builder" / "hand_edits").iterdir())
    assert len(backups) == 1


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "   \n\t  ",
        "<ui version='4.0'><widget",
        "<notaui><child/></notaui>",
        "<?xml version='1.0'?><ui version='4.0'><class>Empty</class></ui>",
        "<?xml version='1.0'?><ui version='4.0'><widget class='QWidget' name='A'><widget class='QWidget' name='B'",
        "\x00\xff\xfe<ui/>",
    ],
)
def test_corrupt_and_malformed_ui_payloads_fail_cleanly_with_ui_read_error(payload: str) -> None:
    with pytest.raises(UiReadError):
        read_ui(payload, allocator=IdAllocator())


def test_unknown_xml_tags_and_custom_attributes_round_trip_losslessly() -> None:
    ui = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>KeepExtra</class>
 <widget class="QWidget" name="KeepExtra">
  <property name="customMeta" stdset="0">
   <string notr="true">keep-me-123</string>
  </property>
 </widget>
 <resources/>
 <connections/>
 <designerdata>
  <property name="gridDeltaX">
   <number>12</number>
  </property>
 </designerdata>
</ui>
"""
    doc = read_ui(ui, allocator=IdAllocator()).document
    out = write_ui(doc).text
    assert "keep-me-123" in out
    assert "gridDeltaX" in out
    assert write_ui(read_ui(out, allocator=IdAllocator()).document).text == out


def test_mid_transaction_db_failure_rolls_back_and_preserves_ui(tmp_path: Path) -> None:
    ui = _xml(
        RecordSource("shop", "orders", "id", order=(("id", "asc"),)),
        (
            ("QLineEdit", "codeEdit", "code", ""),
            ("QSpinBox", "qtySpin", "qty", ""),
        ),
    )

    def prepare(root: Path) -> Path:
        path = root / "data" / "shop.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(
                "CREATE TABLE orders (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, qty INTEGER CHECK(qty > 0))"
            )
            conn.execute("INSERT INTO orders (id, code, qty) VALUES (1, 'ORD-1', 5)")
            conn.commit()
        finally:
            conn.close()
        return path

    seen: List[str] = []
    with record_window(tmp_path, ui, prepare, seen=seen) as (host, db):
        host.ui.cbcs_new()
        host.ui.codeEdit.setText("ORD-BAD")
        host.ui.qtySpin.setValue(0)  # violates CHECK(qty > 0)
        assert host.ui.cbcs_save() is False
        # User's unsaved input stays on screen so they can fix it, and DB stays rolled back!
        assert host.ui.codeEdit.text() == "ORD-BAD"
        conn = sqlite3.connect(str(db))
        try:
            count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        finally:
            conn.close()
        assert count == 1
        # Fixing value and saving succeeds cleanly!
        host.ui.qtySpin.setValue(12)
        assert host.ui.cbcs_save() is True
        conn = sqlite3.connect(str(db))
        try:
            rows = conn.execute("SELECT code, qty FROM orders ORDER BY id").fetchall()
        finally:
            conn.close()
        assert rows == [("ORD-1", 5), ("ORD-BAD", 12)]
