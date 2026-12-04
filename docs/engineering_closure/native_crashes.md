# native_crashes (Program D+)

Gate: `python3 testing/run_form_builder_checks.py --only unit-py311` (macOS, FreeCAD 1.1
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
- Mechanism: `QLayout.itemAt()` (here in `DataPanel._pin_footer`) makes PySide6 parent the
  returned `QWidgetItem` wrapper to the layout wrapper (`addownership-item-at` glue). When
  the cyclic collector clears that cycle, the item wrapper can be freed with the C++ item
  still in the layout, and `~QBoxLayout` frees it again; in the other order Shiboken's
  dealloc reads freed memory. Which order the collector picks depends on prior allocations.
- Variants: no `_pin_footer` -> no crash (30 rounds). Disconnecting `destroyed -> _drop_log`
  or closing the log subscription -> still crashes. Deleting the host through Qt
  (`deleteLater` + `sendPostedEvents(None, DeferredDelete)`) before dropping names -> no crash.
- Classification: test isolation. The product deletes its widget trees through Qt
  (`FormSurface.release`, explicit deletes); only tests leave parentless Python-owned trees
  for the collector. `record_window.__exit__` calls `deleteLater()` then `processEvents()`,
  which never runs a deferred delete outside `exec()` (checked: the wrapper stays valid
  until `sendPostedEvents(None, DeferredDelete)`).

Status: NOT fixed on this branch (work in progress left uncommitted in the worktree).
Tried: an autouse fixture in `tests/form_builder/conftest.py` that, at each teardown, finds
parentless Python-owned windows that are already garbage (`gc.DEBUG_SAVEALL`, so nothing is
freed), deletes them through Qt, and runs pending deferred deletes
(`tests/support/form_builder/leftover_windows.py`, regression
`tests/form_builder/test_leftover_windows.py`). Diagnostics showed 7 windows that were
reachable at their own teardown and became garbage in a later test, so a "new windows only"
version was not enough. With it, the lane passes the old crash sites but dies
deterministically (3 of 3 runs, same place: 69 tests after the 85 percent mark) in the
fixture's own `QApplication.topLevelWidgets()` after
`qtside/test_m8_4_try_data.py::test_subclass_save_is_wrapped`
(`PySide::getWrapperForQObject` on a stale widget). Not yet known whether the fixture causes
that or only exposes earlier heap damage. An earlier blanket version (delete every new
loose window, garbage or not) deleted live singletons (`style/probe.py` `_PROBE`) and failed
18 tests; it also exposed a queued `QTimer.singleShot(0, _focus_row)` in
`workbench_ext/style.py` that touches a deleted InspectorPane (guard left uncommitted).

## Verification

- Before: `--workers 1` single process died at 36 s (44 percent) in
  `test_lines_round_trip_on_sqlite` (SIGSEGV, QResourceRoot::findNode).
- Resource fix (commit 6ac0434f): regression test fails without it (`assert not True`),
  passes with it; `test_m5_4_child.py`, `test_program_d_canvas_ui.py`,
  `test_challenge_corpus.py`: 19 passed. Resource spy over the whole lane: one orphan before
  the fix (app_d).
- `--workers 1 --only unit-py311` with fix 1 and the first fixture version: ran to the end,
  no crash: 18 failed (fixture-caused, see above), 4950 passed, 53 skipped, 518 deselected,
  807 s. With the garbage-only fixture: crash at 85 percent as described.
