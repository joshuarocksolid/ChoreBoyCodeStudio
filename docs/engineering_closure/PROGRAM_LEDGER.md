# CBCS engineering program ledger (Programs A → D+)

Branch: `eng/program-d-plus`, started from Program D HEAD `596f97aa`. Nothing is pushed or merged to `main`.
Lane evidence is in this folder: one file per lane. The machine-readable test inventory is `test_inventory.json`.

## Program heads

The history is linear. Programs A and B interleave between `2d75547c` and `1015b9c8`. Moving that boundary changes no test count (see `test_inventory_and_validation.md`).

| Program | Head | Theme | Gate selection |
|---|---|---|---:|
| base | `7f229da5` | form builder merged (#225), lab retired (#230) | — |
| A | `1015b9c8` | correctness, decomposition, packaging hardening | 4960 |
| B | `dfeba919` | startup/perf deferrals, speed-harness rows | 4962 |
| C | `7f87654f` | permanent ChoreBoy production validation, perf convergence | 4974 |
| D | `596f97aa` | data codegen, DB recovery, Data UI panels, adversarial suite | 5017 |
| D+ | `9c8847e6` | engineering closure (this ledger) | 5025 |

## Program D+ objectives and outcomes

| # | Objective | Outcome | Evidence | Commits |
|---|---|---|---|---|
| 1 | Four PG 9.3.6 `_driver()` failures | **Resolved.** 3 reproduce; all 3 were test defects: the tests compared psycopg tuple rows, and pg8000 returns lists. Before this, the gate never ran pg8000. The 4th did not reproduce; the closest candidate belonged to the psycopg-on-3.9 shadowing class, now fixed. | `database.md` | `93785b66`, `faad5f4c` |
| 2 | Password-authenticated PG 9.3.6 | **Resolved.** The gate is now md5-only: password generated per run, no trust line, restricted role, and a check that the server's own log recorded the rejections. A negative control proves the 6 auth cases fail under trust. All 6 also pass against a **real PostgreSQL 9.3.6** on a ChoreBoy EXP VM. | `database.md` | `93785b66`, `faad5f4c` |
| 3 | Blank `Remaining` CalcColumn | **Resolved.** Codegen treated only `money` calculated columns as numeric. `number:N`, `whole`, `percent` and blank kinds went to a text slot, hit FB102, and generated `None`. The checker used a different mapping. Both now share one mapping, with independent hand-computed expected-value tests. | `calc_column.md` | `a3dcbad1` |
| 4 | C→D perf regressions | **Not real.** Matched ABBA runs (32 processes per tree per row) show every Δ inside its 95% CI. Python call counts and generated output are identical between C and D. One genuine speed-up landed (`iter_preorder` −37%). | `performance.md` | `e51fc2d5` |
| 5 | Live ChoreBoy open/raw 1.53x | **Did not reproduce as a property of D.** Over 160 interleaved pairs per tree, p95/p95 was D+ 1.409 [1.350, 1.479] and C 1.308. 1.53 comes from 5-sample variance. Cap unchanged. | `choreboy_live.md` | `72d2b785` |
| 6 | Test inventory A–D | **Reconciled.** No collected test was ever lost: 4960 → 4962 → 4974 → 5017. A's 4,904 is a passed count. D's 4,699 is a crash artefact: native SIGSEGV/SIGBUS shards were dropped from the sum. | `test_inventory_and_validation.md`, `test_inventory.json` | `e8f63cb8` |
| 7 | Production validation hardening | **Done.** One classifier with distinct statuses: pass / fail / timeout / crash / missing / budget / warnings / unverified. Collection and pass floors are recorded per gate. Overall is PASS only when every gate passed. Unverified exits 3. | `test_inventory_and_validation.md` | `e8f63cb8` |
| 8 | Cold fontconfig on EXP | **Root-caused and fixed at app level. No AppArmor or image change.** Bundled fontconfig 2.14 needs cache-9, the system holds only cache-3/4/7, and AppArmor makes `~/.cache/fontconfig` read-only, so every launch was cold. The fix is an in-process cachedir under `~/.cache/FreeCAD/fontconfig`: warm launch 1.9 s → 0.19 s, with identical font families. Platform options are ranked for ops. | `choreboy_live.md` | `b5c48668` |
| 9 | Physical USB-boot hardware | **UNVERIFIED** (no access). An acceptance procedure is written. | `physical_choreboy_acceptance.md` | — |
| 10 | Cumulative review | **6 defects fixed**, each with a regression test where one is cheap. A scheduler respawn spin (74k loops in 1.8 s → 3), a stale preview replay after a child crash, a stale lint dedup, a stale code-view cache, Find-in-Files line numbers, and dropped codegen options. Also fixed: a Program D crash in randomized command invariants (seed 702, `KeyError` → FB999). | `review_fixes.md`, `seed702_invariant.md` | `a0263444`…`8565a477`, `319d0fae` |

## Decisions recorded

- Calculated money cells show 2 decimals. Generated-grid number text rounds half-up, matching `_cbcs_money`. Number calculated columns are right-aligned. **These are visible changes; they are flagged to Program E2 (UI/UX)**, which owns visual decisions. No presentation-layer file was touched.
- `gate_pg93` is md5-only by default. A missing driver now fails; it is no longer a skip.
- `vendor_pgtest` no longer hides a runtime's own psycopg when the vendored wheel cannot run on that Python (`testing/pgtest_vendor.py`).
- No wall-clock regression tests were added for performance. Call-count diff probes are kept in `performance/` for checking the next claim.
- The 5-sample p95/p95 gate row has no statistical power near 1.5. Recommendation for the gate owner: judge it on ≥30 paired samples. The cap is not changed.

## Open items and owners

| Item | Owner | Status |
|---|---|---|
| Physical USB-boot ChoreBoy acceptance run | Joshua / hardware holder | UNVERIFIED; procedure ready |
| Prebuild fontconfig cache-9 in the ChoreBoy image (platform option 2) | Ops (image owner) | Proposed; app-level fix already removes the per-launch cost |
| Root-level AppArmor audit read during the fontconfig launch | Physical acceptance run | Added to the procedure |
| p50/p50 open/raw ratio is >1.5 in both C and D (parse cost) | Perf owner | Baseline property, not a D regression |
| `edit / raw Qt update` row is bimodal (fails 2/5 runs on both C and D) | Gate owner | Pre-existing flake; not loosened |
| psycopg test connections in m8_2_followup/m8_3c/m8_3d/m8_4/m8_5 lack `client_encoding=UTF8` | Test owner | Test-only; generated code sets UTF8. Not run on SQL_ASCII 9.3.6 |
| Lint dedup: plain tab switch after creating a file outside a refresh trigger | Shell owner | Narrow residual; refresh triggers cover project open, probe, external reload |
| Calculated `percent` columns show the raw value | Program E2 | Display decision |

## Defects found during closure (beyond the ten objectives)

| Defect | Class | Fix | Regression test |
|---|---|---|---|
| Qt resource data freed while still registered (preview child drops/replaces `*_rc` modules without `qCleanupResources`) → native SIGSEGV/SIGBUS on the next icon lookup. Also the source of D's lost 318 tests. | product use-after-free | `6ac0434f` | `test_m5_4_child.py::test_a_purged_resource_module_unregisters_its_pictures` |
| `DataPanel._pin_footer` scanned with `QLayout.itemAt()`. PySide6 6.8 keeps those wrappers alive with the layout, so a garbage-collected panel tree freed a layout item twice. | product double free | `20472c53` | subprocess probe `collected_data_panel.py` (exit −10 before, 0 after) |
| Queued `QTimer.singleShot` in `repair_refs.attach` ran against a disposed session after the form closed | product lifecycle | `c71d55e4` | `test_m7_2b2_repair.py::test_a_form_closed_before_the_rename_check_runs_is_left_alone` |
| Queued focus timer reached a deleted InspectorPane | product lifecycle | `e9b3e84b` | — (guard) |
| Child-process output decoded by locale codec (ASCII under the 3.9 AppRun) → `UnicodeDecodeError` from gsettings, runner, pytest and probe readers on any non-ASCII output | product robustness | `80f94a59` (10 call sites) | `test_shell_theme_workflow.py::test_non_ascii_gsettings_output_does_not_depend_on_locale_codec` (fails before, passes after) |
| Test teardown never ran `DeferredDelete` (deleteLater + processEvents outside an event loop), so widget trees were left for the garbage collector | test isolation | `94d41c5c` | autouse `run_pending_deletes()` |
| 19 py39 unit failures: 3.10-only `write_text(newline=)`, `freecadcmd` rejecting `-s -m pytest` child launches, and `sys.exit()` abort under macOS freecadcmd | test defects / macOS runtime | `ccb9af4c` | per-file runs |
| `vendor_pgtest` psycopg 3.3.4 (≥3.10) shadowed the 3.9 runtime's own psycopg 3.2.13 | test environment | `faad5f4c` | pg93 runs on both runtimes |
| Heartbeat helper ran `[sys.executable, '-c', CODE, path]`. Under AppRun `sys.executable` is the FreeCAD binary, which opens a trailing argument as a document and never runs CODE, so the detach and shutdown process-group tests never saw a beat (Linux and macOS). Found by the Linux integration run. | test defect | `f3a9968e` | the 3 tests themselves: 3 failed before, 10/10 passed after |

## Final verification (eng/program-d-plus @ `9c8847e6`)

Local Mac (Apple Silicon, shared with other sessions, load 6–47):

| Check | Result |
|---|---|
| unit-py311 (`--workers 2`; earlier also `--workers 1`, 884 s) | **pass**: 4968 passed, 54 skipped, 3 xfailed; no native crash |
| unit-py39-pyside6 | **pass**: 4969 passed, 53 skipped, 3 xfailed; no native crash |
| oracle / syntax-py39 / dune | **pass**: 395 passed / 639 files + 453 generated / ok |
| pyright gate | **pass**: 0 errors. Main config 36 errors, same as D; tests config 3, down from 5 at D |
| pg93 (md5-only, server-side rejection check) | **pass**: 96 passed, 0 skipped |
| soak `test_gate_run_holds_the_invariants` (5000 seeds) | **pass** (716 s) |
| fast shard | **pass**: 3075 + 73 passed, 61 skipped (3209 selected; floor raised) |
| perf gate | **timeout**: pre-existing. The 30 s whole-gate wall limit (`PERF_GATE_TIMEOUT_SECONDS`, since `87d088a0`) can't fit the 25-test perf marker (~119 s direct). It times out identically at Program C. **Not changed; owner decision.** |
| integration shard | Was 5 failures, identical at Program C. **3 were a test defect, now fixed (`f3a9968e`)**: the heartbeat helper passed a path after `-c CODE`, which the FreeCAD binary (`sys.executable` under AppRun) opens as a document instead of running the code. They failed the same way on Linux. **Mac after the fix: 98 passed, 2 failed.** The 2 left (`test_project_import_open.py`: `--manifest` rejected by macOS freecadcmd) **pass on Linux**, so they are Mac-environment. |
| integration shard, Linux x86_64 | Cloud image (`.cursor/Dockerfile`, Ubuntu 24.04, AppRun Python 3.11.13) built locally under qemu emulation, because Cursor refused cloud agents (seat limit) on 2026-12-04. At `3a9f2af7`: **95 passed, 5 failed**: the 3 heartbeat tests above, plus 2 RunService REPL tests that hit their 8 s waits under emulation and **pass on rerun** (13 s each). Not rerun on Linux after `f3a9968e`; the defect and the fix are platform-independent. |
| runtime_parity shard, Linux x86_64 (emulated) | 16 passed, 2 failed on load: a plugin formatter timeout and a first `black` import error under qemu (`mypyc classes can't have a metaclass`). **Both pass on rerun.** The exp VM run earlier was 18/18. |
| runtime_parity shard | Mac: 17/18 skip (no `/opt/freecad/AppRun`). **Linux exp VM: 18 passed.** |

Live ChoreBoy production validation (`testing/run_production_validation.py`, cbfarm solo `ecv7` + exp `e9u3`, both released). It recorded git `9c8847e6`, dirty=False, and **passed, exit 0**:

| Gate | Result |
|---|---|
| local dune / syntax / pyright, cp39 package build + verify | pass (9.25 MB, 11 ELF64 bindings) |
| solo V6.5 (Python 3.9.2, PySide2): install, native deps, feature gating, IDE e2e smoke | pass (startup 885 ms); Form Builder `not_applicable` by design |
| exp FreeCAD 1.1.1: install, native deps, feature gating, IDE e2e smoke, form builder + generated app | pass |
| exp form_builder_speed | pass: 174 rows, none over cap. **open/raw ratio 1.17** against the 1.50 cap |

The first production-validation attempt exited 1. Two causes: a busy-farm push timeout to solo, and the exp speed gate contending with ad-hoc shard runs on the same lease. Neither was a product failure. The clean rerun is the result of record.

## Release-candidate readiness

**Verdict: engineering checkpoint ready, conditional on one confirmation and one gate decision, both Joshua’s.**

Satisfied on evidence:
- All ten objectives are resolved, reconciled, or precisely classified.
- Fourteen product defects are fixed, eleven of them with regression tests that fail before the fix.
- Every unit gate on both runtimes completes with no native crash. D's lost tests are recovered, and floors now catch silent loss.
- The permanent production validation passes on live V6.5 and FreeCAD 1.1.1 ChoreBoys.
- Real PostgreSQL 9.3.6 auth was proven.
- No budget or test was weakened.
- The integration shard ran on Linux x86_64 in the cloud image (emulated locally). Every failure is now fixed, passes on rerun, or is a macOS-only `freecadcmd` limit that passes on Linux.

Not yet verified (item 1 is the confirmation; item 3 is the gate decision; none is assumed):
1. **Physical USB-boot ChoreBoy**: procedure in `physical_choreboy_acceptance.md`.
2. ~~Integration shard on its supported Linux lane~~ **Done 2026-12-04** in the cloud image under local emulation (Cursor refused cloud agents). It found one test defect, fixed in `f3a9968e`. A native Cursor-cloud rerun remains optional.
3. **Perf gate**: the whole-gate 30 s wall limit cannot pass on any recorded host since before Program C; the owner chooses the limit.

Release blockers found: none in product code. Program E can start from this branch.

