# Physical ChoreBoy acceptance procedure (Program D+ cumulative branch)

Status: **the cumulative branch (eng/program-d-plus and its lanes) is UNVERIFIED on physical hardware.**
Every ChoreBoy result so far came from cbfarm VM leases (`solo` V6.5, `exp` FreeCAD 1.1.1). The lane
`choreboy_live` had no USB-boot ChoreBoy. Nothing below has been run on hardware; it is a procedure, and
its expected values are VM values (see `choreboy_live.md`) plus the repo's own caps.

## 1. Prerequisites

- One physical USB-boot ChoreBoy of each release you ship to: V6.5 (PySide2, Python 3.9) and EXP
  (FreeCAD 1.1.1, Python 3.11, PySide6). Form Builder is PySide6-only, so the form-builder rows apply to EXP.
- Console or SSH access as the `default` user (no root needed), a USB stick for the payload and for results.
  Record: `uname -a`, `cat /etc/os-release`, `lscpu | head -20`, `free -m`, `/opt/freecad/AppRun` hash,
  whether `$HOME` persists across reboot (matters for the fontconfig cache, see `choreboy_live.md`).
- Machine idle: nothing else running; `cat /proc/loadavg` first value below 0.5 before and after each timing run.
  Do not use a machine with power saving or thermal limits active; write the CPU governor if readable.
- A Mac or Linux build host with the branch checked out at the SHA under test (`git rev-parse HEAD`), plus
  `python3`, `pip`, `zip`.

## 2. Build the payload from the branch

On the build host, from the repo root (no interactive version prompt):

```bash
git rev-parse HEAD > /tmp/physical_sha.txt          # record the SHA you test
python3 testing/run_production_validation.py --local-gates --build-package \
  --version-tag 0.0.0-physical --output-dir ./physical_gate_local --json ./physical_gate_local/report.json
```

This runs dune, syntax-py39 and pyright, builds the cp39 package with `package.py` logic, and verifies
the ELF64 x86-64 `cp39` native-binding contract (it rejects a cp311 binding). Expected: every local gate
`pass`, the archive under its email budget, VM targets `blocked` (no leases; that is expected here).
The zip is under `physical_gate_local/` (password `rsd`, as the gate unzips with `-P rsd`).
Also produce the source tarball used by the speed harness (same as the gate):

```bash
tar --exclude=__pycache__ --exclude='*.pyc' -czf cbcs_speed_src.tar.gz \
  app tools/form_builder_speed.py run_editor.py run_form_preview.py run_schema_helper.py \
  tests/form_builder tests/support tests/unit testing pyproject.toml
```

Extract the guest gate script on the build host (it is embedded in the validation tool):

```bash
python3 -c "import testing.run_production_validation as m; open('guest_gate.py','w').write(m._GUEST_GATE_SCRIPT)"
```

Copy to the USB stick: the zip, `cbcs_speed_src.tar.gz`, `guest_gate.py`, and `docs/engineering_closure/choreboy_live/{open_ratio_probe.py,fc_first_paint.py,fc_probe.sh,fc_probe2.sh}`.
Record `sha256sum` of every file on both sides.

## 3. Commands on the physical machine

Use the EXP unit for form-builder rows. All timing runs use `QT_QPA_PLATFORM=offscreen` as the gate does;
GUI rows use `DISPLAY=:0`.

```bash
M=/media/<usb>                       # mount point of the stick
mkdir -p ~/FreeCAD/phys && cd ~/FreeCAD/phys
rm -rf pkg src out; mkdir pkg src out
unzip -P rsd -oq $M/*.zip -d pkg
tar -xzf $M/cbcs_speed_src.tar.gz -C src
VDIR=$(find pkg -type d -path '*/payload/vendor' | head -n 1)

# 3.1 Guest gate (the same script the VM gate runs)
cp $M/guest_gate.py .
CBCS_GATE_TARGET=exp CBCS_GATE_PKG_ROOT=$PWD/pkg CBCS_GATE_OUT_DIR=$PWD/out CBCS_GATE_SHOTS=1 DISPLAY=:0 \
  /opt/freecad/AppRun -c "import runpy; runpy.run_path('guest_gate.py', run_name='__main__')" </dev/null
# V6.5 unit: CBCS_GATE_TARGET=solo (Form Builder is intentionally disabled there)

# 3.2 Speed harness, production-gate configuration, repeat 5 times, record each result
for i in 1 2 3 4 5; do
  echo SPEED_LOAD_START=$(cut -d' ' -f1-3 /proc/loadavg)
  QT_QPA_PLATFORM=offscreen CBCS_SPEED_VDIR="$VDIR" /opt/freecad/AppRun -c \
   "import os,sys,runpy; sys.path.insert(0,'$PWD/src'); vd=os.environ.get('CBCS_SPEED_VDIR',''); vd and sys.path.append(vd); sys.argv=['form_builder_speed.py','--profile','choreboy','--samples','5','--warmup','1','--json','$PWD/out/speed_$i.json']; runpy.run_path('$PWD/src/tools/form_builder_speed.py', run_name='__main__')" </dev/null > out/speed_$i.txt 2>&1
  echo SPEED_LOAD_END=$(cut -d' ' -f1-3 /proc/loadavg) rc=$?
done

# 3.3 Statistical ratio probe (>= 30 interleaved pairs; 3 runs of 60), for a confidence interval
for i in 1 2 3; do
  QT_QPA_PLATFORM=offscreen /opt/freecad/AppRun -c "import sys,runpy; sys.path.insert(0,'$PWD/src'); sys.argv=['p','--root','$PWD/src','--out','$PWD/out/ratio_$i.json','--pairs','60','--warmup','8','--label','phys_$i']; runpy.run_path('$M/open_ratio_probe.py', run_name='__main__')"
done

# 3.4 Fontconfig cold/warm (cold = first run after boot, before anything wrote a cache)
cp $M/fc_first_paint.py $M/fc_probe.sh $M/fc_probe2.sh . ; sh fc_probe.sh $M > out/fc_part1.txt 2>&1; sh fc_probe2.sh > out/fc_part2.txt 2>&1
```

(Edit `fc_probe.sh` `D=` to the stick path if not copied to `/mnt/cbprobe/incoming/dplus`; it needs
`$D/fc_first_paint.py`.) Reboot once between 3.4 runs to test whether `~/.cache/...` survives a boot.
Then drive the real app once by hand: launch the installed CBCS from the desktop entry, open the sample
Form Builder form (EXP), edit a widget, save, close; capture a screenshot of each step.

## 4. Expected outputs and pass thresholds

| item | pass |
|---|---|
| local gates (dune, syntax-py39, pyright, package, ELF64/cp39) | all `pass` |
| guest gate JSON `guest_gate_exp.json` | every check `pass`; `form_builder_and_generated_app` and `ide_e2e_smoke` pass; no `fail` |
| speed harness rc | 0 in 5 of 5 runs; `open / raw Qt build` verdict `pass` (ratio at most **1.50x**, do not loosen); every `fail` row reported |
| `open / raw Qt build` (gate metric) | VM reference 1.23 to 1.37 (9 of 9 runs, 5-sample config) |
| ratio probe (3.3) | pooled p95/p95 with 95% CI upper bound below 1.50; also report p50/p50 (VM: 1.62 to 1.69, over 1.5 on both Program C and D+; a known baseline property, so judge hardware against the VM number, not against 1.5) |
| `Realizer.build` absolute | the 90 ms contract is mac-only; VM reference p50 about 40 ms CPU. A hardware value above 2x the VM value is a finding |
| `edit / raw Qt update` | known flaky on the VM (0.58 to 2.27, fails also on Program C); record all 5 values, count fails, do not treat a single fail as a regression |
| cold fontconfig | record families() time cold vs warm and rc; VM stock: 1.7 to 1.9 s every launch, with an app-level cache 0.009 s |
| suites | the in-guest checks above are the live suites. The unit/integration shards (`python3 testing/run_test_shard.py fast`, `integration`, `runtime_parity`) run from a dev checkout with `~/opt/freecad/AppRun`; if you also run them on the physical unit, the pass bar is the checkpoint numbers in `docs/TESTS.md` section 5 (0 failures) |

## 5. Evidence to capture and return

Return one directory (zip, 20 MB or less) containing: `physical_sha.txt`, file hashes, hardware record
(section 1), `out/guest_gate_*.json`, `out/speed_*.json` and `.txt`, `out/ratio_*.json`, `out/fc_part*.txt`,
`/proc/loadavg` before and after each run, `dmesg | tail -50` (or `journalctl -k` if readable) after the run,
`~/.xsession-errors` tail, `ls -la ~/.cache ~/.cache/fontconfig ~/.cache/FreeCAD`, screenshots from the manual
drive, and a one-line statement of whether `$HOME` persisted across reboot. Do not include customer data
or credentials.

## 6. Hardware-only versus VM difference

Run the same payload, same SHA, the same scripts on a freshly leased cbfarm `exp` (the VM reference), the same day.
Then compare:

- If ratios, phase times and cold fontconfig timings agree within the VM's own run-to-run spread
  (open/raw 1.23 to 1.58 across single runs; open CPU p50 40.2 to 40.6 ms), there is no hardware difference.
- A result is **hardware-only** when it fails on the physical unit across the 5 repeats and the 3 probe runs, while the
  VM passes the same repeats at the same SHA: candidates are CPU frequency scaling or thermal limit
  (compare `raw p50` first: if the raw Qt baseline moved by the same factor the ratio is unchanged and the cause is the machine, not the code),
  real GPU/X11 paths (`xcb` real display versus offscreen; compare the screenshots), the real AppArmor profile
  or fontconfig cache-9 availability, USB-boot storage speed (cold import and first launch), and persistence of `$HOME`.
- A result is **a code or VM-shared problem** when the VM at the same SHA fails the same way.
- Always attribute with the phase split (parse, build, raw) from `open_ratio_probe.py`: a slower `raw` with the same
  parse and build ratio points to hardware; a changed parse or build share points to code or Python version.
- Re-run the failing item once after reboot and once after 5 minutes idle before reporting; a single slow run is not a finding.
