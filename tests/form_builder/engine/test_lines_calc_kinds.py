"""Calculated line columns show a value for every kind a person can declare.

The expected cell text below is worked out by hand from the seeded rows, not
by calling the formula engine.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, List, Sequence
from xml.sax.saxutils import escape

import pytest

from app.features.form_builder.engine.data.check import run_checks
from app.features.form_builder.engine.data.schema import Column, Reference, Schema, Table
from app.features.form_builder.engine.data.source import CalcColumn, DataColumn, RecordSource, Rows, write_rows
from tests.form_builder.engine.test_m8_2_scenario import _document, _xml, record_window

pytestmark = pytest.mark.unit

_DATA = (
    DataColumn("required_qty", "Required"),
    DataColumn("issued_qty", "Issued"),
    DataColumn("unit_cost", "Unit cost"),
)


def _rows(calcs: Sequence[CalcColumn]) -> Rows:
    return Rows("work_order_materials", "work_order_id", "id", _DATA + tuple(calcs), "id")


def _ui(calcs: Sequence[CalcColumn]) -> str:
    extra = '    <property name="cbcsRows" stdset="0"><string notr="true">%s</string></property>\n' % escape(
        write_rows(_rows(calcs))
    )
    return _xml(
        RecordSource("shop", "work_orders", "id"),
        (("QLineEdit", "woNumberEdit", "wo_number", ""), ("QTableView", "linesView", "", extra)),
    )


def _schema() -> Schema:
    return Schema(
        "shop",
        "sqlite",
        "",
        "2026-12-03T00:00:00",
        "sqlite3",
        (
            Table("work_orders", (Column("id", "INTEGER", False), Column("wo_number", "TEXT", False)), key="id"),
            Table(
                "work_order_materials",
                (
                    Column("id", "INTEGER", False),
                    Column("work_order_id", "INTEGER", False, references=Reference("work_orders", "id")),
                    Column("required_qty", "NUMERIC(10, 3)", False),
                    Column("issued_qty", "NUMERIC(10, 3)", True),
                    Column("unit_cost", "NUMERIC(10, 4)", False),
                ),
                key="id",
            ),
        ),
    )


def _prepare(root: Path) -> Path:
    path = root / "data" / "shop.db"
    path.parent.mkdir(parents=True)
    connection = sqlite3.connect(str(path))
    try:
        connection.executescript(
            """
            CREATE TABLE work_orders (id INTEGER PRIMARY KEY, wo_number TEXT NOT NULL);
            CREATE TABLE work_order_materials (
                id INTEGER PRIMARY KEY,
                work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
                required_qty NUMERIC(10, 3) NOT NULL,
                issued_qty NUMERIC(10, 3),
                unit_cost NUMERIC(10, 4) NOT NULL
            );
            INSERT INTO work_orders (id, wo_number) VALUES (1, 'WO-5001');
            """
        )
        connection.executemany(
            "INSERT INTO work_order_materials (id, work_order_id, required_qty, issued_qty, unit_cost) VALUES (?, 1, ?, ?, ?)",
            (
                (1, "274.000", "100.000", "2.8750"),  # the challenge app's first line
                (2, "48.000", "48.000", "4.1250"),  # fully issued
                (3, "10.500", "12.250", "0.3333"),  # over-issued
                (4, "1.000", None, "0.1250"),  # nothing issued yet, cost lands on a half cent
                (5, 0.3, 0.1, 2.0),  # REAL values, where 0.3 - 0.1 is not 0.2 in binary
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return path


_MANUFACTURING = (
    CalcColumn("remaining_qty", "required_qty - issued_qty", "Remaining", "number:3"),
    CalcColumn("line_cost", "required_qty * unit_cost", "Material Cost", "money"),
    CalcColumn("open_cost", "remaining_qty * unit_cost", "Open Cost", "money"),
    CalcColumn("short_qty", "required_qty - issued_qty", "Short"),
)


def _texts(ui: Any, name: str) -> List[str]:
    model = ui.linesView.model()
    column = ui._cbcs_line_names.index(name)
    return [model.item(row, column).text() for row in range(model.rowCount())]


def test_calculated_line_columns_render_their_declared_format(qapp, tmp_path: Path) -> None:
    del qapp
    with record_window(tmp_path, _ui(_MANUFACTURING), _prepare, schema=_schema()) as (host, _db):
        ui = host.ui
        ui.cbcs_open(1)
        # 274 - 100, 48 - 48, 10.5 - 12.25, blank issued, 0.3 - 0.1
        assert _texts(ui, "remaining_qty") == ["174.000", "0.000", "-1.750", "", "0.200"]
        # 274 * 2.875 = 787.75, 48 * 4.125 = 198, 10.5 * 0.3333 = 3.49965, 1 * 0.125 (half up), 0.3 * 2
        assert _texts(ui, "line_cost") == ["787.75", "198.00", "3.50", "0.13", "0.60"]
        # A calculated column reads an earlier one: 174 * 2.875 = 500.25, 0, -1.75 * 0.3333 = -0.583275
        assert _texts(ui, "open_cost") == ["500.25", "0.00", "-0.58", "", "0.40"]
        # No kind: the value is shown as computed, never blank.
        assert [text != "" for text in _texts(ui, "short_qty")] == [True, True, True, False, True]
        assert all(ui.linesView.model().item(row, ui._cbcs_line_names.index("remaining_qty")).toolTip() == "" for row in range(5))


def test_line_formula_checks_agree_with_the_generated_grid() -> None:
    doc = _document(_ui(_MANUFACTURING))
    codes = [item.code for item in run_checks(doc, None, _schema())]
    assert "FB102" not in codes
    wrong = _document(_ui((CalcColumn("remaining_qty", "required_qty - issued_qty", "Remaining", "date"),)))
    assert "FB102" in [item.code for item in run_checks(wrong, None, _schema())]
