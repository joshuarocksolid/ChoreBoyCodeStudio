# py39_unit_failures (Program D+)

Gate: `python3 testing/run_form_builder_checks.py --only unit-py39-pyside6` (macOS, `~/opt/freecad/AppRun`,
Python 3.9.23, PySide6 6.8.3, `freecadcmd`). Single file runs used the gate's own payload
(`_pytest_in_runtime(..., pin_vendor=True, test_paths=...)`).

## Findings (20 failures at D)

| Node(s) | Classification | Cause | Fix |
| --- | --- | --- | --- |
| `test_m8_6_helper.py` x4 | test defect (3.10+ API) | `Path.write_text(newline=)` | already fixed on this branch before this lane (`open(..., newline="\n")`); passes |
| `test_m8_6_footer.py` x2 | test defect (3.10+ API) | same `write_text(newline=)` at lines 102 and 152 | `write_bytes(text.encode("utf-8"))`; same fix in `test_m8_2_shots.py`, `test_m8_6_shots.py` |
| `test_form_shutdown.py::test_open_forms_shut_down_cleanly[quit/editor/discard]` | runtime constraint, test probe adjusted | NOT the stderr text: the assertion is on `returncode`, and the font-alias stderr line is only the message tail. The probe child exits -6: `libc++abi: terminating due to uncaught exception ... recursive_mutex lock failed` when `sys.exit()` unwinds under macOS `freecadcmd` 3.9 with Qt state alive. Falling off the end of the script exits 0 (bisected: same code with `sys.exit(main())` aborts, with `main()` alone exits 0) | `form_shutdown_probe.py` calls `main()` and `sys.exit`s only on a non-zero status; the assertion now prints the return code. No stderr filter was needed |
| `test_m7_5_geometry`, `test_m7_8b_geometry`, `test_m7_8a_geometry`, `test_m7_3b_geometry`, `test_m7_2b1_fx`, `test_m7_2b2_calculated`, `test_m7_7_state_pack`, `test_m5_8c_view_code_image` | test defect (runtime-specific child launch) | not geometry. Each re-runs itself at 200 percent scale in a child started as `sys.executable -s -m pytest`; `freecadcmd` parses `-s`/`-m` as FreeCAD options and prints usage (exit 1). Also FreeCAD's meta-path finder needs the `find_spec` shim | new `pytest_child_command(env, args)` in `tests/form_builder/qtside/support.py` (`-c` payload, args via env, shim, `os._exit`); all 30 call sites of the old pattern switched. Assertions and tolerances unchanged; the children now actually run and pass |
| `tests/unit/features/form_builder/test_workbench.py` x3 | not reproduced | passes alone (22 passed) and did not fail in the gate run | none |

## Verification

- Per file on py39: footer 6 pass, form_shutdown 3 pass, geometry/fx/state/calculated/5_8c files 21 pass + 1 skip, test_workbench 22 pass.
- Whole `--only unit-py39-pyside6` gate (once, after the fixes): **crash**, 2510 passed, 23 skipped, 93 deselected, 335 s, 4 shards. Two shards died with native crashes before printing a summary, so their failure lists are unknown:
  - shard 1: `Fatal Python error: Bus error` in `tests/form_builder/inspector/test_m5_2_add_picture.py::test_k17_saved_form_writes_the_picture_module_and_a_loader_shows_the_picture` (line 166, `QUiLoader().load` on a form with a pixmap resource).
  - shard 4: segfault in `tests/form_builder/engine/test_m8_3b_lines.py::test_lines_round_trip_on_sqlite` (generated `_cbcs_delete_row`).
  - Both pass alone (7 passed; 2 passed). The shard-1 crash is nondeterministic: the same 29 files crash about 60 percent of runs (-10/-11) and pass otherwise; files 30..38 alone never crash. This is the "chunk 7 crash" noted at D.

## Not resolved

Native heap-state crashes on the py39 PySide6 6.8.3 macOS stack. Tried and rejected: keeping `Realizer`-registered resource trees alive past `qRegisterResourceData` (no change in crash rate; reverted). Needs either a native-crash bisect of files 10..38 in shard 1 or a Linux/ChoreBoy rerun to see if it is macOS only.
