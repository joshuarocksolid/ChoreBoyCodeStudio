# native_crashes (Program D+)

Status: final. Gate: `python3 testing/run_form_builder_checks.py --only unit-py311` (macOS, FreeCAD 1.1
`bin/python` 3.11.14, PySide6 6.8.3). Repro runs used the gate's own launcher
(`_pytest_in_runtime(..., extra_env={"PYTHONFAULTHANDLER": "1"}, test_paths=...)`) and the
macOS crash reports in `~/Library/Logs/DiagnosticReports/python-*.ips` for native stacks.

The lane had two independent native defects. Either one corrupts the heap, so the test
that dies depends on everything before it.

## 1. Freed Qt resource data still registered (SIGSEGV / SIGBUS on the next `:/` lookup)

- First crash, single process, 36 s in: `test_m8_3b_lines.py::test_lines_round_trip_on_sqlite`,
  Python frame `ui_invoice.py:_cbcs_delete_row` (`_box.setIcon(QMessageBox.Icon.Question)`).
  Native: `QMessageBox::setIcon -> QFusionStyle::standardIcon -> QIcon::addFile -> QFile::open
  -> QResourcePrivate::load -> QResourceRoot::findNode` (KERN_INVALID_ADDRESS). The generated
  code is not at fault: any icon lookup walks every registered resource root.
- `qRegisterResourceData` keeps pointers into the `*_rc` module's bytes. A spy plugin that
  wrapped `qRegisterResourceData`/`qUnregisterResourceData` and reported registrations whose
  bytes had no other owner found exactly one: registered by
  `challenge_apps/test_challenge_corpus.py::test_challenge_app_builds_and_runs_standalone[app_d-...]`,
  orphaned by the time `test_m6_r_round5.py` ran.
- Cause in tests: `challenge_apps/runner.py:isolated_app_imports` and
  `test_program_d_canvas_ui.py` pop `forms.resources_rc` from `sys.modules` without
  `qCleanupResources()`. Both arrived in Program D.
- Same defect in the product: the preview child (`qtside/preview/child/modules.py`)
  `purge_project_modules` drops every project module on each reload, including a
  `forms/*_rc.py` that the generated form imported from disk, and `install_resource_module`
  overwrote an earlier module of the same name. A preview child that reloads a form with
  pictures then reads freed memory on its next icon lookup.
- The py39 lane's bus error in `test_m5_2_add_picture.py::test_k17...` (`QUiLoader().load` of a
  form with a pixmap) is the same lookup path.

Fix: `release_resources(module)` in the preview child calls `qCleanupResources()` before a
module is dropped or replaced; the two tests call it when they pop modules.
Regression: `tests/form_builder/preview/test_m5_4_child.py::test_a_purged_resource_module_unregisters_its_pictures`
(fails without the fix: the resource stays registered after the purge).

## 2. Widget trees freed by the cyclic collector (double free in `~QBoxLayout`)

- With the resource bytes held alive by the spy, the lane still died, at the per-test
  `gc.collect()` after `test_m8_3c_list.py::test_list_settings_are_one_undo_step`
  (SIGBUS, then SIGSEGV in a rerun). Native: `gc_collect_main -> SbkDeallocWrapperCommon`.
  The garbage at that point (`gc.DEBUG_SAVEALL`) was that test's own tree: `QWidget` host,
  `DataPanel`, `_Footer`, two `QLabel`, `QPushButton`, two `QVBoxLayout`/`QHBoxLayout`,
  and two `QWidgetItem` wrappers.
- Minimal reproducer (deterministic, aborts on the second iteration): build
  `host = QWidget(); host.session = session; DataPanel(host).show()`, drop the names,
  `gc.collect()`, twice. Native: `SbkObject_tp_clear -> dict_dealloc ->
  SbkDeallocWrapperCommon -> ~QWidget -> ~QBoxLayout -> free_tiny_botch` (double free).
- Mechanism: every `QLayout.itemAt()` call (here in `DataPanel._pin_footer`) returns a
  wrapper that PySide6 keeps alive with the layout wrapper, even when the caller drops the
  result (checked: a second `itemAt(0)` after `del` returns the same wrapper object, with
  one extra reference). When the cyclic collector frees a Python-owned host and its tree,
  that wrapper and `~QBoxLayout` both free the item; in the other order Shiboken's dealloc
  reads freed memory. Which order the collector picks depends on prior allocations.
- Variants (micro_panel.py, 6 iterations per process, gate py311 runtime): old
  `_pin_footer` 10/10 processes crash; old `_pin_footer` plus a bare `itemAt` scan that
  keeps nothing 10/10 crash; no `_pin_footer` no crash; old `_pin_footer` with the host
  deleted through Qt (`deleteLater` + `sendPostedEvents(None, DeferredDelete)`) 0/20 crash.
  Disconnecting `destroyed -> _drop_log` or closing the log subscription still crashes.

Fix (commit 20472c53): `_pin_footer` finds the old stretch by elimination (`indexOf` on the
section widgets; everything else in that layout is the stretch it added) and removes it with
`takeAt`, so it never asks the layout for item wrappers. Stretch placement is unchanged
(above the visible schema footer, else at the end). micro_panel.py with the fix: 50/50
processes clean.
Regression: `tests/form_builder/engine/test_m8_3c_list.py::test_a_data_panel_freed_by_the_garbage_collector_does_not_crash`
runs six host+panel cycles through `gc.collect()` in a child process
(`tests/form_builder/qtside/tools/collected_data_panel.py` through `run_module`, which AppRun
accepts; commit 2ff5d6de). Without the fix it fails with exit -10 (SIGBUS) on both py311 and
py39; with it it passes (about 1 s).

Test isolation (commit 94d41c5c): `processEvents()` never delivers `DeferredDelete` outside
`exec()`, so a tree a test passed to `deleteLater` stays Python-owned until the collector
frees it. `tests/support/qt_wait.py:run_pending_deletes()` sends only the deletes already
posted; an autouse fixture in `tests/form_builder/conftest.py` runs it after every
form_builder test, and `record_window.__exit__` runs it on exit. It never deletes a live
object, so module singletons (`style/probe.py` `_PROBE`) are untouched. The earlier WIP
scanner (`gc.DEBUG_SAVEALL` + `topLevelWidgets()`, `tests/support/form_builder/leftover_windows.py`
and its test) was removed: it guessed which windows were garbage, deleted live singletons in
its first version, and itself crashed in `topLevelWidgets()` on a stale wrapper.

Hardening (commit e9b3e84b): `workbench_ext/style.py:_focus_row` is queued with
`QTimer.singleShot(0, ...)` on a plain Python controller, so Qt does not drop it when the
workbench or inspector is deleted first; it now checks both wrappers.

Exposed by the teardown (commit c71d55e4): `workbench_ext/repair_refs.py:attach` queues the
rename check the same way. Once teardown really deleted `test_m5_1_menu_ext.py`'s host (which
it leaves to `deleteLater` without a loop turn), the session was disposed and the queued check
raised `RuntimeError: session is disposed` inside the next test,
`test_m5_1b_drags.py::test_a_menu_title_drags_along_the_bar_and_an_action_row_drops_on_a_toolbar`
(the only failure of the first `--workers 1` run). The two files in order fail without the guard
and pass with it. In the product the same happens when a form is deleted before the next event
loop turn. `later()` now returns when the workbench wrapper is gone or its session is disposed.
Regression: `test_m7_2b2_repair.py::test_a_form_closed_before_the_rename_check_runs_is_left_alone`
(fails without the guard with the same RuntimeError).

### `itemAt(` audit (app/)

The crash needs a layout that saw `itemAt` inside a Python-owned tree that the cyclic
collector frees. Holding the result does not matter. Product trees are deleted through Qt:
panels and panes are children of the workbench; the preview child deletes its windows with
`delete_now`/`deleteLater` (`preview/child/session.py:_drop_view`, `window_closed`);
`FromTableDialog` gets `deleteLater` after `exec`; `EventPicker` and the popovers have a parent.
So only the DataPanel site was changed (it is the one the tests left to the collector).
Checked, unchanged (QLayout): `integration/workbench.py:891`, `integration/canvas.py:189`,
`integration/settings_ext/connections_page.py:609`, `qtside/data_panel/listing_page.py:386,390,391`,
`qtside/inspector/behavior_ext/heading.py:31`, `qtside/inspector/behavior_ext/events.py:305,549`,
`qtside/logic_panel/panel.py:223,514`, `qtside/logic_panel/uses_view.py:87`,
`qtside/realize/api.py:896`, `qtside/realize/slots.py:699,724,732` (QFormLayout),
`qtside/pickers/popover.py:449`, `qtside/preview/what_ran.py:508,571`,
`qtside/dialogs/from_table.py:1443`, `qtside/preview/child/session.py:69`.
Not QLayout (view hit tests or a Python layout of its own): `shell/project_tree_presenter.py`,
`shell/test_explorer_panel.py`, `shell/problems_panel.py`, `shell/debug_panel/debug_panel_widget.py`,
`project/project_tree_widget.py`, `integration/outline_pane.py`, `qtside/insert/pieces_box.py`,
`qtside/insert/pane.py`, `qtside/actions/pane.py`, `qtside/inspector/editors/text.py:722`.
`qtside/sizing_live.py:274` already avoids `itemAt` for the same reason.

Status: fixed.

## Verification

- Before: `--workers 1` single process died at 36 s (44 percent) in
  `test_lines_round_trip_on_sqlite` (SIGSEGV, QResourceRoot::findNode).
- Resource fix (commit 6ac0434f): regression test fails without it (`assert not True`),
  passes with it; `test_m5_4_child.py`, `test_program_d_canvas_ui.py`,
  `test_challenge_corpus.py`: 19 passed. Resource spy over the whole lane: one orphan before
  the fix (app_d).
- Data panel fix: targeted `test_m8_3c_list.py`, `test_m8_6_footer.py`, `test_m8_0s_panels.py`,
  `test_m8_2_scenario.py`, `test_m8_3c_shots.py`: 38 passed, 1 skipped (screenshot dir unset).
- Gate, final HEAD (2ff5d6de) unless noted, macOS:
  - `--workers 1 --only unit-py311`: PASS, 4969 passed, 53 skipped, 518 deselected,
    1 xfailed, 2 xpassed, 884 s, no crash. (First run at 94d41c5c: 1 failed, 4967 passed;
    the failure was the repair_refs timer above, fixed in c71d55e4.)
  - `--workers 2 --only unit-py311` (at c71d55e4): PASS, 4969 passed, 396 s, 2 shards, no crash.
  - `--only unit-py39-pyside6`: all 4 shards reach a summary (before this lane two shards
    died natively). 94 failed, 4875 passed, 53 skipped (an earlier run at c71d55e4: 77 failed,
    4892 passed, including the regression test before 2ff5d6de moved it to `run_module`).
    Every traceback shown is the same pre-existing environment failure:
    `app/shell/shell_theme_workflow.py:system_prefers_dark_theme` runs `gsettings` with
    `text=True`. This Mac has Homebrew glib (`/opt/homebrew/bin/gsettings`), which exits 1
    with `No such schema "org.gnome.desktop.interface"` written with curly quotes (byte 0xe2 at
    offset 15) when its child locale is UTF-8, and the py39 AppRun decodes with US-ASCII, so
    every `MainWindow(...)` in those tests raises `UnicodeDecodeError`. Not caused by this lane:
    shard 0 run directly gives the identical 76-test failure set with `run_pending_deletes()`
    disabled. The set changes between runs (77 vs 94), and each file passes alone, so
    something order dependent puts a UTF-8 locale into the child environment; not traced
    further. Out of scope (shell code, not form_builder); see open items.

## Open items

- py39 `gsettings` decode (above): `system_prefers_dark_theme` should not let a decode error
  escape (for example `errors="replace"`, or catching `UnicodeDecodeError` with `OSError`).
  The same could happen on a ChoreBoy whose `gsettings` prints non-ASCII under an ASCII
  locale. Owner: shell. The trigger that adds a UTF-8 locale mid-shard is not identified.
- Other `QLayout.itemAt` sites (audit above) stay safe only while their trees are deleted
  through Qt. A future parentless, collector-freed tree that calls `itemAt` would hit the
  same PySide6 6.8 double free.
