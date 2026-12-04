# Lane test_inventory_and_validation

Machine-readable data: `docs/engineering_closure/test_inventory.json`.
Collection floors: `testing/collection_floors.json`. Classifier: `testing/validation_outcomes.py`.

## Program boundaries

History is linear. A and B interleave (`2d75547c`, `f1fbeef6`, `8bcccc00` are B perf commits that land before the last A commit `1015b9c8`), so no single cut separates them by commit order. The gate selection holds 4958 to 4960 tests for every commit from `61e8959c` to `1015b9c8`, so the choice of cut does not change any count. Heads used:

| Program | Head | Notes |
| --- | --- | --- |
| base | 7f229da5 | already carries tests/form_builder (4958 gate-selected) |
| A | 1015b9c8 | last form-builder test commit before `728abb45` |
| B | dfeba919 | perf and startup, packaging fixes |
| C | 7f87654f | validation gate `1df45c50` through perf convergence |
| D | 596f97aa | `500b524b` is a zero-test fix; tests arrive from `f65daeaa` |

`61e8959c` (#232, recents) is a merged PR fix, not Program A work.

## Reconciliation (gate selection, py311 and py39 agree)

Selection: `TEST_PATHS` with `-m "not oracle and not perf and not performance and not soak and not pg93"`, collect-only.

| Step | Count | Delta bucket |
| --- | ---: | --- |
| A head `1015b9c8` | 4960 | |
| removed, renamed, parametrization-changed, marker-moved | 0 | none found; the diff script classifies every id and all buckets are empty |
| A to B (`4fcd31ff` +1, `dfeba919` +1) | 4962 | 2 new tests in existing files |
| B to C (`c5b580f1` +6, `fc3f751b` +4, `0016769f` +2) | 4974 | 12 tests in 12 new files |
| C to D (`f65daeaa` +8, `b23c33ce` +6, `f9ed7411` +4, `a428f809` +23, `ddf7c11e` +2) | 5017 | 43 tests in 43 new files |
| D head `596f97aa` | 5017 | 4960 + 2 + 12 + 43 = 5017 |

Marker-deselected: A 505 = oracle 395 + perf 25 + soak 2 + pg93 83. D 513 = same with pg93 91 (+8 new pg93 tests in `b23c33ce`, `f9ed7411`, `a428f809`).

So collected tests never dropped. The reported figures are not collection counts:

- A's 4,904 is an executed-pass figure: 4960 selected less the skipped and xfailed tests (D has 54 skipped + 3 xfailed = 57; 4960 - 56 = 4904). Not re-run at A, as the brief limits historical work to collection; the match is by arithmetic.
- D's 4,699 is 318 below the 5017 D selects. Reproduced: `run_form_builder_checks.py --workers 2 --only unit-py311` at D killed both shards with SIGSEGV (different tests each time); the sharded runner summed counts only from shards that printed a summary, so every test after a crash vanished from the total. Single process: SIGBUS (exit -10) at about 44 percent.

## Complete corpus at D (executed here, Mac, py311 + py39 AppRun)

Gate selection run in 24 sequential chunks so a native crash costs one chunk:

| Lane | passed | failed | skipped | xfailed | notes |
| --- | ---: | ---: | ---: | ---: | --- |
| unit-py311 | 4957 | 3 | 54 | 3 | sum 5017 = selected. The 3 failures (`test_workbench.py`) pass when the file runs alone. Chunk 7 crashed whole; its 21 files all pass one by one |
| unit-py39-pyside6 | 4941 | 20 | 53 | 3 | 19 failures reproduce per file: `test_m8_6_helper.py` (`Path.write_text(newline=)` needs 3.10), `test_form_shutdown.py` (Qt/FreeCAD stderr), geometry tests. Same chunk 7 crash |
| oracle | 395 | 0 | 0 | | pass |
| pg93 | 89 | 0 | 2 | | docker `postgres:9.3` started and removed by the gate |
| perf | | | | | timeout at the gate's 30 s cap, host load 27 to 47 (25 selected) |
| speed (mac, n=15) | | | | | pass, 170 rows within caps, none skipped |
| soak (`-m soak`) | 1 | 1 | | | `test_generator.py::test_gate_run_holds_the_invariants` fails: seed 702 entry failed validation (15 min) |
| fast shard | 3065 + 73 | 0 | 61 | | unit and integration sessions |
| syntax-py39, dune | pass | | | | |

Skip reasons (unit-py311, total 54): `CBCS_FB_SCREENSHOT_DIR` unset 33+3+1+1+1+1+1 (screenshot tests), persona walk needs `CBCS_FB_WALK=1` 6, PySide2 not installed 2+1, FreeCAD 1.1 python absent 1, `tree_sitter._binding` missing 1, pg8000 not importable 1, `/opt/freecad/AppRun` absent 1.

## Whole tests/ tree at D (py39 collection, 8492 tests)

in gate selection 5017; marker-deselected 513 (oracle 395, perf 25, soak 2, pg93 91); outside the gate and covered by the fast shard 2895; outside the gate and in no default batch (slow, performance, runtime_parity) 67. Sum 8492. At A: 4960 + 505 + 2885 + 67 = 8417. On py311, `tests/` also hits 9 collection errors (`No module named 'dulwich'`, all Team Sync files): 8443 collected.

## Part 2: what the validation now does

`testing/validation_outcomes.py` (pure functions) gives every gate one status: pass, fail, timeout, crash, missing, budget, warnings, unverified, skip. Only pass and an explicitly requested skip keep the summary at PASS.

- timeout: command timeout, or pytest-timeout ending the process (stack dump, no summary).
- crash: signal or exit >= 128, no pytest summary, or a shard that exited without one.
- missing: 0 tests selected, selected below the recorded floor, a TEST_PATHS entry that no longer exists, a conftest or module that fails to import (the `FemMigrateApp ... find_spec` case), `app/features/form_builder` empty.
- unverified: no runtime, no PySide6, no docker/pg93, no display, missing vendored module, every test skipped, passes below the recorded passed-floor, speed rows not measured.
- budget: any speed row with verdict `fail`.
- warnings: DeprecationWarning, PendingDeprecationWarning, ResourceWarning or RuntimeWarning attributed to `app/` or `tools/`, and Qt log lines (`QObject::`, `qt.*`). Third-party and test-file warnings are ignored. D shows 4 `QApplication.setActiveWindow` deprecations, all in `tests/`, so the policy is clean at D.
- `run_form_builder_checks.py` exits 1 for fail, timeout, crash, missing, budget; 3 when only unverified or warnings; 0 for PASS. `--json` carries `overall`. `CBCS_PG93_DSN` is used if set, otherwise docker.
- `run_production_validation.py`: overall `pass` only when every gate passed; exit 3 otherwise. The V6.5 Form Builder check, intentionally off on PySide2, is now `not_applicable` (does not block); any other `unsupported` or `blocked` is not a pass.
- `run_tests.py` now prepends the shared legacy `find_spec` shim (`testing/legacy_finder_shim.py`), so the documented `run_tests.py tests/form_builder/...` path imports its conftest on the Python 3.9 AppRun. `run_form_builder_checks.py` uses the same shim text.
- Floors (`testing/collection_floors.json`): unit-py311 5017/4900, unit-py39 5017/4850, oracle 395, perf 25, pg93 91/85, fast shard 3199/3100 (selected/passed).

## Open items

- Native crashes in unit-py311 on this Mac are order dependent (`test_lines_round_trip_on_sqlite` in `_cbcs_delete_row`, `test_no_stale_layout_items`); each test passes alone. They need an owner.
- 19 py39 failures reproduce in isolation (list above).
- Soak seed 702 fails validation.
- perf gate's 30 s cap is exceeded under host load; not loosened.
