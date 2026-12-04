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
| D+ | see "Final verification" | engineering closure (this ledger) | see below |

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

<!-- LANE-RESULTS-PENDING: native_crashes, py39_unit_failures, final verification -->
