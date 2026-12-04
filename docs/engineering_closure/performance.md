# Lane performance: Program C to D speed regressions (Program D+)

Date 2026-12-03. Mac (Apple M4 Max, 16 cores) shared with other agent lanes; 1-minute load
average during runs 17 to 122 (median about 30 to 37). Probes and raw data:
`docs/engineering_closure/performance/`.

Trees: C = Program C HEAD `7f87654f`. D = Program D HEAD `596f97aa` (detached worktree).
F = D plus this lane's `iter_preorder` change (branch `eng/dplus-perf`).

## What was claimed

Program D's report listed four slower rows, conditions unknown: form realization 32.78 to
47.73 ms, full form opening 54.87 to 73.73 ms, code refresh 6.12 to 7.42 ms, save total
8.09 to 9.89 ms. They map to these rows of `tests/form_builder/perf/harness.py`:
`Realizer.build`, `read + build` (full open), `m5 view code refresh`
(`tests/form_builder/perf/m5_paths.py`), and `save total`. `generate_form_module` is measured too.
The C medians on FreeCAD 1.1 / Python 3.11 (38.9, 61.8, 6.03 and 8.17 ms) match the
claimed C numbers, so the claim came from the speed-gate runtime.

## Method

- Same harness code. `git diff 7f87654f 596f97aa -- tests/form_builder/perf tools testing` is
  empty, so each tree runs its own copy of the same harness functions (`bench_rows.py` calls
  `_realize_rows`, `_open_read_build_row`, `_codegen_and_save`, and the
  `m5 view code refresh` spec from `shell_group`). Defaults are 15 samples and 3 warmups. The
  metric is process CPU p50, as in the gate.
- One independent process per observation. ABBA interleaving (`abba.py`: C D D C, then
  D C C D). `sysctl -n vm.loadavg` is recorded before every run. There are 32 processes per
  tree per row.
- Runtimes: `~/opt/freecad/AppRun` (Python 3.9.23, ChoreBoy parity), and FreeCAD.app
  Python 3.11.14 (the `speed` gate runtime). `QT_QPA_PLATFORM=offscreen` and
  `CBCS_FB_VALIDATE=0` in both.
- Statistics (`analyze.py`): median and p90 of the per-process p50s, a 95% bootstrap CI for
  the difference in medians, the Hodges-Lehmann shift with a CI, and a Mann-Whitney U test.
- Load-independent check: deterministic cProfile call counts per path, collected after
  warmup (`callcounts.py`, `cc_refresh.py`, `ccdiff.py`). The generated module, the `write_ui`
  text and the fixture XML are compared by hash (`gen_out.py`).

## Results: C vs D

| row | C med (3.9) | D med (3.9) | delta, 95% CI | MWU p | C med (3.11) | D med (3.11) | delta, 95% CI | verdict | after-fix med (3.9, F) |
|---|---|---|---|---|---|---|---|---|---|
| Realizer.build | 99.98 | 99.78 | -0.20 [-5.86, +9.07] | 0.83 | 38.90 | 39.48 | +0.59 [-3.53, +4.53] | noise | 97.62 (vs D 95.21 in its own run; CI [-4.6, +12.0], p 0.59) |
| read + build (full open) | 158.85 | 158.56 | -0.29 [-9.60, +9.23] | 0.99 | 61.84 | 63.36 | +1.52 [-6.77, +6.42] | noise | 148.19 (vs 153.57; CI [-15.8, +13.2], p 0.34) |
| m5 view code refresh | 17.44 | 18.15 | +0.72 [-0.25, +1.36] | 0.39 | 6.03 | 5.96 | -0.07 [-0.52, +0.46] | noise | 17.20 (vs 17.35) |
| save total | 24.57 | 24.40 | -0.17 [-1.17, +0.82] | 0.44 | 8.17 | 8.34 | +0.17 [-0.84, +1.11] | noise | 23.24 (vs 24.25; CI [-1.80, +0.30]) |
| generate_form_module | 15.46 | 15.64 | +0.18 [-0.66, +0.80] | 0.75 | 5.10 | 5.40 | +0.31 [-0.53, +0.67] | noise | 14.74 (vs 15.40; CI [-1.20, +0.16]) |

All values are CPU ms. The 3.9 C vs D p95 comparison is in `data/py39_CD`. No p95 delta is
significant (all MWU p above 0.25).

The claimed jumps (+45%, +34%, +21%, +22%) lie far outside every CI. The upper tail on the
shared Mac is wide: on 3.11, C's Realizer.build p90 is 78.65 ms and its full-open p90 is
118.5 ms. So the claimed D values (47.73 and 73.73 ms) are ordinary single-run draws under
a different machine load. **Verdict: none of the four regressions is real.** They are
measurement noise from comparing two single runs taken under unmatched load.

Deterministic evidence, independent of load:

- The Python function-call totals are identical in C and D on every path: realize 269,605,
  full open 434,507, codegen 101,496 and save 147,041. The only listed differences are
  virtual overrides whose function addresses changed; their counts are the same.
- View code refresh makes 102,243 calls in C and 102,220 in D. D adds one
  `project_codegen_options` call. C made three extra lazy shiboken feature imports.
- The generated module (sha256 `4017cf54…`, 114,176 chars), the `write_ui` text and the
  fixture are byte-identical in C and D.
- The `Realizer.build` path runs no function from any file Program D changed. The suspected
  `BehaviorPage.defer` eager mount (500b524b) is not reached by the harness open, because
  `InspectorPane.flush` with no selection is 0.01 ms in both trees.

No commit is responsible, so no bisect was needed.

## Optional improvement (lead request, from the ChoreBoy live lane's profile)

cProfile counts a generator resume as a call. The reported 3,660 `iter_preorder` "calls" are
therefore 6 full walks of the 609-node reference form per `Realizer.build` row: reader
`_form_cell_warnings`, `events._event_keys`, `events._read_events`, `ref_index.rebuild`,
realize `_index_buddies`, and tree `_reapply_document_geometry`. The full-open row makes 11 walks.
Each walk does different per-node work. Caching the preorder per document would need
revision-keyed invalidation on a core structure, a correctness risk for about 1 ms, so it
was not done.

Instead, `UiDocument.iter_preorder` itself was made cheaper. It reads slot names from a
precomputed reversed tuple per kind and pushes each slot's children reversed. It no longer
builds a scratch list per node or goes through the `kind` property. The order is identical:
the prototype asserted the same id sequence, and codegen output is byte-identical (same
sha256).

- Walk microbenchmark, ABBA with 40 processes per tree: 0.17 to 0.11 ms per walk, -37%,
  95% CI [-0.07, -0.06] ms, MWU p 2e-10.
- Calls removed per path: realize -5,496, full open -10,076, codegen and save -916 each.
- Expected saving: about 0.4 ms per `Realizer.build` (6 walks) and 0.7 ms per full open
  (11 walks) on this Mac. Whole-row ABBA cannot resolve a change this small: the CIs are
  wider than ±4 ms under load 30+. The row results are directionally consistent (see the
  after-fix column) but not significant.

The parse phase (`read_ui`) was profiled as well. Time is spread across pyexpat and the SAX
frame-pool callbacks (`end`, `_parse_property`, `data`, `release_xnodes`), with no single
avoidable hotspot. `getattr` is about 4,400 calls per realize, roughly 0.25 ms unprofiled.
Neither was changed.

## Relevance to the open/raw ratio

The `open / raw Qt build` numerator is the `Realizer.build` p95. D's work on that path is
identical to C's (same call counts, and no D-changed code executes on it). So Program D did
not move the ratio. This agrees with the ChoreBoy live lane: 1.53x is 5-sample p95/p95
noise, pooled D+ 1.409 (CI 1.35 to 1.48) against C 1.308. The `iter_preorder` change trims
about 6 walks per open, roughly 1 to 2% of open CPU. It does not move the ratio
meaningfully, and it is not a fix for it. The larger excess over raw is parse (`read_ui`),
which is structural.

## Regression protection

None added. No real regression was found. A test pinning walk counts or call counts would
couple to implementation (`.cursor/rules/test_anti_patterns.mdc`). The call-count diff
probe (`callcounts.py` + `ccdiff.py`) is kept here as a load-independent way to check the
next regression claim.

## Verification

- Engine tests (FreeCAD 3.11, vendor_py311, `-m "not slow"`, `tests/form_builder/engine`
  without `test_ui4_catalog.py`) on F: 3058 passed, 2 failed. Both failures fail identically
  on unchanged D `596f97aa`:
  - `test_generator.py::test_gate_run_holds_the_invariants`: seed 702, FB999 "22".
  - `test_perf.py::test_reordering_a_thousand_siblings_is_one_move`: CPU budget at load 39.
- `test_ui4_catalog.py` passes alone (4 passed) on D and on F. In one big single-process
  run, its QUiLoader test hit a Bus error; that is runner and process-state related, not
  this change.
- `test_generator.py::test_gate_run_holds_the_invariants` passes on Program C `7f87654f`
  (1 passed). So the seed 702 failure is a Program D correctness regression. It is outside
  this lane and is not caused by the `iter_preorder` change, because it fails identically on
  D without the change. The commit was not bisected; one run takes about 13 minutes at
  this load.
- qtside realize and outline suites (`test_m43c_realize`, `test_realize*`,
  `test_outline_*`, `test_m47_l2_outline`, `test_m7_7_outline_names`) and
  `tests/form_builder/perf/test_budgets.py` on F: 129 passed, 1 skipped
  (`CBCS_FB_SCREENSHOT_DIR` not set).
- `npx pyright app/features/form_builder/engine/ui4/document.py`: 0 errors.
