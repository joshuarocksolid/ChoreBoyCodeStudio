# Local ChoreBoy Dev Setup

This guide explains how to run ChoreBoy Code Studio on a developer machine with
maximum parity to the ChoreBoy production runtime (Python 3.9 + PySide2 +
FreeCAD AppRun).

## Layout

```text
Documents/
  ChoreBoyCodeStudio/                 application repo (`vendor` → symlink)
  ChoreBoyCodeStudio_artifacts/
    .venv-editor/                    optional editor tooling venv (pyright only)
    vendor_py39/                      Python 3.9 bundle (local ~/opt/freecad)
    vendor_py311/                      Python 3.11 bundle (Cloud /opt/freecad)
    vendor_cp39_cache/                cached cp39 tree-sitter wheel downloads
```

`dev_launch_editor.py` probes the selected AppRun SOABI and symlinks
`ChoreBoyCodeStudio/vendor` to the matching artifacts vendor tree before launch.

## Environment comparison

| Aspect | ChoreBoy production | Cursor Cloud / local dev |
|--------|---------------------|---------------------------|
| Python | 3.9.2 (AppRun only) | Cloud `/opt/freecad` is FreeCAD 1.0.2, Python 3.11.13. Cloud `/opt/freecad-1.1` is FreeCAD 1.1.4, Python 3.11.14. `~/opt/freecad` is the Python 3.9 conda prefix (3.9.23 on the cloud image). |
| AppRun | `/opt/freecad/AppRun` | Cloud PySide2 lane is `/opt/freecad/AppRun`. Cloud PySide6 lane is `/opt/freecad-1.1/AppRun`. `./run_dev.sh` still prefers `~/opt/freecad/AppRun` when `FREECAD_APPRUN` and `CBCS_APPRUN` are unset. |
| Qt binding | PySide2 5.15.2 (V6.5); PySide6 6.8.3 on the FreeCAD 1.1 image | Cloud 1.0.2 is PySide2 5.15.15 only. Cloud 1.1.4 is PySide6 6.8.3, with `usr/lib/qt6/uic` and `rcc` 6.8.3. The conda prefix has PySide2 and PySide6, and its shim imports PySide6. |
| Subprocess policy | AppArmor: only `/bin/sh` whitelisted (V6.5); 1.1 denies `/bin/sh` and allows exec of `/opt/freecad/AppRun` | Unrestricted on typical dev machines |
| Source compatibility | Python 3.9 syntax required | Same — see `pyrightconfig.json` |

On the cloud image, run and plugin-host children still use `/opt/freecad/AppRun` when that file exists. `./run_dev.sh --apprun /opt/freecad-1.1/AppRun` changes the editor process. It does not move those children onto FreeCAD 1.1.

See also [`docs/CHOREBOY_RUNTIME_PITFALLS.md`](CHOREBOY_RUNTIME_PITFALLS.md) for cross-project pitfall patterns.

## First-time setup

### 1. FreeCAD AppRun (Python 3.9)

```bash
./scripts/setup_freecad_dev.sh
```

Creates `~/opt/freecad/AppRun` with Python 3.9, PySide2, and FreeCAD.

### 2. Vendor bundle

If you have a legacy `ChoreBoyCodeStudio_artifacts/vendor/` directory:

```bash
./scripts/migrate_vendor_to_py311.sh
```

Then install the ChoreBoy-parity bundle:

```bash
./scripts/setup_vendor_py39.sh
```

For Cloud / Python 3.11 dev:

```bash
./scripts/setup_vendor_py311.sh
```

### 3. Editor tooling venv

```bash
./scripts/setup_venv_editor.sh
```

Creates `ChoreBoyCodeStudio_artifacts/.venv-editor` with the pinned pyright
tooling used by the workspace settings. This venv is for IDE/static-analysis
tools only; do not activate it before `./run_dev.sh`.

### 4. Launch

```bash
./run_dev.sh
```

`run_dev.sh` launches through FreeCAD AppRun, not `.venv-editor`. If a shell
venv is active, the launcher strips virtualenv activation variables before
starting AppRun so FreeCAD does not try to load stale `activate_this.py` files.

## Pyright (static analysis)

```bash
npm install   # once, pins pyright@1.1.414 from package.json
npx pyright
npx pyright -p pyrightconfig.tests.json
```

`pyrightconfig.json` adds FreeCAD `site-packages` to `extraPaths` so `PySide2`
imports resolve. Shipped PySide2 `.pyi` stubs are incomplete for Shiboken
subclasses; the `app` execution environment sets `reportArgumentType`,
`reportAttributeAccessIssue`, `reportCallIssue`, `reportIncompatibleMethodOverride`,
`reportReturnType`, and `reportAssignmentType` to `"none"` so real syntax/import
issues still surface without ~1700 Qt noise diagnostics. Use
`scripts/resolve_pyright_extrapaths.sh` to print the preferred site-packages path
(`~/opt/freecad` py39 when present, else Cloud `/opt/freecad` py311).

## Verification

```bash
./run_dev.sh --probe
```

Expect JSON output with `"is_available": true` and a cp39 SOABI when using
`~/opt/freecad/AppRun`.

Regenerate the shipped stdlib completion index after Python/runtime changes:

```bash
~/opt/freecad/AppRun -c "import os, runpy, sys; root='.'; os.chdir(root); sys.path.insert(0, root); runpy.run_path('scripts/generate_stdlib_api_index.py', run_name='__main__')"
```

Force the Cloud PySide2 runtime (FreeCAD 1.0.2):

```bash
CBCS_APPRUN=/opt/freecad/AppRun ./run_dev.sh --probe
```

Force the Cloud PySide6 runtime (FreeCAD 1.1.4):

```bash
CBCS_APPRUN=/opt/freecad-1.1/AppRun CBCS_QT_API=pyside6 ./run_dev.sh --probe
```

Qt6 `uic` and `rcc` on that image are `/usr/local/bin/cbcs-fb-uic` and `/usr/local/bin/cbcs-fb-rcc`. The matching interpreter is `/usr/local/bin/cbcs-fb-python`. See `AGENTS.md` for the env file those paths are exported from.

## Form builder lanes on Cursor Cloud

`.cursor/environment.json` runs `bash scripts/cloud_setup_screenshot_runtime.sh` on install and `bash scripts/cloud_start_display.sh` on start. The install command is safe to run again. On Linux it defaults `CBCS_RUNTIME_PINS` to `scripts/cloud_runtime_pins.env` when the image did not export it, so a plain pod can run the same command. It leaves FreeCAD 1.1 at `/opt/freecad-1.1` (Python 3.11, PySide6 6.8.3) and a conda Python 3.9 at `~/opt/freecad` that also imports PySide6 6.8.3.

The install writes `/etc/cbcs-cloud.env` and `/usr/local/bin/cbcs-fb-python`. Login shells export that file from `/etc/profile.d/cbcs-cloud.sh`. A non-login shell does not. `testing/run_form_builder_checks.py` reads the env file itself, and uses `/usr/local/bin/cbcs-fb-python` when the variables are unset. An explicit `CBCS_FB_PY311` or `CBCS_FB_PY39` still wins, including a path that does not exist. `--only` fails a gate whose interpreter is missing. The same missing interpreter stays a skip when the gate was not named.

`docker.io` is installed with the rest of the image packages. Start launches `dockerd` when the binary is present and the daemon is not already up. If the daemon cannot run, `--only pg93` fails with `docker unavailable` instead of starting a container. The `postgres:9.3` container it starts uses md5 auth only, with a password generated for that run (see `docs/form_builder/CONTRACTS.md`, PostgreSQL 9.3). The install also puts `psycopg` 3.3.4 and `pg8000` 1.31.5 on the FreeCAD 1.1 prefix and in `~/cbcs_artifacts/vendor_pgtest`. FreeCAD 1.1.4 does not ship those drivers, and the schema helper is a fresh interpreter that only sees the prefix.

```bash
python3 testing/run_form_builder_checks.py --only syntax-py39 pyright dune unit-py311
```

`CBCS_FB_PY311` is `/usr/local/bin/cbcs-fb-python`. `CBCS_FB_PY39` is `~/opt/freecad/bin/python`, the conda interpreter that imports PySide6. The env file sets `npm_config_yes` so the gate's `npx pyright@1.1.410` install does not wait for a prompt. Pyright's test config lists the `cbcs_artifacts` vendor trees so pytest resolves, and it does not list FreeCAD site-packages. `app.qt` is typed as PySide2, and a second site-packages tree that also contains PySide6 makes those two bindings different types (`QtCore.QDate` is not `PySide6.QtCore.QDate`). The gate passes `--pythonpath`, so Qt comes from that one interpreter, which is FreeCAD.app on a Mac and `/usr/local/bin/cbcs-fb-python` on the cloud image. `useLibraryCodeForTypes` is false so pyright uses the `.pyi` files instead of the untyped extension modules. The cloud install adds an empty `py.typed` beside PySide2 and PySide6 when the wheels shipped stubs without that marker.

## Overrides

| Variable | Purpose |
|---|---|
| `CBCS_APPRUN` | Force AppRun path |
| `FREECAD_APPRUN` | Cross-project AppRun override |
| `CBCS_ARTIFACTS_DIR` | Non-default artifacts location |
| `CBCS_VENDOR_PROFILE` | Force `py39` or `py311` vendor tree |
| `CBCS_QT_API` | Force `pyside2` or `pyside6` (also `./run_dev.sh --qt pyside2`). Without it CBCS follows FreeCAD's `PySide` shim, else prefers PySide6, so a prefix with both bindings runs PySide6 unless you pin PySide2 for V6.5 parity |
| `CBCS_TREE_SITTER_SOURCE` | Force `runtime` (image tree-sitter, as on FreeCAD 1.1) or `vendored` |

When using the Python 3.9 vendor tree, `black==24.10.0` requires `click<8.2`
(Python 3.9 cannot import Click 8.2+). `./scripts/setup_vendor_py39.sh` pins
that constraint automatically.

## memfd

Tree-sitter native bindings load through memfd (see `docs/DISCOVERY.md` §4E).
Local conda Python may lack `os.memfd_create`; `app/bootstrap/memfd_shim.py`
installs a libc-backed shim at editor startup so the same code path runs on dev
and ChoreBoy.

## Syntax highlighting troubleshooting

If editor files appear as plain text:

1. Run `./run_dev.sh --probe` and check for ABI mismatch in `status_message`.
2. Ensure `vendor_py39` exists when using Python 3.9 AppRun.
3. Check the status bar for `Syntax highlighting off`.

The Python Console REPL does not use tree-sitter highlighting; only editor tabs do.
