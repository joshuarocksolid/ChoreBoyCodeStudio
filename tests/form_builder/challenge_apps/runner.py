# pyright: reportMissingImports=false, reportAttributeAccessIssue=false
"""Standalone execution and behavioral verification for Challenge Apps A, B, C, D.

Loads each generated application as an isolated standalone Python project
(verifying that generated files import zero modules from Code Studio),
exercises every real-world user workflow, records pass/fail check evidence,
and optionally saves screenshots of the running generated windows.
"""

from __future__ import annotations

import datetime
import importlib
import sqlite3
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional, Tuple

from app.features.form_builder.engine.project.packaging import inspect_forms
from app.features.form_builder.qtside.preview.child.modules import release_resources
from app.qt.QtCore import QDate, Qt
from app.qt.QtWidgets import QAbstractItemView, QApplication, QMessageBox, QWidget

from tests.form_builder.challenge_apps.metrics import WorkflowRecorder


@contextmanager
def isolated_app_imports(project_root: Path) -> Iterator[None]:
    """Import a generated project standalone without leaking modules between apps."""
    root_str = str(project_root.resolve())
    saved_path = list(sys.path)
    saved_modules = {}
    prefixes = ("forms", "widgets", "cbcs_connections", "resources_rc", "connection_setup")
    for mod_name in list(sys.modules):
        if mod_name in prefixes or any(mod_name.startswith(p + ".") for p in prefixes):
            saved_modules[mod_name] = sys.modules.pop(mod_name)
    sys.path.insert(0, root_str)
    importlib.invalidate_caches()
    try:
        yield
    finally:
        cbcs = sys.modules.get("cbcs_connections")
        if cbcs is not None and hasattr(cbcs, "close_all"):
            try:
                cbcs.close_all()
            except Exception:
                pass
        for mod_name in list(sys.modules):
            if mod_name in prefixes or any(mod_name.startswith(p + ".") for p in prefixes):
                # A dropped *_rc module must unregister first, or Qt keeps reading its freed bytes.
                release_resources(sys.modules.pop(mod_name, None))
        sys.modules.update(saved_modules)
        sys.path[:] = saved_path
        importlib.invalidate_caches()


def _pump(qapp: QApplication, rounds: int = 4) -> None:
    for _ in range(rounds):
        qapp.processEvents()


def _snap(widget: QWidget, qapp: QApplication, shot_dir: Optional[Path], filename: str, recorder: WorkflowRecorder) -> None:
    if shot_dir is None:
        return
    shot_dir.mkdir(parents=True, exist_ok=True)
    widget.resize(max(widget.width(), 780), max(widget.height(), 520))
    widget.show()
    _pump(qapp, 6)
    dest = shot_dir / filename
    widget.grab().save(str(dest))
    recorder.metrics.screenshots.append(str(dest))


def _check_standalone_hygiene(project_root: Path, recorder: WorkflowRecorder) -> None:
    bad: List[str] = []
    for py in sorted(project_root.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        if "app.features.form_builder" in text or "from app." in text:
            bad.append(py.relative_to(project_root).as_posix())
    recorder.record_check(
        "standalone_no_cbcs_imports",
        not bad,
        "" if not bad else "CBCS import leaked in: %s" % ", ".join(bad),
    )
    report = inspect_forms(str(project_root))
    not_current = ["%s (%s: %s)" % (f.relative_path, f.state, f.message) for f in report.files if f.state != "current"]
    recorder.record_check(
        "packaging_inspect_current",
        not not_current,
        "" if not not_current else "; ".join(not_current),
    )


@contextmanager
def _capture_warnings() -> Iterator[List[str]]:
    seen: List[str] = []
    orig_warn = QMessageBox.warning
    orig_crit = QMessageBox.critical
    orig_info = QMessageBox.information

    def fake_warn(_parent: Any, _title: Any, text: Any, *_a: Any, **_k: Any) -> Any:
        seen.append(str(text))
        return QMessageBox.StandardButton.Ok

    QMessageBox.warning = staticmethod(fake_warn)  # type: ignore[assignment]
    QMessageBox.critical = staticmethod(fake_warn)  # type: ignore[assignment]
    QMessageBox.information = staticmethod(fake_warn)  # type: ignore[assignment]
    try:
        yield seen
    finally:
        QMessageBox.warning = orig_warn  # type: ignore[assignment]
        QMessageBox.critical = orig_crit  # type: ignore[assignment]
        QMessageBox.information = orig_info  # type: ignore[assignment]


# ===================================================================== App A


def verify_app_a(
    project_root: Path,
    recorder: WorkflowRecorder,
    qapp: QApplication,
    *,
    shot_dir: Optional[Path] = None,
) -> None:
    """Exercise all App A Invoice & Order Management workflows."""
    _check_standalone_hygiene(project_root, recorder)
    with isolated_app_imports(project_root), _capture_warnings() as alerts:
        # 1. Product form: verify prices > $99.99 do not truncate to $99.99!
        try:
            from forms.product_window import ProductWindow

            pwin = ProductWindow()
            try:
                pwin.ui.cbcs_open(3)  # $1249.95 overhead door
                _pump(qapp)
                loaded_price = round(float(pwin.ui.unit_price.value()), 2)
                recorder.record_check(
                    "product_price_above_100",
                    abs(loaded_price - 1249.95) < 0.01,
                    "expected 1249.95, got %.2f (max=%.2f)" % (loaded_price, pwin.ui.unit_price.maximum()),
                    severity="critical",
                )
            finally:
                pwin.close()
                pwin.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check("product_price_above_100", False, "%s: %s" % (type(exc).__name__, exc), severity="critical")

        # 2. Invoice list screen: read-only cells + search + open
        try:
            from forms.invoice_list_window import InvoiceListWindow

            lwin = InvoiceListWindow()
            try:
                _pump(qapp)
                table = lwin.ui.resultTable
                model = table.model()
                row_count = model.rowCount() if model is not None else 0
                no_edit = table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
                item0 = model.item(0, 0) if model is not None and row_count > 0 else None
                item_ro = item0 is not None and not item0.isEditable()
                recorder.record_check(
                    "invoice_list_loads_and_readonly",
                    row_count == 2 and (no_edit or item_ro),
                    "rows=%d editTriggers=%r itemEditable=%r" % (row_count, table.editTriggers(), item0.isEditable() if item0 else None),
                )
                _snap(lwin, qapp, shot_dir, "app_a_invoice_list.png", recorder)
            finally:
                lwin.close()
                lwin.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check("invoice_list_loads_and_readonly", False, "%s: %s" % (type(exc).__name__, exc))

        # 3. Invoice master-detail form: load QPlainTextEdit notes, line calcs, totals,
        #    New with today() default, required check, duplicate protection, save, multi-window, print
        try:
            from forms.invoice_window import InvoiceWindow

            win = InvoiceWindow()
            try:
                _pump(qapp)
                # Check QPlainTextEdit loaded without AttributeError & displays notes
                notes_text = win.ui.notes.toPlainText()
                recorder.record_check(
                    "invoice_plain_text_notes_load",
                    "Deliver to Bay 2." in notes_text,
                    "notes=%r" % notes_text,
                    severity="critical",
                )
                # Check high-value total > $99.99 loaded accurately
                loaded_total = round(float(win.ui.total.value()), 2)
                recorder.record_check(
                    "invoice_total_no_clamping",
                    abs(loaded_total - 1494.66) < 0.02,
                    "expected 1494.66, got %.2f (max=%.2f)" % (loaded_total, win.ui.total.maximum()),
                    severity="critical",
                )
                # Check calculated subtotal/discount/tax/grand total
                # Lines: 1 * 1249.95 + 5 * 38.75 = 1443.70; 5% disc = 72.185; net = 1371.515; 8.25% tax = 113.15; grand = 1484.665 -> $1,484.67
                sub_txt = win.ui.subtotalDisplay.text()
                grand_txt = win.ui.grandTotalDisplay.text()
                recorder.record_check(
                    "invoice_calculated_totals",
                    "1,443.70" in sub_txt and ("1,484.67" in grand_txt or "1,484.66" in grand_txt),
                    "subtotal=%r grand=%r" % (sub_txt, grand_txt),
                )
                _snap(win, qapp, shot_dir, "app_a_invoice_form.png", recorder)

                # Print summary handwritten extension
                summary = win.print_summary()
                recorder.record_check(
                    "invoice_print_summary_extension",
                    "INVOICE INV-1001" in summary and "Acme Fabrication" in summary,
                    "summary=%r" % summary,
                )

                # Multi-window navigation: click New Customer... -> must open as top-level window!
                win.ui.newCustomerButton.click()
                _pump(qapp)
                opened_wins = getattr(win.ui, "_cbcs_open_windows", None)
                top_levels = [w for w in QApplication.topLevelWidgets() if type(w).__name__ == "CustomerWindow" and w.isVisible()]
                embedded_children = [w for w in win.findChildren(QWidget) if type(w).__name__ == "CustomerWindow" and not w.isWindow()]
                recorder.record_check(
                    "invoice_multi_window_open_customer",
                    bool(top_levels) and not embedded_children,
                    "top_level_customers=%d embedded_children=%d" % (len(top_levels), len(embedded_children)),
                    severity="critical",
                )
                for cw in top_levels:
                    cw.close()
                    cw.deleteLater()
                _pump(qapp)

                # New invoice -> today() default must apply!
                win.ui.cbcs_new()
                _pump(qapp)
                today_str = datetime.date.today().isoformat()
                actual_date = win.ui.invoice_date.date().toString("yyyy-MM-dd")
                recorder.record_check(
                    "invoice_new_applies_today_default",
                    actual_date == today_str,
                    "expected %s, got %s" % (today_str, actual_date),
                    severity="high",
                )

                # Required field check: blank invoice_no refuses save
                win.ui.invoice_no.setText("")
                saved_blank = win.ui.cbcs_save()
                recorder.record_check(
                    "invoice_required_validation_blocks_save",
                    saved_blank is False,
                    "save with blank invoice_no returned %r" % saved_blank,
                )

                # Duplicate invoice_no protection
                alerts.clear()
                win.ui.invoice_no.setText("INV-1001")
                win.ui.customer_id.setCurrentIndex(1)
                saved_dup = win.ui.cbcs_save()
                recorder.record_check(
                    "invoice_duplicate_protection",
                    saved_dup is False,
                    "duplicate INV-1001 returned %r alerts=%r" % (saved_dup, alerts),
                )

                # Save valid new invoice with line item
                win.ui.invoice_no.setText("INV-2001")
                win.ui.customer_id.setCurrentIndex(1)
                win.ui.notes.setPlainText("Created in Program D verification.")
                win.ui._cbcs_add_row()
                _pump(qapp)
                lmodel = win.ui.invoice_linesView.model()
                assert lmodel is not None
                names = list(win.ui._cbcs_line_names)
                role = win.ui._cbcs_line_role
                lmodel.item(0, names.index("description")).setData("Custom Ridge Beam", role)
                lmodel.item(0, names.index("description")).setText("Custom Ridge Beam")
                lmodel.item(0, names.index("qty")).setData(3, role)
                lmodel.item(0, names.index("qty")).setText("3")
                lmodel.item(0, names.index("unit_price")).setData(Decimal("250.00"), role)
                lmodel.item(0, names.index("unit_price")).setText("250.00")
                win.ui._cbcs_recompute_lines()
                _pump(qapp)
                saved_ok = win.ui.cbcs_save()
                recorder.record_check(
                    "invoice_create_and_save_master_detail",
                    saved_ok is True and win.ui._cbcs_key is not None,
                    "saved=%r key=%r alerts=%r" % (saved_ok, win.ui._cbcs_key, alerts),
                    severity="critical",
                )

                # Zero-match Find must clear lines and refresh UI cleanly
                orig_get_text = None
                from PySide6.QtWidgets import QInputDialog

                orig_get_text = QInputDialog.getText
                QInputDialog.getText = staticmethod(lambda *_a, **_k: ("NO-SUCH-INV-999", True))  # type: ignore[assignment]
                try:
                    win.ui.cbcs_find()
                    _pump(qapp)
                    line_rows_after_zero = win.ui.invoice_linesView.model().rowCount()
                    recorder.record_check(
                        "invoice_find_zero_match_clears_lines",
                        line_rows_after_zero == 0,
                        "expected 0 lines after zero-match find, still showing %d lines" % line_rows_after_zero,
                        severity="high",
                    )
                finally:
                    QInputDialog.getText = orig_get_text  # type: ignore[assignment]
            finally:
                win.ui._cbcs_new = False
                win.ui._cbcs_saved_fields = win.ui.cbcs_read_fields()
                win.close()
                win.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check(
                "invoice_form_runtime_no_crash",
                False,
                "%s: %s" % (type(exc).__name__, exc),
                severity="critical",
            )


# ===================================================================== App B


def verify_app_b(
    project_root: Path,
    recorder: WorkflowRecorder,
    qapp: QApplication,
    *,
    shot_dir: Optional[Path] = None,
) -> None:
    """Exercise all App B Inventory Management workflows."""
    _check_standalone_hygiene(project_root, recorder)
    with isolated_app_imports(project_root), _capture_warnings() as alerts:
        # 1. Product list with Category lookup filter combo
        try:
            from forms.product_list_window import ProductListWindow

            lwin = ProductListWindow()
            try:
                _pump(qapp)
                combo = lwin.ui.categoryFilter
                combo_count = combo.count()
                recorder.record_check(
                    "inventory_list_category_filter_populated",
                    combo_count >= 4,  # "All categories" + 3 categories
                    "categoryFilter item count=%d (expected >=4)" % combo_count,
                    severity="high",
                )
                if combo_count >= 2:
                    idx = combo.findText("Fasteners")
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                        lwin.ui.cbcs_refresh_list()
                        _pump(qapp)
                filtered_rows = lwin.ui.resultTable.model().rowCount()
                recorder.record_check(
                    "inventory_list_category_filter_filters_rows",
                    combo_count >= 4 and filtered_rows == 1,
                    "filtered_rows=%d combo_count=%d" % (filtered_rows, combo_count),
                )
                _snap(lwin, qapp, shot_dir, "app_b_inventory_list.png", recorder)
            finally:
                lwin.close()
                lwin.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check("inventory_list_category_filter_populated", False, "%s: %s" % (type(exc).__name__, exc))

        # 2. Product master-detail: NUMERIC(10,4) precision, on_hand > 99, negative movement,
        #    stock value calc, invalid qty check, two-instance optimistic concurrency conflict
        try:
            from forms.product_window import ProductWindow

            win = ProductWindow()
            try:
                _pump(qapp)
                # Product 1: unit_cost=0.0425 (4 decimals!), on_hand=2500 (> 99!)
                decimals = win.ui.unit_cost.decimals()
                cost_val = round(float(win.ui.unit_cost.value()), 4)
                on_hand_val = int(win.ui.on_hand.value())
                recorder.record_check(
                    "inventory_numeric_precision_and_range",
                    decimals >= 4 and abs(cost_val - 0.0425) < 1e-6 and on_hand_val == 2500,
                    "decimals=%d cost=%.4f on_hand=%d (spin max=%d)"
                    % (decimals, cost_val, on_hand_val, win.ui.on_hand.maximum()),
                    severity="critical",
                )
                stock_val_txt = win.ui.stockValueDisplay.text()
                recorder.record_check(
                    "inventory_stock_value_calculation",
                    "106.25" in stock_val_txt,
                    "expected $106.25, got %r" % stock_val_txt,
                )
                _snap(win, qapp, shot_dir, "app_b_product_form.png", recorder)

                # Invalid negative receiving rejected
                win.ui.adjustQtySpin.setValue(-10)
                bad_recv = win.post_stock_movement(movement_type="RECEIVE", reference_no="PO-BAD")
                recorder.record_check(
                    "inventory_reject_invalid_receive_qty",
                    bad_recv is False and "positive" in win.last_movement_error.lower(),
                    "res=%r err=%r" % (bad_recv, win.last_movement_error),
                )

                # Valid negative stock adjustment (-250) updates on_hand and records movement history
                win.ui.adjustQtySpin.setValue(-250)
                ok_adj = win.post_stock_movement(movement_type="ADJUST", reference_no="ADJ-1", notes="Cycle count")
                after_on_hand = int(win.ui.on_hand.value())
                mv_rows = win.ui.stock_movementsView.model().rowCount()
                recorder.record_check(
                    "inventory_negative_adjustment_and_history",
                    ok_adj is True and after_on_hand == 2250 and mv_rows == 3,
                    "ok=%r on_hand=%d mv_rows=%d err=%r" % (ok_adj, after_on_hand, mv_rows, win.last_movement_error),
                    severity="critical",
                )

                # Concurrent edit conflict between two instances
                win2 = ProductWindow()
                try:
                    win2.ui.cbcs_open(1)
                    _pump(qapp)
                    win.ui.reorder_level.setValue(600)
                    saved1 = win.ui.cbcs_save()
                    # win2 still holds stale reorder_level=500; attempt edit & save -> conflict!
                    conflict_hit: List[bool] = []
                    orig_conflict = win2.ui._cbcs_conflict

                    def catch_conflict() -> bool:
                        conflict_hit.append(True)
                        return False

                    win2.ui._cbcs_conflict = catch_conflict  # type: ignore[method-assign]
                    win2.ui.reorder_level.setValue(750)
                    saved2 = win2.ui.cbcs_save()
                    recorder.record_check(
                        "inventory_optimistic_concurrency_conflict",
                        saved1 is True and saved2 is False and bool(conflict_hit),
                        "saved1=%r saved2=%r conflict_hit=%r" % (saved1, saved2, conflict_hit),
                        severity="high",
                    )
                finally:
                    win2.ui._cbcs_saved_fields = win2.ui.cbcs_read_fields()
                    win2.close()
                    win2.deleteLater()
                    _pump(qapp)
            finally:
                win.ui._cbcs_saved_fields = win.ui.cbcs_read_fields()
                win.close()
                win.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check(
                "inventory_product_form_no_crash",
                False,
                "%s: %s" % (type(exc).__name__, exc),
                severity="critical",
            )


# ===================================================================== App C


def verify_app_c(
    project_root: Path,
    recorder: WorkflowRecorder,
    qapp: QApplication,
    *,
    shot_dir: Optional[Path] = None,
) -> None:
    """Exercise all App C Manufacturing Work Orders workflows."""
    _check_standalone_hygiene(project_root, recorder)
    with isolated_app_imports(project_root), _capture_warnings() as alerts:
        # 1. Work order list: status filter + product lookup filter (table uses `title`, not `name`)
        try:
            from forms.work_order_list_window import WorkOrderListWindow

            lwin = WorkOrderListWindow()
            try:
                _pump(qapp)
                pf = lwin.ui.productFilter
                recorder.record_check(
                    "wo_list_product_lookup_filter_populated",
                    pf.count() >= 3,
                    "productFilter count=%d" % pf.count(),
                )
                lwin.ui.statusFilter.setCurrentText("Completed")
                lwin.ui.cbcs_refresh_list()
                _pump(qapp)
                comp_rows = lwin.ui.resultTable.model().rowCount()
                recorder.record_check(
                    "wo_list_status_filter",
                    comp_rows == 1,
                    "expected 1 Completed WO, got %d" % comp_rows,
                )
                _snap(lwin, qapp, shot_dir, "app_c_work_order_list.png", recorder)
            finally:
                lwin.close()
                lwin.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check("wo_list_status_filter", False, "%s: %s" % (type(exc).__name__, exc))

        # 2. Work order master-detail: conditional read-only on Completed, calc material cost,
        #    multi-record BOM transaction + rollback on mid-transaction failure, multi-window
        try:
            from forms.work_order_window import WorkOrderWindow

            win = WorkOrderWindow()
            try:
                _pump(qapp)
                # Record 1 is Draft: order_qty writable, generateBomButton enabled
                draft_ro = win.ui.order_qty.isReadOnly()
                draft_bom_enabled = win.ui.generateBomButton.isEnabled()
                cost_txt = win.ui.totalMaterialCostDisplay.text()
                # 274 * 2.875 + 48 * 4.125 = 787.75 + 198.00 = 985.75
                recorder.record_check(
                    "wo_material_cost_calc_and_draft_state",
                    (not draft_ro) and draft_bom_enabled and "985.75" in cost_txt,
                    "draft_ro=%r bom_enabled=%r cost=%r" % (draft_ro, draft_bom_enabled, cost_txt),
                )
                # Grid calc columns: Remaining (number:3) = 274 - 100, 48 - 48. Material Cost (money).
                mat_model = win.ui.work_order_materialsView.model()
                names = win.ui._cbcs_line_names
                shown = [
                    (mat_model.item(r, names.index("remaining_qty")).text(), mat_model.item(r, names.index("line_cost")).text())
                    for r in range(mat_model.rowCount())
                ]
                recorder.record_check(
                    "wo_line_calc_columns_rendered",
                    shown == [("174.000", "787.75"), ("0.000", "198.00")],
                    "remaining/material cost cells=%r" % (shown,),
                    severity="high",
                )
                _snap(win, qapp, shot_dir, "app_c_work_order_form.png", recorder)

                # Multi-record BOM transaction rollback on mid-transaction error
                rows_before = win.ui.work_order_materialsView.model().rowCount()
                failed_bom = win.generate_bom_materials(fail_midway=True)
                win.ui.cbcs_reload()
                _pump(qapp)
                rows_after_rb = win.ui.work_order_materialsView.model().rowCount()
                recorder.record_check(
                    "wo_bom_transaction_rollback",
                    failed_bom is False and rows_after_rb == rows_before,
                    "failed=%r before=%d after_rollback=%d err=%r" % (failed_bom, rows_before, rows_after_rb, win.last_bom_error),
                    severity="critical",
                )

                # Multi-record BOM transaction commit (product 1 has 3 BOM items)
                ok_bom = win.generate_bom_materials(fail_midway=False)
                _pump(qapp)
                rows_after_ok = win.ui.work_order_materialsView.model().rowCount()
                recorder.record_check(
                    "wo_bom_transaction_commit",
                    ok_bom is True and rows_after_ok == 3,
                    "ok=%r rows=%d err=%r" % (ok_bom, rows_after_ok, win.last_bom_error),
                )

                # Navigate to Record 2 (Completed): conditional read-only + disabled BOM button
                win.ui.cbcs_next()
                _pump(qapp)
                comp_ro = win.ui.order_qty.isReadOnly()
                comp_bom_enabled = win.ui.generateBomButton.isEnabled()
                recorder.record_check(
                    "wo_completed_conditional_readonly",
                    comp_ro and (not comp_bom_enabled),
                    "completed_ro=%r bom_enabled=%r status=%r" % (comp_ro, comp_bom_enabled, win.ui.status.currentText()),
                )

                # New WO applies status="Draft" and today() defaults
                win.ui.cbcs_new()
                _pump(qapp)
                recorder.record_check(
                    "wo_new_applies_defaults",
                    win.ui.status.currentText() == "Draft"
                    and win.ui.scheduled_date.date().toString("yyyy-MM-dd") == datetime.date.today().isoformat(),
                    "status=%r date=%r" % (win.ui.status.currentText(), win.ui.scheduled_date.date().toString("yyyy-MM-dd")),
                    severity="high",
                )
            finally:
                win.ui._cbcs_new = False
                win.ui._cbcs_saved_fields = win.ui.cbcs_read_fields()
                win.close()
                win.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check(
                "wo_form_runtime_no_crash",
                False,
                "%s: %s" % (type(exc).__name__, exc),
                severity="critical",
            )


# ===================================================================== App D


def verify_app_d(
    project_root: Path,
    recorder: WorkflowRecorder,
    qapp: QApplication,
    *,
    shot_dir: Optional[Path] = None,
) -> None:
    """Exercise all App D Advanced Desktop UI workflows."""
    _check_standalone_hygiene(project_root, recorder)
    with isolated_app_imports(project_root):
        try:
            try:
                from forms.workbench_window import WorkbenchWindow

                recorder.record_check("desktop_qrc_import_from_project_root", True, "")
            except ModuleNotFoundError as exc:
                recorder.record_check(
                    "desktop_qrc_import_from_project_root",
                    False,
                    "%s: %s (generated ui_workbench imports module not on project_root sys.path)" % (type(exc).__name__, exc),
                    severity="critical",
                )
                sys.path.insert(0, str((project_root / "forms").resolve()))
                sys.modules.pop("forms.ui_workbench", None)
                sys.modules.pop("forms.workbench_window", None)
                importlib.invalidate_caches()
                from forms.workbench_window import WorkbenchWindow
            from forms.settings_dialog_window import SettingsDialogWindow
            from widgets.status_meter import StatusMeter

            win = WorkbenchWindow()
            try:
                _pump(qapp)
                # 1. Nested layouts, menus, toolbar, shortcuts, statusbar
                menus = [act.text() for act in win.menuBar().actions()]
                tb_actions = [act.text() for act in win.ui.toolBar.actions()]
                sb_msg = win.statusBar().currentMessage()
                recorder.record_check(
                    "desktop_menus_toolbar_statusbar",
                    any("File" in m for m in menus) and any("Tools" in m for m in menus) and len(tb_actions) >= 2 and "Workbench ready" in sb_msg,
                    "menus=%r tb=%r status=%r" % (menus, tb_actions, sb_msg),
                )
                # 2. Custom promoted widget instantiated & usable
                is_meter = isinstance(win.ui.jobMeter, StatusMeter) and win.ui.jobMeter.value() == 42
                recorder.record_check(
                    "desktop_promoted_custom_widget",
                    is_meter,
                    "type=%s value=%r" % (type(win.ui.jobMeter).__name__, getattr(win.ui.jobMeter, "value", lambda: None)()),
                )
                # 3. Embedded .qrc icons loaded non-null
                btn_icon = win.ui.runJobButton.icon()
                recorder.record_check(
                    "desktop_qrc_icons_loaded",
                    not btn_icon.isNull() and not btn_icon.pixmap(16, 16).isNull(),
                    "icon_null=%r" % btn_icon.isNull(),
                )
                # 4. Tabs, item editor list, rich text, handwritten integration preserved across re-save
                win.ui.jobList.setCurrentRow(1)
                win.ui.runJobButton.click()
                _pump(qapp)
                rich_html = win.ui.richNotesEdit.toHtml()
                recorder.record_check(
                    "desktop_items_richtext_and_handwritten_preserved",
                    win.ui.jobList.count() == 2
                    and "Shift Notes:" in rich_html
                    and win.ui.jobMeter.value() == 100
                    and getattr(win, "last_run_job", "") == "Batch #102 - Weld Frame",
                    "count=%d meter=%d last=%r" % (win.ui.jobList.count(), win.ui.jobMeter.value(), getattr(win, "last_run_job", "")),
                )
                _snap(win, qapp, shot_dir, "app_d_workbench.png", recorder)

                # 5. Secondary dialog instantiates with buddy & tab order
                dlg = SettingsDialogWindow(win)
                try:
                    _pump(qapp)
                    buddy = dlg.ui.serverHostLabel.buddy()
                    recorder.record_check(
                        "desktop_dialog_buddy_and_fields",
                        buddy is dlg.ui.serverHostEdit and dlg.ui.serverHostEdit.text() == "shop-server.local",
                        "buddy=%r host=%r" % (buddy, dlg.ui.serverHostEdit.text()),
                    )
                finally:
                    dlg.close()
                    dlg.deleteLater()
                    _pump(qapp)
            finally:
                win.close()
                win.deleteLater()
                _pump(qapp)
        except Exception as exc:
            recorder.record_check(
                "desktop_workbench_runtime_no_crash",
                False,
                "%s: %s" % (type(exc).__name__, exc),
                severity="critical",
            )
