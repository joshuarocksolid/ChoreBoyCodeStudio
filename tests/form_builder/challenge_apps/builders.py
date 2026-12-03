# pyright: reportAttributeAccessIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
"""Real Code Studio Form Builder workflows for Apps A, B, C, and D.

Every `.ui`, `ui_*.py`, `*_window.py`, `*_rc.py`, and `cbcs_connections.py`
artifact is produced through Code Studio's own Form Builder engine, commands,
data-panel editors, and save/codegen pipeline — never hand-authored XML or
hand-authored `ui_*.py`.
"""

from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app.features.form_builder.engine.commands.catalog import (
    InsertFragment,
    SetItems,
    SetLogic,
    SetProperty,
)
from app.features.form_builder.engine.commands.catalog_ext.checks import AddErrorLabel, SetChecks
from app.features.form_builder.engine.commands.catalog_ext.drop import InsertFormRow
from app.features.form_builder.engine.commands.catalog_ext.events import SetEventSteps
from app.features.form_builder.engine.commands.catalog_ext.main_window import (
    AddEntry,
    AddMainWindowPart,
    AddMenu,
    AddSeparator,
)
from app.features.form_builder.engine.commands.catalog_ext.pages import InsertPage
from app.features.form_builder.engine.commands.catalog_ext.promote import UseOwnClass
from app.features.form_builder.engine.commands.catalog_ext.tab_order import ChangeTabOrder, SetLabelBuddy
from app.features.form_builder.engine.commands.placement import InBoxLayout, InFormRow
from app.features.form_builder.engine.data.connections import Connection, ConnectionSet
from app.features.form_builder.engine.data.connections_module import save_project_connections
from app.features.form_builder.engine.data.schema import Schema, Table
from app.features.form_builder.engine.data.schema_cache import install_schema_reader, store_schema
from app.features.form_builder.engine.data.schema_sqlite import read_sqlite_file
from app.features.form_builder.engine.data.source import (
    CalcColumn,
    DataColumn,
    ListFilter,
    ListSource,
    Lookup,
    Rows,
    read_data,
    read_rows,
    write_rows,
)
from app.features.form_builder.engine.data.types import describe
from app.features.form_builder.engine.logic.checks import Bound, Range, Required
from app.features.form_builder.engine.logic.codec import Step
from app.features.form_builder.engine.logic.events_codec import EventStep
from app.features.form_builder.engine.project.create import create_form
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.project.from_table_plan import (
    ColumnChoice,
    TableRequest,
    include_column,
    plan_forms,
)
from app.features.form_builder.engine.project.fs import OsFileSystem
from app.features.form_builder.engine.project.packaging import inspect_forms, save_form_now
from app.features.form_builder.engine.project.picture_adopt import plan_add, with_picture
from app.features.form_builder.engine.project.save import write_generated
from app.features.form_builder.engine.project.table_form import label_from_column
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.nodes import LayoutNode, WidgetNode
from app.features.form_builder.engine.ui4.spec import Fragment, NodeSpec, PropertyEntry
from app.features.form_builder.engine.ui4.values import (
    BoolValue,
    EnumValue,
    IconSetValue,
    NumberValue,
    ResourcePixmap,
    SizePolicyValue,
    StringValue,
)
from app.features.form_builder.engine.ui4.writer import write_ui
from app.features.form_builder.qtside.data_panel.lines_sheet import lines_on, set_lines
from app.features.form_builder.qtside.data_panel.listing_edits import set_filters
from app.features.form_builder.qtside.data_panel.model import list_source
from app.features.form_builder.qtside.dialogs.table_apply import open_plan

from tests.form_builder.challenge_apps.metrics import WorkflowRecorder
from tests.form_builder.challenge_apps.schemas import (
    seed_app_a_sqlite,
    seed_app_b_sqlite,
    seed_app_c_sqlite,
)


def _init_project(root: Path, name: str) -> None:
    (root / "forms").mkdir(parents=True, exist_ok=True)
    (root / "forms" / "__init__.py").write_text("", encoding="utf-8")
    (root / "cbcs").mkdir(parents=True, exist_ok=True)
    (root / "cbcs" / "project.json").write_text(
        '{"schema_version": 2, "name": "%s", "default_entry": "main.py", "template": "qt_app"}\n' % name,
        encoding="utf-8",
    )


def _table_by_name(schema: Schema, name: str) -> Table:
    for table in schema.tables:
        if table.name == name:
            return table
    raise KeyError(name)


def _default_choices(
    schema: Schema,
    table_name: str,
    overrides: Optional[Dict[str, Tuple[str, str]]] = None,
    exclude: Sequence[str] = (),
) -> Tuple[ColumnChoice, ...]:
    table = _table_by_name(schema, table_name)
    key = table.key or ""
    engine = schema.engine if schema.engine in ("sqlite", "postgres") else "sqlite"
    chosen: List[ColumnChoice] = []
    override_map = overrides or {}
    skip = set(exclude)
    for column in table.columns:
        if column.name in skip:
            continue
        if not include_column(column, key, engine):
            continue
        ref = column.references.table if column.references is not None else ""
        kind = describe(
            column.type,
            engine=engine,
            column_name=column.name,
            references_table=ref,
            nullable=column.nullable,
        )
        shows_as, label = override_map.get(column.name, (kind.widget, label_from_column(column.name)))
        chosen.append(ColumnChoice(column.name, shows_as, label))
    return tuple(chosen)


def _save_session(root: Path, session: FormSession) -> Path:
    ui_path = Path(session.scope.ui_path)
    ui_path.parent.mkdir(parents=True, exist_ok=True)
    text = write_ui(session.document).text
    ui_bytes = text.encode("utf-8")
    ui_path.write_bytes(ui_bytes)
    write_generated(session.scope, session.document, ui_bytes, OsFileSystem())
    return ui_path


def _open_existing(root: Path, stem: str) -> FormSession:
    forms = root / "forms"
    ui_path = forms / ("%s.ui" % stem)
    scope = FormScope(
        kind="project",
        ui_path=str(ui_path),
        project_root=str(root),
        generated_path=str(forms / ("ui_%s.py" % stem)),
        window_path=str(forms / ("%s_window.py" % stem)),
        module_name="forms.ui_%s" % stem,
    )
    return FormSession.open(ui_path.read_text(encoding="utf-8"), path=str(ui_path), scope=scope)


def _build_from_table(
    root: Path,
    schema: Schema,
    request: TableRequest,
    recorder: WorkflowRecorder,
) -> List[str]:
    recorder.dialog()  # Open Build a form from a table dialog
    recorder.interaction(2)  # Pick table + make option
    planned = plan_forms(request, schema)
    assert not planned.disabled_reason, planned.disabled_reason
    stems: List[str] = []
    for plan in planned.forms:
        session = open_plan(plan, schema, str(root))
        try:
            _save_session(root, session)
            stems.append(plan.stem)
        finally:
            session.dispose()
    recorder.interaction(1)  # Click Create button
    return stems


def _add_form_field(
    session: FormSession,
    class_name: str,
    object_name: str,
    label_text: str,
    extra_props: Sequence[PropertyEntry] = (),
    recorder: Optional[WorkflowRecorder] = None,
) -> object:
    layout = session.document.root.layout
    assert layout is not None
    props = [PropertyEntry("property", "sizePolicy", SizePolicyValue("Expanding", "Fixed"))]
    props.extend(extra_props)
    field_spec = NodeSpec(
        "widget",
        None,
        (("class_name", class_name), ("object_name", object_name)),
        tuple(props),
    )
    label_spec = NodeSpec(
        "widget",
        None,
        (("class_name", "QLabel"), ("object_name", object_name + "Label")),
        (PropertyEntry("property", "text", StringValue(label_text)),),
    )
    rows = [item.row for item in layout.items if isinstance(item.row, int)]
    next_row = (max(rows) + 1) if rows else 0
    if layout.class_name == "QFormLayout":
        try:
            with session.log.transaction("Add %s" % object_name) as txn:
                label_id, field_id = txn.execute(
                    InsertFormRow(layout.id, next_row, fragment=Fragment((field_spec,)))
                )
                if label_id != field_id:
                    txn.execute(SetProperty(label_id, "text", StringValue(label_text)))
            return field_id
        except Exception as exc:
            if recorder is not None:
                recorder.failed_attempt(
                    "InsertFormRow(%s) failed: %s" % (class_name, exc),
                    recovered=True,
                )
            with session.log.transaction("Add %s (pair recovery)" % object_name) as txn:
                txn.execute(
                    InsertFragment(
                        InFormRow(layout.id, next_row, "label", True),
                        Fragment((label_spec, field_spec)),
                    )
                )
                label_id = session.document.by_name(object_name + "Label")[0]
                field_id = session.document.by_name(object_name)[0]
                txn.execute(SetLabelBuddy(label_id, object_name, label_text))
            return field_id
    with session.log.transaction("Add %s" % object_name) as txn:
        txn.execute(InsertFragment(InBoxLayout(layout.id, len(layout.items)), Fragment((label_spec, field_spec))))
        field_id = session.document.by_name(object_name)[0]
    return field_id


def _add_button(session: FormSession, object_name: str, text: str) -> object:
    layout = session.document.root.layout
    assert layout is not None
    spec = NodeSpec(
        "widget",
        None,
        (("class_name", "QPushButton"), ("object_name", object_name)),
        (
            PropertyEntry("property", "text", StringValue(text)),
            PropertyEntry("property", "sizePolicy", SizePolicyValue("Fixed", "Fixed")),
        ),
    )
    rows = [item.row for item in layout.items if isinstance(item.row, int)]
    next_row = (max(rows) + 1) if rows else 0
    with session.log.transaction("Add %s" % object_name) as txn:
        if layout.class_name == "QFormLayout":
            txn.execute(InsertFragment(InFormRow(layout.id, next_row, "spanning", True), Fragment((spec,))))
        else:
            txn.execute(InsertFragment(InBoxLayout(layout.id, len(layout.items)), Fragment((spec,))))
    return session.document.by_name(object_name)[0]


def _item_spec(text: str) -> NodeSpec:
    return NodeSpec("item", None, (), (PropertyEntry("property", "text", StringValue(text)),))


def _widget_id(session: FormSession, name: str) -> object:
    found = session.document.by_name(name)
    assert found, "missing widget %s" % name
    return found[0]


def _make_tiny_png(path: Path, rgba: Tuple[int, int, int, int]) -> None:
    """Write a valid 16x16 PNG icon without third-party imaging packages."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 16, 16
    raw = bytearray()
    pixel = bytes(rgba)
    for _y in range(h):
        raw.append(0)
        raw.extend(pixel * w)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")
    path.write_bytes(png)


def _install_schema(root: Path, conn_name: str, db_path: Path, schema: Optional[Schema] = None) -> Schema:
    loaded = schema if schema is not None else read_sqlite_file(str(db_path), conn_name, read_at="2026-12-03T08:00:00Z")
    store_schema(str(root), loaded)
    install_schema_reader(str(root))
    return loaded


# ===================================================================== App A


def build_app_a(
    root: Path,
    recorder: WorkflowRecorder,
    *,
    connection: Optional[Connection] = None,
    schema_override: Optional[Schema] = None,
    apply_workarounds: bool = False,
) -> Path:
    """Build App A — Invoice and Order Management through Code Studio workflows."""
    _init_project(root, "InvoiceOps")
    db_path = root / "data" / "invoice_ops.db"
    if connection is None:
        seed_app_a_sqlite(db_path)
        conn = Connection("main_db", "Invoice DB", "sqlite", file="data/invoice_ops.db")
    else:
        conn = connection
    save_project_connections(str(root), ConnectionSet((conn,)), slug="invoice_ops")
    recorder.dialog()  # Settings -> Connections
    recorder.interaction(2)
    schema = _install_schema(root, conn.name, db_path, schema_override)

    # 1. Customer list + record form
    _build_from_table(
        root,
        schema,
        TableRequest(
            conn.name,
            "customers",
            _default_choices(schema, "customers"),
            "both",
            "",
            "customer",
            "yyyy-MM-dd",
        ),
        recorder,
    )
    # Add required validation on customer name
    sess = _open_existing(root, "customer")
    try:
        name_id = _widget_id(sess, "name")
        with sess.log.transaction("Require customer name") as txn:
            txn.execute(SetChecks(name_id, (Required("Customer name is required."),)))
            txn.execute(AddErrorLabel(name_id))
        _save_session(root, sess)
        recorder.context_switch()
        recorder.interaction(3)
    finally:
        sess.dispose()
    recorder.milestone("first_bound_record")

    # 2. Product record form (prices > $99.99)
    _build_from_table(
        root,
        schema,
        TableRequest(
            conn.name,
            "products",
            _default_choices(schema, "products"),
            "record",
            "",
            "product",
            "yyyy-MM-dd",
        ),
        recorder,
    )

    # 3. Invoice master-detail form + searchable list
    # Use QPlainTextEdit for notes (multi-line delivery notes) to exercise real desktop UX.
    invoice_choices = _default_choices(
        schema,
        "invoices",
        overrides={
            "notes": ("QPlainTextEdit", "Notes"),
            "invoice_date": ("QDateEdit", "Invoice Date"),
        },
    )
    _build_from_table(
        root,
        schema,
        TableRequest(
            conn.name,
            "invoices",
            invoice_choices,
            "both",
            "invoice_lines",
            "invoice",
            "yyyy-MM-dd",
        ),
        recorder,
    )
    recorder.milestone("first_master_detail")

    # Customize invoice form: calculated line_total, subtotal/discount/tax/grand_total,
    # today() default on invoice_date, required checks, multi-window New Customer button,
    # and Print Summary handwritten extension button.
    sess = _open_existing(root, "invoice")
    try:
        # Add calculated line_total column to invoice_linesView
        lines_pairs = lines_on(sess.document)
        assert lines_pairs, "expected lines grid on invoice form"
        view_name, rows = lines_pairs[0]
        view_id = _widget_id(sess, view_name)
        updated_cols = []
        for col in rows.columns:
            if isinstance(col, DataColumn) and col.column == "qty":
                updated_cols.append(DataColumn(col.column, col.header, col.kind, col.lookup, "1", col.read_only))
            elif isinstance(col, DataColumn) and col.column == "unit_price":
                updated_cols.append(DataColumn(col.column, "Unit Price", "money", col.lookup, "0", col.read_only))
            else:
                updated_cols.append(col)
        updated_cols.append(CalcColumn("line_total", "qty * unit_price", "Line Total", "money"))
        updated_rows = Rows(rows.table, rows.link, rows.key, tuple(updated_cols), rows.order, rows.position)
        set_lines(sess, view_id, updated_rows)
        recorder.dialog()  # LinesSheet edit
        recorder.interaction(4)

        # Add calculated summary display labels: subtotal, discount, tax, grand total
        sub_id = _add_form_field(sess, "QLabel", "subtotalDisplay", "Subtotal:", recorder=recorder)
        disc_id = _add_form_field(sess, "QLabel", "discountDisplay", "Discount:", recorder=recorder)
        tax_id = _add_form_field(sess, "QLabel", "taxDisplay", "Tax:", recorder=recorder)
        grand_id = _add_form_field(sess, "QLabel", "grandTotalDisplay", "Grand Total:", recorder=recorder)
        new_cust_btn = _add_button(sess, "newCustomerButton", "New Customer...")
        print_btn = _add_button(sess, "printSummaryButton", "Print Summary")
        inv_no_id = _widget_id(sess, "invoice_no")
        inv_date_id = _widget_id(sess, "invoice_date")
        total_id = _widget_id(sess, "total")
        recorder.context_switch(2)
        recorder.interaction(10, repetitive=True)

        with sess.log.transaction("Configure invoice rules, checks, and navigation") as txn:
            txn.execute(SetLogic(sub_id, "cbcsValue", "sum(%s.line_total)" % view_name))
            txn.execute(SetLogic(sub_id, "cbcsFormat", "money"))
            txn.execute(SetLogic(disc_id, "cbcsValue", "subtotalDisplay * (discount_pct / 100)"))
            txn.execute(SetLogic(disc_id, "cbcsFormat", "money"))
            txn.execute(SetLogic(tax_id, "cbcsValue", "(subtotalDisplay - discountDisplay) * (tax_rate / 100)"))
            txn.execute(SetLogic(tax_id, "cbcsFormat", "money"))
            txn.execute(SetLogic(grand_id, "cbcsValue", "(subtotalDisplay - discountDisplay) + taxDisplay"))
            txn.execute(SetLogic(grand_id, "cbcsFormat", "money"))
            txn.execute(SetLogic(inv_date_id, "cbcsDefault", "today()"))
            txn.execute(SetChecks(inv_no_id, (Required("Invoice number is required."),)))
            txn.execute(AddErrorLabel(inv_no_id))
            txn.execute(
                SetEventSteps(
                    "newCustomerButton",
                    "clicked",
                    (
                        EventStep(
                            "openForm",
                            raw=Step("openForm", fields=(("form", "customer"), ("mode", "window"), ("then", "refreshLookups"))),
                        ),
                    ),
                    caption="Open customer form",
                )
            )
            txn.execute(
                SetEventSteps(
                    "printSummaryButton",
                    "clicked",
                    (EventStep("call", target="Invoice", method="print_summary", raw=Step("call", fields=(("method", "print_summary"),))),),
                    caption="Print invoice summary",
                )
            )
            # Connect before_save hook to sync grand total into stored total column
            cur_data = read_data(sess.document.root.prop("cbcsData").value.text).value  # type: ignore[union-attr]
            from dataclasses import replace as _replace
            from app.features.form_builder.engine.data.source import Hooks, write_data

            hooks = _replace(cur_data.hooks or Hooks(), before_save="sync_total_before_save")
            txn.execute(SetLogic(sess.document.root.id, "cbcsData", write_data(_replace(cur_data, hooks=hooks))))
        _save_session(root, sess)
        recorder.interaction(8)
    finally:
        sess.dispose()

    # Handwritten extension in invoice_window.py (sync calculated total + printable summary)
    window_py = root / "forms" / "invoice_window.py"
    window_text = window_py.read_text(encoding="utf-8")
    extension = '''
    def sync_total_before_save(self):
        """Sync calculated grand total into the persisted total field."""
        text = self.ui.grandTotalDisplay.text().replace("$", "").replace(",", "").strip()
        if text:
            try:
                self.ui.total.setValue(float(text))
            except ValueError:
                pass
        return True

    def print_summary(self):
        """Build a plain-text printable invoice report."""
        lines = [
            "INVOICE %s" % self.ui.invoice_no.text(),
            "Customer: %s" % self.ui.customer_id.currentText(),
            "Date: %s" % self.ui.invoice_date.date().toString("yyyy-MM-dd"),
            "Subtotal: %s | Discount: %s | Tax: %s | Total: %s"
            % (
                self.ui.subtotalDisplay.text(),
                self.ui.discountDisplay.text(),
                self.ui.taxDisplay.text(),
                self.ui.grandTotalDisplay.text(),
            ),
        ]
        self.last_printed_summary = "\\n".join(lines)
        return self.last_printed_summary
'''
    window_py.write_text(window_text.rstrip() + "\n" + extension, encoding="utf-8")
    recorder.context_switch()
    recorder.interaction(2)

    (root / "main.py").write_text(
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from forms.invoice_list_window import InvoiceListWindow\n\n"
        "def main():\n"
        "    app = QApplication.instance() or QApplication(sys.argv)\n"
        "    win = InvoiceListWindow()\n"
        "    win.show()\n"
        "    return app.exec()\n\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    recorder.milestone("packaged_ready")
    return root


# ===================================================================== App B


def build_app_b(
    root: Path,
    recorder: WorkflowRecorder,
    *,
    connection: Optional[Connection] = None,
    schema_override: Optional[Schema] = None,
) -> Path:
    """Build App B — Inventory Management through Code Studio workflows."""
    _init_project(root, "InventoryOps")
    db_path = root / "data" / "inventory_ops.db"
    if connection is None:
        seed_app_b_sqlite(db_path)
        conn = Connection("inv_db", "Inventory DB", "sqlite", file="data/inventory_ops.db")
    else:
        conn = connection
    save_project_connections(str(root), ConnectionSet((conn,)), slug="inventory_ops")
    recorder.dialog()
    recorder.interaction(2)
    schema = _install_schema(root, conn.name, db_path, schema_override)

    # 1. Category form
    _build_from_table(
        root,
        schema,
        TableRequest(conn.name, "categories", _default_choices(schema, "categories"), "record", "", "category", "yyyy-MM-dd"),
        recorder,
    )
    recorder.milestone("first_bound_record")

    # 2. Product master-detail (with stock_movements child history) + searchable list
    product_choices = _default_choices(
        schema,
        "products",
        overrides={"notes": ("QPlainTextEdit", "Notes")},
    )
    _build_from_table(
        root,
        schema,
        TableRequest(conn.name, "products", product_choices, "both", "stock_movements", "product", "yyyy-MM-dd"),
        recorder,
    )
    recorder.milestone("first_master_detail")

    # Add Category lookup filter combo on product_list.ui
    list_sess = _open_existing(root, "product_list")
    try:
        layout = list_sess.document.root.layout
        assert layout is not None
        cat_filter = NodeSpec(
            "widget",
            None,
            (("class_name", "QComboBox"), ("object_name", "categoryFilter")),
            (PropertyEntry("property", "sizePolicy", SizePolicyValue("Expanding", "Fixed")),),
        )
        with list_sess.log.transaction("Add category filter") as txn:
            txn.execute(InsertFragment(InBoxLayout(layout.id, 1), Fragment((cat_filter,))))
            filter_id = _widget_id(list_sess, "categoryFilter")
            from app.features.form_builder.engine.data.source import write_lookup

            txn.execute(
                SetLogic(
                    filter_id,
                    "cbcsLookup",
                    write_lookup(Lookup("categories", "id", "name", "name", (), blank="All categories")),
                )
            )
        src = list_source(list_sess.document)
        assert src is not None
        set_filters(list_sess, src, (ListFilter("categoryFilter", "category_id"),))
        _save_session(root, list_sess)
        recorder.context_switch()
        recorder.interaction(4)
    finally:
        list_sess.dispose()

    # Configure product.ui: calculated stock_value, non-negative validation, Receive/Adjust actions
    sess = _open_existing(root, "product")
    try:
        val_id = _add_form_field(sess, "QLabel", "stockValueDisplay", "Stock Value:", recorder=recorder)
        adj_qty_id = _add_form_field(
            sess,
            "QSpinBox",
            "adjustQtySpin",
            "Receive / Adjust Qty:",
            (
                PropertyEntry("property", "minimum", NumberValue(-100000)),
                PropertyEntry("property", "maximum", NumberValue(100000)),
            ),
            recorder=recorder,
        )
        apply_btn = _add_button(sess, "applyMovementButton", "Post Stock Movement")
        on_hand_id = _widget_id(sess, "on_hand")
        sku_id = _widget_id(sess, "sku")
        name_id = _widget_id(sess, "name")
        with sess.log.transaction("Configure inventory rules and movement action") as txn:
            txn.execute(SetLogic(val_id, "cbcsValue", "on_hand * unit_cost"))
            txn.execute(SetLogic(val_id, "cbcsFormat", "money"))
            txn.execute(SetChecks(sku_id, (Required("SKU is required."),)))
            txn.execute(AddErrorLabel(sku_id))
            txn.execute(SetChecks(name_id, (Required("Product name is required."),)))
            txn.execute(AddErrorLabel(name_id))
            txn.execute(
                SetChecks(
                    on_hand_id,
                    (Range(Bound(0), None, "On-hand quantity cannot be negative."),),
                )
            )
            txn.execute(AddErrorLabel(on_hand_id))
            txn.execute(
                SetEventSteps(
                    "applyMovementButton",
                    "clicked",
                    (
                        EventStep(
                            "call",
                            target="Product",
                            method="post_stock_movement",
                            raw=Step("call", fields=(("method", "post_stock_movement"),)),
                        ),
                    ),
                    caption="Post stock movement",
                )
            )
        _save_session(root, sess)
        recorder.interaction(8)
    finally:
        sess.dispose()

    # Handwritten transactional receiving/adjustment method in product_window.py
    window_py = root / "forms" / "product_window.py"
    window_py.write_text(
        window_py.read_text(encoding="utf-8").rstrip()
        + '''

    def post_stock_movement(self, movement_type="ADJUST", reference_no="ADJ", notes=""):
        """Atomically insert a stock_movements row and update products.on_hand."""
        import datetime
        import cbcs_connections

        delta = int(self.ui.adjustQtySpin.value())
        if delta == 0:
            self.last_movement_error = "Quantity adjustment cannot be zero."
            return False
        if movement_type == "RECEIVE" and delta < 0:
            self.last_movement_error = "Receiving quantity must be positive."
            return False
        key = getattr(self.ui, "_cbcs_key", None)
        if key is None:
            self.last_movement_error = "Save the product first."
            return False
        new_on_hand = int(self.ui.on_hand.value()) + delta
        if new_on_hand < 0:
            self.last_movement_error = "Insufficient stock for adjustment."
            return False
        conn_name = %r
        engine = cbcs_connections.dialect(conn_name)
        ph = "%%s" if engine == "postgres" else "?"
        stamp = datetime.datetime.now().replace(microsecond=0)
        if engine != "postgres":
            stamp = stamp.isoformat(sep=" ")
        try:
            with cbcs_connections.work(conn_name) as conn:
                cur = conn.cursor()
                cur.execute(
                    'INSERT INTO "stock_movements" ("product_id", "moved_at", "movement_type", "qty_delta", "reference_no", "notes") '
                    'VALUES (' + ", ".join([ph] * 6) + ')',
                    (key, stamp, movement_type, delta, reference_no, notes),
                )
                cur.execute(
                    'UPDATE "products" SET "on_hand" = ' + ph + ' WHERE "id" = ' + ph,
                    (new_on_hand, key),
                )
        except Exception as exc:
            self.last_movement_error = str(exc)
            return False
        self.last_movement_error = ""
        self.ui.adjustQtySpin.setValue(0)
        self.ui.cbcs_reload()
        return True
''' % conn.name,
        encoding="utf-8",
    )
    recorder.context_switch()
    recorder.interaction(2)
    (root / "main.py").write_text(
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from forms.product_list_window import ProductListWindow\n\n"
        "def main():\n"
        "    app = QApplication.instance() or QApplication(sys.argv)\n"
        "    win = ProductListWindow()\n"
        "    win.show()\n"
        "    return app.exec()\n\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    recorder.milestone("packaged_ready")
    return root


# ===================================================================== App C


def build_app_c(
    root: Path,
    recorder: WorkflowRecorder,
    *,
    connection: Optional[Connection] = None,
    schema_override: Optional[Schema] = None,
) -> Path:
    """Build App C — Manufacturing Work Orders through Code Studio workflows."""
    _init_project(root, "WorkOrderOps")
    db_path = root / "data" / "work_order_ops.db"
    if connection is None:
        seed_app_c_sqlite(db_path)
        conn = Connection("mfg_db", "Manufacturing DB", "sqlite", file="data/work_order_ops.db")
    else:
        conn = connection
    save_project_connections(str(root), ConnectionSet((conn,)), slug="work_order_ops")
    recorder.dialog()
    recorder.interaction(2)
    schema = _install_schema(root, conn.name, db_path, schema_override)

    # 1. Product and Material reference forms
    _build_from_table(
        root,
        schema,
        TableRequest(conn.name, "products", _default_choices(schema, "products"), "record", "", "product", "yyyy-MM-dd"),
        recorder,
    )
    _build_from_table(
        root,
        schema,
        TableRequest(conn.name, "materials", _default_choices(schema, "materials"), "record", "", "material", "yyyy-MM-dd"),
        recorder,
    )
    recorder.milestone("first_bound_record")

    # 2. Work order master-detail (header + work_order_materials) + list
    wo_choices = _default_choices(
        schema,
        "work_orders",
        overrides={
            "status": ("QComboBox", "Status"),
            "notes": ("QPlainTextEdit", "Notes"),
            "scheduled_date": ("QDateEdit", "Scheduled Date"),
        },
    )
    _build_from_table(
        root,
        schema,
        TableRequest(conn.name, "work_orders", wo_choices, "both", "work_order_materials", "work_order", "yyyy-MM-dd"),
        recorder,
    )
    recorder.milestone("first_master_detail")

    # Add status filter + product lookup filter on work_order_list.ui
    list_sess = _open_existing(root, "work_order_list")
    try:
        layout = list_sess.document.root.layout
        assert layout is not None
        status_filter = NodeSpec(
            "widget",
            None,
            (("class_name", "QComboBox"), ("object_name", "statusFilter")),
            (PropertyEntry("property", "sizePolicy", SizePolicyValue("Expanding", "Fixed")),),
        )
        prod_filter = NodeSpec(
            "widget",
            None,
            (("class_name", "QComboBox"), ("object_name", "productFilter")),
            (PropertyEntry("property", "sizePolicy", SizePolicyValue("Expanding", "Fixed")),),
        )
        with list_sess.log.transaction("Add list filters") as txn:
            txn.execute(InsertFragment(InBoxLayout(layout.id, 1), Fragment((status_filter, prod_filter))))
            sf_id = _widget_id(list_sess, "statusFilter")
            pf_id = _widget_id(list_sess, "productFilter")
            txn.execute(
                SetItems(
                    sf_id,
                    (
                        _item_spec(""),
                        _item_spec("Draft"),
                        _item_spec("Released"),
                        _item_spec("In Progress"),
                        _item_spec("Completed"),
                    ),
                )
            )
            from app.features.form_builder.engine.data.source import write_lookup

            txn.execute(
                SetLogic(
                    pf_id,
                    "cbcsLookup",
                    write_lookup(Lookup("products", "id", "title", "title", (), blank="All products")),
                )
            )
        src = list_source(list_sess.document)
        assert src is not None
        set_filters(
            list_sess,
            src,
            (ListFilter("statusFilter", "status"), ListFilter("productFilter", "product_id")),
        )
        _save_session(root, list_sess)
        recorder.context_switch()
        recorder.interaction(5)
    finally:
        list_sess.dispose()

    # Configure work_order.ui: status items, conditional read-only/enabled rules,
    # line_cost calc column, total_cost display, BOM explode action, multi-window nav.
    sess = _open_existing(root, "work_order")
    try:
        lines_pairs = lines_on(sess.document)
        assert lines_pairs
        view_name, rows = lines_pairs[0]
        view_id = _widget_id(sess, view_name)
        updated_cols = list(rows.columns) + [
            CalcColumn("remaining_qty", "required_qty - issued_qty", "Remaining", "number:3"),
            CalcColumn("line_cost", "required_qty * unit_cost", "Material Cost", "money"),
        ]
        set_lines(
            sess,
            view_id,
            Rows(rows.table, rows.link, rows.key, tuple(updated_cols), rows.order, rows.position),
        )
        recorder.dialog()
        recorder.interaction(4)

        cost_id = _add_form_field(sess, "QLabel", "totalMaterialCostDisplay", "Total Material Cost:", recorder=recorder)
        gen_bom_btn = _add_button(sess, "generateBomButton", "Generate BOM Materials")
        open_mat_btn = _add_button(sess, "openMaterialButton", "Manage Materials...")
        status_id = _widget_id(sess, "status")
        qty_id = _widget_id(sess, "order_qty")
        wo_num_id = _widget_id(sess, "wo_number")
        sched_id = _widget_id(sess, "scheduled_date")
        with sess.log.transaction("Configure work order status rules and actions") as txn:
            txn.execute(
                SetItems(
                    status_id,
                    (
                        _item_spec("Draft"),
                        _item_spec("Released"),
                        _item_spec("In Progress"),
                        _item_spec("Completed"),
                        _item_spec("Cancelled"),
                    ),
                )
            )
            txn.execute(SetLogic(status_id, "cbcsDefault", '"Draft"'))
            txn.execute(SetLogic(sched_id, "cbcsDefault", "today()"))
            txn.execute(SetLogic(cost_id, "cbcsValue", "sum(%s.line_cost)" % view_name))
            txn.execute(SetLogic(cost_id, "cbcsFormat", "money"))
            txn.execute(SetLogic(qty_id, "cbcsReadOnlyWhen", 'status == "Completed" or status == "Cancelled"'))
            txn.execute(SetLogic(gen_bom_btn, "cbcsEnabledWhen", 'status == "Draft" and not form.isNew'))
            txn.execute(SetChecks(wo_num_id, (Required("Work order number is required."),)))
            txn.execute(AddErrorLabel(wo_num_id))
            txn.execute(SetChecks(qty_id, (Range(Bound(1), None, "Order quantity must be at least 1."),)))
            txn.execute(AddErrorLabel(qty_id))
            txn.execute(
                SetEventSteps(
                    "generateBomButton",
                    "clicked",
                    (EventStep("call", target="WorkOrder", method="generate_bom_materials", raw=Step("call", fields=(("method", "generate_bom_materials"),))),),
                    caption="Generate BOM materials",
                )
            )
            txn.execute(
                SetEventSteps(
                    "openMaterialButton",
                    "clicked",
                    (
                        EventStep(
                            "openForm",
                            raw=Step("openForm", fields=(("form", "material"), ("mode", "window"), ("then", "refreshLookups"))),
                        ),
                    ),
                    caption="Open material form",
                )
            )
        _save_session(root, sess)
        recorder.interaction(9)
    finally:
        sess.dispose()

    # Handwritten multi-record transactional BOM expansion + material issuance in work_order_window.py
    window_py = root / "forms" / "work_order_window.py"
    window_py.write_text(
        window_py.read_text(encoding="utf-8").rstrip()
        + '''

    def generate_bom_materials(self, *, fail_midway=False):
        """Explode product BOM into work_order_materials inside one transaction."""
        from decimal import Decimal
        import cbcs_connections

        wo_id = getattr(self.ui, "_cbcs_key", None)
        product_id = self.ui.product_id.currentData()
        order_qty = int(self.ui.order_qty.value())
        if wo_id is None or product_id is None or order_qty <= 0:
            self.last_bom_error = "Save the work order with a valid product and quantity first."
            return False
        conn_name = %r
        engine = cbcs_connections.dialect(conn_name)
        ph = "%%s" if engine == "postgres" else "?"
        try:
            with cbcs_connections.work(conn_name) as conn:
                cur = conn.cursor()
                cur.execute(
                    'SELECT b."material_id", b."qty_per_unit", m."unit_cost" '
                    'FROM "bom_items" b JOIN "materials" m ON m."id" = b."material_id" '
                    'WHERE b."product_id" = ' + ph + ' ORDER BY b."id"',
                    (product_id,),
                )
                bom = cur.fetchall()
                cur.execute('DELETE FROM "work_order_materials" WHERE "work_order_id" = ' + ph, (wo_id,))
                for idx, (mat_id, qty_per, cost) in enumerate(bom):
                    req = Decimal(str(qty_per)) * Decimal(order_qty)
                    unit = Decimal(str(cost))
                    req_val = req if engine == "postgres" else str(req)
                    zero_val = Decimal("0") if engine == "postgres" else "0"
                    cost_val = unit if engine == "postgres" else str(unit)
                    cur.execute(
                        'INSERT INTO "work_order_materials" '
                        '("work_order_id", "material_id", "required_qty", "issued_qty", "unit_cost") '
                        'VALUES (' + ", ".join([ph] * 5) + ')',
                        (wo_id, mat_id, req_val, zero_val, cost_val),
                    )
                    if fail_midway and idx == 0:
                        raise RuntimeError("Simulated mid-transaction failure during BOM explosion")
        except Exception as exc:
            self.last_bom_error = str(exc)
            return False
        self.last_bom_error = ""
        self.ui.cbcs_reload()
        return True
''' % conn.name,
        encoding="utf-8",
    )
    recorder.context_switch()
    recorder.interaction(2)
    (root / "main.py").write_text(
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from forms.work_order_list_window import WorkOrderListWindow\n\n"
        "def main():\n"
        "    app = QApplication.instance() or QApplication(sys.argv)\n"
        "    win = WorkOrderListWindow()\n"
        "    win.show()\n"
        "    return app.exec()\n\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    recorder.milestone("packaged_ready")
    return root


# ===================================================================== App D


def build_app_d(root: Path, recorder: WorkflowRecorder) -> Path:
    """Build App D — Advanced Desktop UI through Code Studio workflows.

    Exercises nested layouts, QSplitter, QTabWidget, menus, toolbars, actions
    with shortcuts, promoted custom widget, .qrc resources & icons, secondary
    QDialog, tab order & buddies, QTextEdit rich text, QListWidget/QTableWidget
    items, handwritten Python integration, and repeated edit/codegen cycles.
    """
    _init_project(root, "DesktopWorkbenchApp")
    # 1. Write custom promoted widget module in project
    (root / "widgets").mkdir(parents=True, exist_ok=True)
    (root / "widgets" / "__init__.py").write_text("", encoding="utf-8")
    (root / "widgets" / "status_meter.py").write_text(
        "from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QWidget\n\n"
        "class StatusMeter(QWidget):\n"
        "    def __init__(self, parent=None):\n"
        "        super().__init__(parent)\n"
        "        self._layout = QHBoxLayout(self)\n"
        "        self._layout.setContentsMargins(0, 0, 0, 0)\n"
        "        self._label = QLabel('Ready', self)\n"
        "        self._bar = QProgressBar(self)\n"
        "        self._bar.setRange(0, 100)\n"
        "        self._bar.setValue(42)\n"
        "        self._layout.addWidget(self._label)\n"
        "        self._layout.addWidget(self._bar, 1)\n\n"
        "    def set_progress(self, pct, text=''):\n"
        "        self._bar.setValue(int(pct))\n"
        "        if text:\n"
        "            self._label.setText(text)\n\n"
        "    def value(self):\n"
        "        return self._bar.value()\n",
        encoding="utf-8",
    )

    # Create icon source PNGs outside resources/ to adopt via Code Studio picture_adopt
    src_icons = root / "_icon_sources"
    run_png = src_icons / "run_icon.png"
    settings_png = src_icons / "settings_icon.png"
    _make_tiny_png(run_png, (34, 139, 34, 255))
    _make_tiny_png(settings_png, (40, 100, 210, 255))

    # 2. Secondary QDialog (settings_dialog.ui)
    dlg_res = create_form(str(root), "settings_dialog", OsFileSystem(), template="dialog_ok_cancel")
    assert not dlg_res.refused, dlg_res.refused
    recorder.dialog()
    recorder.interaction(2)
    dlg_sess = _open_existing(root, "settings_dialog")
    try:
        layout = dlg_sess.document.root.layout
        assert layout is not None
        host_field = NodeSpec(
            "widget",
            None,
            (("class_name", "QLineEdit"), ("object_name", "serverHostEdit")),
            (PropertyEntry("property", "text", StringValue("shop-server.local")),),
        )
        host_label = NodeSpec(
            "widget",
            None,
            (("class_name", "QLabel"), ("object_name", "serverHostLabel")),
            (PropertyEntry("property", "text", StringValue("Server &Host:")),),
        )
        auto_check = NodeSpec(
            "widget",
            None,
            (("class_name", "QCheckBox"), ("object_name", "autoRefreshCheck")),
            (
                PropertyEntry("property", "text", StringValue("Auto-refresh every 30s")),
                PropertyEntry("property", "checked", BoolValue(True)),
            ),
        )
        with dlg_sess.log.transaction("Build settings dialog fields") as txn:
            txn.execute(InsertFragment(InBoxLayout(layout.id, 0), Fragment((host_label, host_field, auto_check))))
            txn.execute(SetLabelBuddy(_widget_id(dlg_sess, "serverHostLabel"), "serverHostEdit", "Server Host"))
            txn.execute(ChangeTabOrder(("serverHostEdit", "autoRefreshCheck")))
        _save_session(root, dlg_sess)
        recorder.interaction(5)
    finally:
        dlg_sess.dispose()

    # 3. Main window (workbench.ui) with menus, toolbar, statusbar, splitter, tabs,
    # custom promoted widget, resources/icons, rich text, item widgets, shortcuts
    main_res = create_form(str(root), "workbench", OsFileSystem(), template="main_window")
    assert not main_res.refused, main_res.refused
    recorder.dialog()
    recorder.interaction(2)
    recorder.milestone("first_window")

    sess = _open_existing(root, "workbench")
    try:
        # Adopt PNG icons into project .qrc via Code Studio resource workflow
        pic_plan = plan_add(sess.document, sess.scope.ui_path, str(root), [str(run_png), str(settings_png)])
        with sess.log.transaction(pic_plan.label) as txn:
            for cmd in pic_plan.commands:
                txn.execute(cmd)
        run_res = pic_plan.outcome.resource_paths[0]
        settings_res = pic_plan.outcome.resource_paths[1]
        recorder.dialog()
        recorder.interaction(3)

        # Ensure menubar, toolbar, statusbar exist and add menus/actions/shortcuts
        menubar_ids = sess.document.by_name("menubar")
        if menubar_ids:
            menubar_id = menubar_ids[0]
        else:
            with sess.log.transaction("Add menubar") as txn:
                menubar_id = txn.execute(AddMainWindowPart("menubar"))
        with sess.log.transaction("Add toolbar and menus") as txn:
            toolbar_id = txn.execute(AddMainWindowPart("toolbar", "Top"))
            file_menu_id = txn.execute(AddMenu(menubar_id, 0, "&File"))
            tools_menu_id = txn.execute(AddMenu(menubar_id, 1, "&Tools"))
            run_act_id = txn.execute(AddEntry(file_menu_id, 0, "&Run Job", where="File menu"))
            txn.execute(AddSeparator(file_menu_id, 1))
            prefs_act_id = txn.execute(AddEntry(tools_menu_id, 0, "&Preferences...", where="Tools menu"))
            run_name = sess.document.node(run_act_id).field("name")  # type: ignore[union-attr]
            prefs_name = sess.document.node(prefs_act_id).field("name")  # type: ignore[union-attr]
            txn.execute(SetProperty(run_act_id, "shortcut", StringValue("F5")))
            txn.execute(SetProperty(run_act_id, "icon", IconSetValue(normaloff=ResourcePixmap(run_res))))
            txn.execute(SetProperty(prefs_act_id, "shortcut", StringValue("Ctrl+,")))
            txn.execute(SetProperty(prefs_act_id, "icon", IconSetValue(normaloff=ResourcePixmap(settings_res))))
            txn.execute(AddEntry(toolbar_id, 0, action=str(run_name), where="toolBar"))
            txn.execute(AddEntry(toolbar_id, 1, action=str(prefs_name), where="toolBar"))
            # Status bar configuration
            sb_ids = sess.document.by_name("statusbar")
            if sb_ids:
                txn.execute(SetProperty(sb_ids[0], "sizeGripEnabled", BoolValue(True)))
        recorder.interaction(9)

        # Build nested layout inside centralwidget: vertical splitter -> top tabs + bottom meter/notes
        central_id = _widget_id(sess, "centralwidget")
        central_node = sess.document.node(central_id)
        assert isinstance(central_node, WidgetNode)
        central_layout = central_node.layout
        if central_layout is None:
            vbox = NodeSpec("layout", None, (("class_name", "QVBoxLayout"), ("object_name", "centralLayout")))
            with sess.log.transaction("Add central layout") as txn:
                from app.features.form_builder.engine.commands.placement import AsLayoutOf

                txn.execute(InsertFragment(AsLayoutOf(central_id), Fragment((vbox,))))
            central_layout = sess.document.node(central_id).layout  # type: ignore[union-attr]
        assert central_layout is not None

        # Nested splitter with QTabWidget + custom StatusMeter placeholder + QTextEdit
        tab_widget = NodeSpec(
            "widget",
            None,
            (("class_name", "QTabWidget"), ("object_name", "mainTabs")),
            (PropertyEntry("property", "sizePolicy", SizePolicyValue("Expanding", "Expanding")),),
        )
        meter_placeholder = NodeSpec(
            "widget",
            None,
            (("class_name", "QWidget"), ("object_name", "jobMeter")),
            (PropertyEntry("property", "minimumHeight", NumberValue(32)),),
        )
        splitter = NodeSpec(
            "widget",
            None,
            (("class_name", "QSplitter"), ("object_name", "mainSplitter")),
            (PropertyEntry("property", "orientation", EnumValue("Qt::Vertical")),),
            (),
            (("children", (tab_widget, meter_placeholder)),),
        )
        with sess.log.transaction("Add splitter, tabs, and custom meter") as txn:
            txn.execute(InsertFragment(InBoxLayout(central_layout.id, 0), Fragment((splitter,))))
            tabs_id = _widget_id(sess, "mainTabs")
            page1_id = txn.execute(InsertPage(tabs_id, 0))
            page2_id = txn.execute(InsertPage(tabs_id, 1))
            txn.execute(SetProperty(page1_id, "title", StringValue("Queue"), kind="attribute"))
            txn.execute(SetProperty(page2_id, "title", StringValue("Notes"), kind="attribute"))
            q_layout = sess.document.node(page1_id).layout  # type: ignore[union-attr]
            n_layout = sess.document.node(page2_id).layout  # type: ignore[union-attr]
            assert q_layout is not None and n_layout is not None
            job_list = NodeSpec("widget", None, (("class_name", "QListWidget"), ("object_name", "jobList")))
            run_btn = NodeSpec(
                "widget",
                None,
                (("class_name", "QPushButton"), ("object_name", "runJobButton")),
                (
                    PropertyEntry("property", "text", StringValue("Run Selected")),
                    PropertyEntry("property", "icon", IconSetValue(normaloff=ResourcePixmap(run_res))),
                ),
            )
            notes_edit = NodeSpec(
                "widget",
                None,
                (("class_name", "QTextEdit"), ("object_name", "richNotesEdit")),
                (PropertyEntry("property", "html", StringValue("<b>Shift Notes:</b> Check hydraulic pressure.")),),
            )
            txn.execute(InsertFragment(InBoxLayout(q_layout.id, 0), Fragment((job_list, run_btn))))
            txn.execute(InsertFragment(InBoxLayout(n_layout.id, 0), Fragment((notes_edit,))))
            txn.execute(
                SetItems(
                    _widget_id(sess, "jobList"),
                    (
                        _item_spec("Batch #101 - Cut List"),
                        _item_spec("Batch #102 - Weld Frame"),
                    ),
                )
            )
            # Promote jobMeter to widgets.status_meter.StatusMeter
            meter_id = _widget_id(sess, "jobMeter")
            txn.execute(UseOwnClass((meter_id,), "StatusMeter", "widgets.status_meter", "QWidget", names=("jobMeter",)))
            # Wire actions and button events
            txn.execute(
                SetEventSteps(
                    str(prefs_name),
                    "triggered",
                    (EventStep("openForm", raw=Step("openForm", fields=(("form", "settings_dialog"), ("mode", "dialog")))),),
                    caption="Open settings dialog",
                )
            )
            txn.execute(
                SetEventSteps(
                    "runJobButton",
                    "clicked",
                    (EventStep("call", target="Workbench", method="run_selected_job", raw=Step("call", fields=(("method", "run_selected_job"),))),),
                    caption="Run selected job",
                )
            )
            txn.execute(
                SetEventSteps(
                    str(run_name),
                    "triggered",
                    (EventStep("call", target="Workbench", method="run_selected_job", raw=Step("call", fields=(("method", "run_selected_job"),))),),
                    caption="Run job action",
                )
            )
            txn.execute(ChangeTabOrder(("jobList", "runJobButton", "richNotesEdit")))
        recorder.interaction(14)

        # Save cycle 1
        _save_session(root, sess)
        # Repeated design -> edit -> save cycle (confirming handwritten preservation + deterministic codegen)
        with sess.log.transaction("Update window title") as txn:
            txn.execute(SetProperty(sess.document.root.id, "windowTitle", StringValue("Shop Floor Workbench")))
        _save_session(root, sess)
        recorder.interaction(2)
    finally:
        sess.dispose()

    # Remove temporary source icons folder so project stays clean (icons live in resources/)
    for f in src_icons.glob("*"):
        f.unlink()
    src_icons.rmdir()

    # Handwritten Python integration in workbench_window.py
    window_py = root / "forms" / "workbench_window.py"
    win_src = window_py.read_text(encoding="utf-8")
    win_src = win_src.replace(
        "self.ui.setupUi(self)\n",
        'self.ui.setupUi(self)\n        self.statusBar().showMessage("Workbench ready")\n',
        1,
    )
    window_py.write_text(
        win_src.rstrip()
        + '''

    def run_selected_job(self):
        """Advance custom StatusMeter and update status bar for selected queue job."""
        item = self.ui.jobList.currentItem()
        label = item.text() if item is not None else "Default Batch"
        self.ui.jobMeter.set_progress(100, "Completed: %s" % label)
        self.statusBar().showMessage("Completed %s" % label)
        self.last_run_job = label
        return label
''',
        encoding="utf-8",
    )
    recorder.context_switch()
    recorder.interaction(2)

    # Re-save workbench.ui AFTER handwritten edit to verify handwritten code is never clobbered
    save_form_now(str(root), str(root / "forms" / "workbench.ui"))
    (root / "main.py").write_text(
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from forms.workbench_window import WorkbenchWindow\n\n"
        "def main():\n"
        "    app = QApplication.instance() or QApplication(sys.argv)\n"
        "    win = WorkbenchWindow()\n"
        "    win.show()\n"
        "    return app.exec()\n\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    recorder.milestone("packaged_ready")
    return root
