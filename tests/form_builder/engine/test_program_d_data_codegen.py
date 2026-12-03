# pyright: reportAttributeAccessIssue=false
"""Program D regression tests for data codegen, widget bounds, lookups, list filters, and openForm."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Tuple
from xml.sax.saxutils import escape

import pytest

from app.features.form_builder.engine.codegen.api import generate_form_module
from app.features.form_builder.engine.codegen.lookup_plan import lookup_plans
from app.features.form_builder.engine.data.connections import Connection, ConnectionSet, save_connections
from app.features.form_builder.engine.data.schema import Column, Reference, Schema, Table
from app.features.form_builder.engine.data.source import (
    ListFilter,
    ListSource,
    Lookup,
    RecordSource,
    write_data,
    write_lookup,
)
from app.features.form_builder.engine.ids import IdAllocator
from app.features.form_builder.engine.logic.codec import Step
from app.features.form_builder.engine.logic.events_codec import EventStep
from app.features.form_builder.engine.logic.formula import analyze
from app.features.form_builder.engine.logic.formula.env import SlotKind
from app.features.form_builder.engine.logic.formula.types import MONEY, NUMBER
from app.features.form_builder.engine.logic.formula_env import env_for
from app.features.form_builder.engine.commands.catalog_ext.events import SetEventSteps
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.defaults import QtClassTable
from app.features.form_builder.engine.ui4.document import UiDocument
from app.features.form_builder.engine.ui4.reader import read_ui
from app.features.form_builder.qtside.data_panel.edits import _field_spec
from app.features.form_builder.qtside.data_panel.lines_sheet import _guess_position
from tests.form_builder.engine.test_m8_2_scenario import _xml, record_window

pytestmark = pytest.mark.unit


def _project_scope(tmp_path: Path, name: str, ui_text: str) -> Tuple[FormScope, UiDocument]:
    forms = tmp_path / "forms"
    forms.mkdir(parents=True, exist_ok=True)
    path = forms / name
    path.write_text(ui_text, encoding="utf-8")
    save_connections(str(tmp_path), ConnectionSet((Connection("shop", "Shop", "sqlite", file="data/shop.db"),)))
    read = read_ui(ui_text, allocator=IdAllocator())
    stem = Path(name).stem
    scope = FormScope(
        kind="project",
        ui_path=str(path),
        project_root=str(tmp_path),
        generated_path=str(forms / ("ui_%s.py" % stem)),
        window_path=str(forms / ("%s_window.py" % stem)),
        module_name="forms.ui_%s" % stem,
    )
    return scope, read.document


def test_bound_plain_text_edit_reads_and_writes_without_settext_crash(tmp_path: Path) -> None:
    ui = _xml(
        RecordSource("shop", "notes_tbl", "id", order=(("id", "asc"),)),
        (
            ("QLineEdit", "titleEdit", "title", ""),
            ("QPlainTextEdit", "bodyEdit", "body", ""),
        ),
    )

    def prepare(root: Path) -> Path:
        path = root / "data" / "shop.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("CREATE TABLE notes_tbl (id INTEGER PRIMARY KEY, title TEXT, body TEXT)")
            conn.execute("INSERT INTO notes_tbl (id, title, body) VALUES (1, 'First', 'Line 1\nLine 2')")
            conn.commit()
        finally:
            conn.close()
        return path

    with record_window(tmp_path, ui, prepare) as (host, db):
        assert host.ui.titleEdit.text() == "First"
        assert host.ui.bodyEdit.toPlainText() == "Line 1\nLine 2"
        host.ui.bodyEdit.setPlainText("Updated multiline\ntext")
        assert host.ui.cbcs_save() is True
        conn = sqlite3.connect(str(db))
        try:
            saved = conn.execute("SELECT body FROM notes_tbl WHERE id = 1").fetchone()
        finally:
            conn.close()
        assert saved == ("Updated multiline\ntext",)


def test_field_spec_sets_wide_numeric_bounds_and_calendar_popup() -> None:
    int_spec = _field_spec("QSpinBox", "qtySpin", None, None)
    int_props = {p.name: p.value for p in int_spec.properties}
    assert int_props["minimum"].value == -2147483647
    assert int_props["maximum"].value == 2147483647

    dec_spec = _field_spec("QDoubleSpinBox", "unitPriceSpin", None, None, decimals=4)
    dec_props = {p.name: p.value for p in dec_spec.properties}
    assert dec_props["minimum"].value == -1000000000000.0
    assert dec_props["maximum"].value == 1000000000000.0
    assert dec_props["decimals"].value == 4

    date_spec = _field_spec("QDateEdit", "invoiceDateEdit", None, None)
    date_props = {p.name: p.value for p in date_spec.properties}
    assert date_props["calendarPopup"].value is True

    dt_spec = _field_spec("QDateTimeEdit", "createdAtEdit", None, None)
    dt_props = {p.name: p.value for p in dt_spec.properties}
    assert dt_props["calendarPopup"].value is True


def test_record_new_applies_cbcs_default_and_stays_clean(tmp_path: Path) -> None:
    ui = _xml(
        RecordSource("shop", "orders", "id", order=(("id", "asc"),)),
        (
            (
                "QLineEdit",
                "statusEdit",
                "status",
                '<property name="cbcsDefault" stdset="0"><string notr="true">"Draft"</string></property>',
            ),
            ("QLineEdit", "codeEdit", "code", ""),
        ),
    )

    def prepare(root: Path) -> Path:
        path = root / "data" / "shop.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT, code TEXT)")
            conn.commit()
        finally:
            conn.close()
        return path

    with record_window(tmp_path, ui, prepare) as (host, db):
        assert host.ui.statusEdit.text() == "Draft"
        assert host.ui.cbcs_is_dirty() is False
        host.ui.codeEdit.setText("ORD-100")
        assert host.ui.cbcs_save() is True
        host.ui.cbcs_new()
        assert host.ui.statusEdit.text() == "Draft"
        assert host.ui.cbcs_is_dirty() is False
        conn = sqlite3.connect(str(db))
        try:
            rows = conn.execute("SELECT status, code FROM orders").fetchall()
        finally:
            conn.close()
        assert rows == [("Draft", "ORD-100")]


def test_list_source_supports_lookup_filter_combo_and_read_only_table(tmp_path: Path) -> None:
    source = ListSource(
        connection="shop",
        columns=("sku", "name"),
        table="products",
        filters=(ListFilter("categoryFilter", "category_id"),),
    )
    lookup = write_lookup(Lookup("categories", "id", "name", order="name", blank="(all categories)"))
    ui_text = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>ProductsList</class>
 <widget class="QWidget" name="ProductsList">
  <property name="cbcsData" stdset="0"><string notr="true">%s</string></property>
  <layout class="QVBoxLayout" name="rootLayout">
   <item>
    <widget class="QComboBox" name="categoryFilter">
     <property name="cbcsLookup" stdset="0"><string notr="true">%s</string></property>
    </widget>
   </item>
   <item>
    <widget class="QTableView" name="listView"/>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
""" % (escape(write_data(source)), escape(lookup))

    scope, doc = _project_scope(tmp_path, "products_list.ui", ui_text)
    plans = lookup_plans(doc, ("categoryFilter",))
    assert len(plans) == 1
    assert plans[0].widget == "categoryFilter"
    assert plans[0].connection == "shop"

    result = generate_form_module(doc, scope=scope, source_bytes=ui_text.encode("utf-8"))
    assert result.text is not None
    assert "_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)" in result.text
    assert "_cell.setEditable(False)" in result.text
    assert "currentData()" in result.text
    assert "currentIndexChanged.connect(" in result.text
    assert "self.cbcs_load_lookups()" in result.text


def test_open_form_window_mode_uses_top_level_flag_retains_ref_and_refreshes_on_close(tmp_path: Path) -> None:
    ui_text = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Hub</class>
 <widget class="QWidget" name="Hub">
  <layout class="QVBoxLayout" name="rootLayout">
   <item>
    <widget class="QPushButton" name="openBtn"/>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""
    scope, _doc = _project_scope(tmp_path, "hub.ui", ui_text)
    # Create target child form so openForm resolves it in the project.
    child_ui = tmp_path / "forms" / "child.ui"
    child_ui.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><ui version="4.0"><class>Child</class>'
        '<widget class="QWidget" name="Child"/></ui>\n',
        encoding="utf-8",
    )
    session = FormSession.open(ui_text, path=scope.ui_path, scope=scope)
    session.log.execute(
        SetEventSteps(
            "openBtn",
            "clicked",
            (
                EventStep(
                    "openForm",
                    raw=Step("openForm", fields=(("form", "child"), ("mode", "window"), ("then", "refreshLookups"))),
                ),
            ),
            caption="Open child form",
        )
    )
    result = generate_form_module(session.document, scope=scope, source_bytes=session.text().encode("utf-8"))
    assert result.text is not None
    assert "Qt.WindowType.Window" in result.text
    assert "_cbcs_open_windows" in result.text
    assert "_CbcsEv.Type.Close" in result.text


def test_formula_env_infers_numeric_kind_for_formatted_qlabel() -> None:
    ui_text = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Calc</class>
 <widget class="QWidget" name="Calc">
  <layout class="QVBoxLayout" name="rootLayout">
   <item>
    <widget class="QLabel" name="subtotalLabel">
     <property name="cbcsFormat" stdset="0"><string notr="true">money</string></property>
     <property name="cbcsValue" stdset="0"><string notr="true">100</string></property>
    </widget>
   </item>
   <item>
    <widget class="QLabel" name="taxLabel">
     <property name="cbcsFormat" stdset="0"><string notr="true">money</string></property>
     <property name="cbcsValue" stdset="0"><string notr="true">subtotalLabel * 0.08</string></property>
    </widget>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""
    doc = read_ui(ui_text, allocator=IdAllocator()).document
    env = env_for(doc, None, QtClassTable.shared())
    assert env.widgets["subtotalLabel"].kind == "money"
    analysis = analyze("subtotalLabel * 0.08", env, SlotKind.value(MONEY))
    assert not analysis.problems
    assert analysis.type in (NUMBER, MONEY)


def test_lines_sheet_guess_position_never_picks_primary_key() -> None:
    table = Table(
        name="invoice_lines",
        columns=(
            Column("id", "INTEGER", False),
            Column("invoice_id", "INTEGER", False, references=Reference("invoices", "id")),
            Column("qty", "INTEGER", False),
            Column("line_no", "INTEGER", False),
        ),
        key="id",
    )
    assert _guess_position(table) == "line_no"

    no_pos_table = Table(
        name="work_order_materials",
        columns=(
            Column("id", "INTEGER", False),
            Column("work_order_id", "INTEGER", False, references=Reference("work_orders", "id")),
            Column("material_id", "INTEGER", False),
            Column("qty", "INTEGER", False),
        ),
        key="id",
    )
    assert _guess_position(no_pos_table) == ""


def test_iso_timestamp_normalization_and_formatted_decimal_parse(tmp_path: Path) -> None:
    ui = _xml(
        RecordSource("shop", "events", "id", order=(("id", "asc"),)),
        (
            ("QDateTimeEdit", "atEdit", "at_ts", ""),
            ("QDoubleSpinBox", "amountSpin", "amount", ""),
        ),
    )
    schema = Schema(
        connection="shop",
        engine="sqlite",
        server="3.45",
        read_at="2026-06-01T00:00:00Z",
        driver="sqlite3",
        tables=(
            Table(
                name="events",
                columns=(
                    Column("id", "INTEGER", False),
                    Column("at_ts", "TIMESTAMP", True),
                    Column("amount", "NUMERIC(12,2)", True),
                ),
                key="id",
            ),
        ),
    )

    def prepare(root: Path) -> Path:
        path = root / "data" / "shop.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, at_ts TEXT, amount TEXT)")
            conn.execute("INSERT INTO events (id, at_ts, amount) VALUES (1, '2026-06-01T14:30:00Z', '$1,249.95')")
            conn.commit()
        finally:
            conn.close()
        return path

    with record_window(tmp_path, ui, prepare, schema=schema) as (host, _db):
        parsed_dt = host.ui._cbcs_from("at_ts", "2026-06-01 14:30:00+00")
        assert isinstance(parsed_dt, datetime)
        assert parsed_dt.year == 2026 and parsed_dt.hour == 14
        parsed_dec = host.ui._cbcs_bind("amount", "$1,249.95")
        assert parsed_dec in ("1249.95", Decimal("1249.95"))
