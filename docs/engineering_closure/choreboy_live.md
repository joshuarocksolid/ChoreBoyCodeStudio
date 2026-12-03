# Lane choreboy_live: live ChoreBoy evidence (Program D+)

Lease: cbfarm `exp` (ChoreBoyExp, FreeCAD 1.1.1, Python 3.11.14, PySide6 6.8.3, 2 vCPU,
Intel Xeon 6975P-C VM), env id **e3le**, 2026-12-03. Released (`e3le: removed`).
Trees measured on the SAME lease, interleaved by process:
D+ = eng/program-d-plus 596f97aa, C = Program C HEAD 7f87654f.
Form Builder needs PySide6, so the live ratio row can only run on `exp`, not `solo`.
No product code changed. Probes and raw data are in `docs/engineering_closure/choreboy_live/`.

## Task 1: `open / raw Qt build` ratio

What the row is (`tests/form_builder/perf/harness.py:3719`, `stats.py:34`): `Realizer.build` row
(FormSession.open + Realizer(...) + build, 300-widget reference form, process CPU time p95)
divided by `raw Qt build and show` p95 (PySide6 construct + show + processEvents), cap 1.5x.

### A. The production-gate configuration (tools/form_builder_speed.py --profile choreboy --samples 5 --warmup 1)

This is exactly what `run_production_validation.py --with-speed` runs (line 975). Nine runs, alternating trees:

| run | D+ open/raw | C open/raw | D+ edit/raw | C edit/raw |
|---|---|---|---|---|
| g1/h1 | 1.274, 1.262 | 1.368 | 2.014, 1.878 | 1.921 |
| h2 | 1.268 | 1.336 | 0.931 | 0.792 |
| h3 | 1.343 | 1.249 | 0.882 | 2.269 |
| h4 | 1.235 | 1.347 | 0.579 | 0.928 |

`open / raw` passed in 9 of 9 runs: D+ 1.235 to 1.343 (median 1.268), C 1.249 to 1.368.
1.53x did NOT appear in this configuration. Raw data: `data/gate/*.txt|json`.
Side finding: `edit / raw Qt update` is bimodal (0.58 to 2.27) and failed in 2 of 5 D+ runs and
2 of 4 C runs. It is the flaky row in this gate, and it fails on Program C too (so not a D regression).

### B. Paired, interleaved probe (`open_ratio_probe.py`)

Method: CPU-time (`process_time`, gc off in the clock, cleanup outside), alternating open/raw order
per pair, 8 warmup pairs, 3 rounds per tree (40 + 60 + 60 = 160 pairs per tree), trees alternated
D+, C, D+, C. First-ever open in each process (cold: Qt/font init) is recorded separately
(about 1.8 s; excluded by warmup). Bootstrap 10k resamples for 95% CI. Script `analyze.py`.

| tree | n | open p50/p95 ms | raw p50/p95 ms | p95/p95 (gate definition) | 95% CI | p50/p50 | 95% CI |
|---|---|---|---|---|---|---|---|
| D+ | 160 | 40.6 / 44.2 | 24.1 / 31.4 | **1.409** | 1.350 to 1.479 | 1.685 | 1.651 to 1.711 |
| C | 160 | 40.2 / 42.3 | 24.7 / 32.3 | **1.308** | 1.287 to 1.364 | 1.624 | 1.616 to 1.657 |

Per-run p95/p95 (n=40, 60, 60): D+ 1.43, 1.58, 1.53; C 1.30, 1.64, 1.60. So single runs of 40 to 60
pairs reach 1.53 to 1.64 on BOTH trees: the 1.53x seen by Program D reproduces as a sample of that
noise, not as a D property. Wall-clock p95/p95: D+ 1.23 (CI 1.19 to 1.30), C 1.17.

Verdicts:
- Does 1.53x reproduce? Only as single-run noise (D+ run 3 = 1.53, run 2 = 1.58). Pooled D+ is 1.41.
- Over the 1.5x cap with statistical confidence on the gate metric (p95/p95)? **No.** Pooled upper CI 1.479 < 1.5.
  The gate metric is unstable at this sample size: its denominator is a p95 of a heavy-tailed raw
  build (p50 24 ms, p95 31 ms), so it swings 1.43 to 1.58 between identical runs.
- On the median (p50/p50) the ratio IS over 1.5 with confidence (D+ 1.69, CI 1.65 to 1.71), but it
  is equally over on Program C (1.62). That is a pre-existing property of the baseline, not caused by D.
- D+ vs C: D+ open is 0.38 ms slower at the median (CI 0.16 to 0.56 ms, about 1%): statistically
  detectable, practically nothing. Raw baselines match (24.1 vs 24.7 ms).

### C. Attribution of the open time (D+, p50 CPU ms, unprofiled timers; C identical within 0.1 ms)

| phase | ms | share of 40.6 |
|---|---|---|
| parse (`read_ui`: XML parse + lower to UiDocument) | 10.6 | 26% |
| session construct + diagnostics publish | 0.9 | 2% |
| `Realizer(...)` ctor | 0.03 | 0% |
| `Realizer.build` (create + fill 300 widgets, layouts) | 28.8 | 71% |
| raw Qt build+show (the denominator) | 24.1 | |

Excess over raw = 16.5 ms = parse 10.6 + session 0.9 + (build 28.8 - raw 24.1 = 4.7). The parse phase
is the largest single excess item. cProfile (8 opens, ms per open, both trees alike):
`tree._construct` 11.2 ms self (300 calls, the Qt widget creation itself), `getattr` 5.0 ms (5700 calls),
reader `end` 3.4 ms (2298), `document.iter_preorder` 3.4 ms (3660 calls), `isinstance` 3.1 ms,
`dict.get` 2.9 ms, pyexpat Parse 2.5 ms, `ref_index._edges` 2.0 ms (609), `reader._lower_property_widget` 1.6 ms.
Proposed code fixes (perf lane owns the code, nothing changed here): (1) cut the repeated
`iter_preorder` walks (3660 calls for 300 widgets, about 12 per widget) with one cached pass,
(2) audit the callers of the 5700 `getattr` calls (19 per widget) in `_construct`/`apply_entry` for cacheable lookups,
(3) lower `_lower_box`/`_place_box_child` allocations in the reader. Parse alone at 10.6 ms is 26% of open.
Open budget on this VM is about 40 ms against 90 ms Mac-only absolute (`Realizer.build ... absolute budget is mac-only`).

Do not loosen the cap. Recommendation to the gate owner: judge the ratio on a larger paired sample
(at least 30 interleaved pairs per run, as in the probe) or on the median of per-run ratios, because
a 5-sample p95/p95 ratio has no statistical power at the 1.5 threshold. This is a measurement note, not a change.

## Task 2: cold fontconfig on ChoreBoy EXP

The repo, docs/probes and git log contain no prior fontconfig note (searched `docs`, `testing`, `.cursor`,
`git log --grep=fontconfig`). Findings are all from this lease. Probes: `fc_first_paint.py`,
`fc_probe.sh` (env-level cases, 1 to 7) and `fc_probe2.sh` (in-process cases), data in `data/fc`.

Mechanism (all measured):
1. The bundled fontconfig is 2.14 (`/opt/freecad/usr/lib/libfontconfig.so.1.14.0`) and wants `*-le64.cache-9`.
   `/var/cache/fontconfig` (root, 222 files) holds only `cache-3`, `-4`, `-7` from the Debian 11 system
   fontconfig 2.13.1. FC_DEBUG=16 shows `cache fallbacks to: /<uuid>-le64.cache-9 (dir: /usr/share/fonts/...)`
   for every font dir: no usable cache.
2. The only per-user cache path is `~/.cache/fontconfig` (exists, empty, owned by default). The freecad
   AppArmor profile (`/etc/apparmor.d/opt.freecad.usr.bin.freecad`) allows `/home/*/.cache/fontconfig/* r`
   only (read, no write), and `/var/cache/fontconfig/** r`. A confined write test confirmed:
   `~/.cache/fontconfig` DENIED, `/var/cache/fontconfig` DENIED, `~/.cache` DENIED, `~/.fontconfig` absent.
   Writable: `~/.cache/FreeCAD` (rwk), `/tmp`, `/dev/shm`, `~/FreeCAD`, other `~/[a-zA-Z0-9]*` paths.
3. So every confined Qt launch rescans all 1093 fonts and never persists a cache. It is cold on EVERY
   launch, not only the first.
4. `AppRun` forces `FONTCONFIG_FILE=/etc/fonts/fonts.conf` and `FONTCONFIG_PATH=/etc/fonts` in the child
   (seen via `os.environ` inside AppRun), so a launcher or desktop-file env override is ignored.
   Setting the variable in-process (before the first font use) works.

Timings (offscreen not used: real xcb on :0, QApplication + QFontDatabase.families() + widget show + grab; 149 families):

| case | wall (s) | families() (s) |
|---|---|---|
| stock, first ever launch | 2.48 | 2.19 |
| stock, launches 2 and 3 ("warm") | 1.88, 1.88 | 1.72, 1.73 |
| stock + FC_DEBUG=16 | 1.88 | 1.73 |
| in-process `XDG_CACHE_HOME=~/.cache/FreeCAD`, cold (writes 81 cache-9 files, 2.1 MB) | 1.89 | 1.74 |
| same, warm (3 runs) | 0.16 to 0.165 | 0.009 |
| in-process `FONTCONFIG_FILE` = include system conf + `<cachedir>` under `~/FreeCAD/...`, cold / warm | 1.89 / 0.163 | 1.74 / 0.009 |
| env-level `FONTCONFIG_FILE` (overridden by AppRun): cold and "warm" | 1.88, 1.88 | no effect, no cache written |
| minimal conf (2 font dirs, 13 families), cold / warm | 0.158 / 0.152 | 0.006 / 0.001 |
| read-only prebuilt cache dir (copied from the warm cache, no writable cachedir), 2 runs | 0.163, 0.167 | 0.009, 0.010 |

So a working cache removes about 1.72 s per launch (wall 1.88 s to 0.16 s, 91%). No launch failed (rc 0
everywhere); the "first launch failing" symptom did not reproduce on EXP e3le. The 0.6 s extra on the very first
launch is page cache. Not measured: any physical machine, and whether a USB-boot ChoreBoy persists `$HOME`
between boots (if it does not, the cache would be cold once per boot, 1.8 s).

### Remediation options (ranked; none applied to any image or AppArmor profile)

1. **App-level cache redirect (recommended now).** Before CBCS imports PySide6, set in-process
   `os.environ["FONTCONFIG_FILE"]` to an app-written fonts.conf that `<include>`s `/etc/fonts/fonts.conf`
   and adds `<cachedir>` under `~/.cache/FreeCAD/fontconfig` (a path the profile already lets freecad write).
   Changes: CBCS launcher code only (about 15 lines) plus a small generated conf under the same dir.
   Measured gain 1.72 s per launch after one 1.8 s cold build. AppArmor impact: none (uses an existing
   `rwk` grant); the cache is a user-writable mmapped file parsed by fontconfig, same trust as the
   existing `~/.cache/FreeCAD` data; create the dir mode 0700 and do not honor an inherited
   FONTCONFIG_FILE. Approver: CBCS owner (Joshua) for the code. Rollback: remove the 15 lines and
   `rm -rf ~/.cache/FreeCAD/fontconfig`. Limit: only CBCS processes, not FreeCAD itself.
2. **Image build step: pre-build `cache-9` into `/var/cache/fontconfig` with the bundled fontconfig, as root.**
   Fixes FreeCAD and every Qt app on the machine, no profile change (the profile already has
   `/var/cache/fontconfig/** r`). Security: root-owned, tamper needs root, strictly better than option 1.
   Cost: an image rebuild and release. Approver: ChoreBoy image owner / release manager (platform).
   Rollback: delete the cache-9 files (harmless; falls back to scan). Fragile if fonts change after build
   (mtime check then rescans).
3. **Ship a prebuilt read-only cache in the CBCS payload** (cache dir listed first in the app fonts.conf).
   Measured to work (0.163 s) when font dir mtimes match; silently falls back to cold on a different
   image. Use only as a seed for option 1. Security: a binary the payload signature must cover.
   Approver: CBCS owner. Rollback: remove the cachedir line.
4. **Restrict the app font set** with a minimal conf (2 dirs: 0.158 s cold). Changes which fonts user forms
   can use, so it is a product decision. Approver: product owner. Rollback: remove conf.
5. **Edit the freecad AppArmor profile** to allow `/home/*/.cache/fontconfig/** rwk`. Works, but widens a
   confinement profile for all freecad children; needs security review, a profile reload on every
   machine, and has no upside over options 1 and 2. Approver: security and platform owner.
   Rollback: restore `.cb_bak` profile and reload. Not recommended.

### Option 1 implemented and verified (lease e1z4, exp, released)

Code (the one authorized product change in this lane): `app/bootstrap/fontconfig_cache.py`
(`activate()`), called first thing after logging setup in `run_editor.main()` and at the top of
`run_form_preview.py` (the preview child, the only other process that creates a QApplication; `run_runner.py`,
`run_plugin_host.py` and `run_schema_helper.py` create none). It writes
`~/.cache/FreeCAD/fontconfig/fonts.conf` (`<cachedir>` there plus `<include ignore_missing>` of `/etc/fonts/fonts.conf`),
atomically via temp file + `os.replace`, only when the content differs, dir mode 0700, and sets
`os.environ["FONTCONFIG_FILE"]`. It acts only when `FONTCONFIG_FILE` is exactly the AppRun default
`/etc/fonts/fonts.conf` (unset or any other value is left alone), on Linux, with the system conf present and the
dir writable. Any error leaves the environment untouched and logs one warning. Unit test:
`tests/unit/bootstrap/test_fontconfig_cache.py` (5 cases, passing; whole `tests/unit/bootstrap` 132 passed).

Live proof, same lease, xcb on :0, QApplication + `QFontDatabase.families()` + show/grab (`fc_verify.sh`, `fc_verify.py`):

| case | wall (s) | families() (s) |
|---|---|---|
| before (stock), launches 1/2/3 | 2.63 / 1.96 / 1.90 | 2.36 / 1.81 / 1.75 |
| after, cold (no cache dir) | 2.07 | 1.80 |
| after, warm, launches 1/2/3 | 0.229 / 0.184 / 0.185 | 0.017 / 0.009 / 0.012 |

Warm launch is about 1.7 s faster (wall 1.9 s to 0.185 s, about 90%). The cold launch is unchanged and builds the cache once.
The sorted `QFontDatabase().families()` list was identical in all 7 launches (149 families, byte-equal JSON).
Files written since the start of the run: only 82 files under `~/.cache/FreeCAD/fontconfig/` (81 `cache-9` + `fonts.conf`, 2.1 MB),
plus Python bytecode in the pushed tree and the session's own `.xsession-errors`; nothing under `/var/cache`, `/tmp`, `~/.cache/fontconfig`.
All launches exited 0 under the confined AppRun. AppArmor denial log: NOT directly checked: `dmesg` is
restricted (`dmesg_restrict=1`), `/var/log/{kern.log,audit,syslog}` and the kernel journal are unreadable to the default user.
The indirect evidence is that every confined write succeeded and none landed outside the granted directory. A root-level audit
read of one launch is recommended for the physical acceptance run.

## Task 3

See `physical_choreboy_acceptance.md`. The cumulative branch is UNVERIFIED on physical hardware.

## Evidence index

- `choreboy_live/open_ratio_probe.py`, `ratio_run.sh`, `gate_speed.sh`, `analyze.py`, `data/*.json`, `data/gate/*`
- `choreboy_live/fc_first_paint.py`, `fc_probe2.sh`, `data/gate/fcdbg_default.out` (FC_DEBUG output)
- Lease e3le: leased 2026-12-03 22:45Z, ttl 3h, released.
