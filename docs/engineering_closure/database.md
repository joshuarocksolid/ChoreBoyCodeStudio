# Program D+ lane `database`: PostgreSQL 9.3 failures and password auth

Branch `eng/dplus-db`, base `596f97aa` (Program D HEAD). Date 2026-12-03.

## Server version

No PostgreSQL 9.3.6 image can run here. `postgres:9.3.6` on Docker Hub is a
schema-1 manifest, and Docker 29 / containerd 2.1 refuse to pull it
("media type application/vnd.docker.distribution.manifest.v1+prettyjws is no
longer supported"). The shared server `pg936` on 127.0.0.1:5435 is
`pg93-arm64:9.3.25` (`postgres --version` → 9.3.25), despite its name. The gate
image `postgres:9.3` is also 9.3.25. Both are on the same wire protocol and the
same md5 login as 9.3.6. Running on a real 9.3.6 would need a ChoreBoy (cbfarm `pg`)
or a source build.

## Goal A: the `_driver()` failures

How they were reproduced: I ran each pg93 file through the gate's own payload
(`run_form_builder_checks._pytest_in_runtime`, marker `pg93`, `vendor_pgtest` on
the path, `-vv --tb=long`) against `pg936`, once on each runtime:

| Runtime | Result at 596f97aa |
| --- | --- |
| FreeCAD 1.1 Python 3.11 (`gate_pg93` runtime) | All files pass. The gate itself (`--only pg93`) passes: 89 passed, 2 skipped |
| `~/opt/freecad/AppRun` Python 3.9.23 (PySide6) | 27 failed |

Only three tests go through `_driver()` and fail, on every run (3 of 3 repeats).
They also fail when run together. A fourth `_driver()` failure did not reproduce.
The nearest match is `test_m8_1_pg93::test_a_bad_password_is_auth[psycopg]`, from
the psycopg-on-3.9 class below.

| Test id (at 596f97aa) | Classification | Resolution | Evidence |
| --- | --- | --- | --- |
| `test_m8_2_pg93::test_statements_execute_on_postgres` | Test defect | `_driver(driver)` is parametrized over psycopg and pg8000. Rows are compared as `tuple(row)` | py39: `assert ['INV-PG', 'hello'] == ('INV-PG', 'hello')` |
| `test_m8_3a_pg93::test_lookup_story_on_postgres` | Test defect | Same fix. The product module is pinned with `_CBCS_DRIVERS = (driver,)` | py39: `assert ['gone', 'Still old'] == ('gone', 'Still old')` |
| `test_m8_3b_pg93::test_lines_round_trip_on_postgres` | Test defect | Same fix | py39: `assert ([2, 'fresh'],) == [(2, 'fresh')]` |
| 24 `[psycopg]` cases in m8_1, m8_2_followup, m8_3c, m8_3d, m8_5, m8_6 and resilience | Environment constraint | `tests/form_builder/conftest.py` skips a pg93 case whose `driver` param names a wheel with a declared `Requires-Python` this interpreter does not meet. Reason: "psycopg 3.3.4 requires Python >=3.10; this runtime is Python 3.9.23" | `ImportError: cannot import name 'TypeAlias' from 'typing'`. `vendor_pgtest/psycopg-3.3.4.dist-info/METADATA`: `Requires-Python: >=3.10` |

Cause: `_driver()` chose psycopg whenever it imported and fell back to pg8000
only otherwise. Under the 3.11 gate, pg8000 never ran these five tests, which
breaks the contract "psycopg and pg8000 each run the pg93 suite" (CONTRACTS.md).
Their assertions had also come to depend on psycopg's tuple rows. On 3.9,
psycopg cannot import, so the same tests took the pg8000 branch, which returns
lists. The product code is not at fault: on pg8000 the generated module saved,
reloaded and reported correctly, and only the tests' own row comparisons failed.
There is no SIGPIPE or AppRun import fault in this set.

The skip is narrow. It fires only when the installed wheel's metadata excludes
the running Python. A broken or missing install still fails, and the 3.11 gate
never skips psycopg.

## Goal B: password-authenticated 9.3

The six auth-rejection cases:

- `test_m8_1_pg93::test_a_bad_password_is_auth[psycopg|pg8000]`
- `test_m8_6_pg93::test_auth_unreachable_and_missing_database[psycopg|pg8000]`
- `test_program_d_db_resilience::test_live_pg_wrong_password_then_retry_succeeds[psycopg|pg8000]`

Changes to `gate_pg93` (permanent; `--only pg93`):

- `initdb --auth=md5` through `POSTGRES_INITDB_ARGS`. pg_hba as observed:
  `local all all md5`, `host 127.0.0.1/32 md5`, `host ::1/128 md5`,
  `host all all all md5`. It has no `trust` line.
- The password is `secrets.token_urlsafe(24)`, made for each run. It reaches
  Docker through `-e POSTGRES_PASSWORD` / `-e PGPASSWORD` with the value only in
  the child environment, never on an argv. It is redacted from gate detail and
  log text. It is never written to the repo.
- The readiness check is a password login over TCP. The temporary init
  server listens on the socket only, so this also waits out the entrypoint's
  restart.
- Before the tests, the gate requires a password-less login to be refused on
  the socket and on TCP.
- After the tests, it requires the server's own log to contain more
  `password authentication failed for user` lines than before. The count is
  reported.

The tests now check where the rejection came from
(`tests/form_builder/engine/pg93_support.server_auth_rejection`):

- pg8000 must carry the server ErrorResponse `S=FATAL`, `C=28P01|28000`.
- psycopg must report SQLSTATE 28P01/28000. libpq 18 drops the SQLSTATE for
  9.3 md5, so the fallback is the server text
  `FATAL:  password authentication failed for user` together with
  `pgconn.used_password`.
- m8_6's helper reply drops the driver error. Before it trusts `kind == "auth"`,
  a child process proves that the server rejects that same password.

Product code is unchanged, so its AppArmor assumptions are unchanged. The gate
uses Docker only on the developer or cloud host.

## Verification

| Command | Result |
| --- | --- |
| `python3 testing/run_form_builder_checks.py --only pg93` at 596f97aa | pass, 89 passed, 2 skipped, 303 s |
| The same command after this lane | pass: "94 passed, 2 skipped, 5439 deselected in 107.76s; PostgreSQL 9.3.25 md5-only, 8 logins rejected by the server" |
| The six auth cases against a trust-auth `postgres:9.3` (negative control) | 6 failed, as they should. m8_1: "expected the server to reject a bad password". m8_6: the probe exits with "server accepted a wrong password". Resilience: "DID NOT RAISE CbcsConnectionError" |
| Every pg93 file on Python 3.11 against pg936 | all pass |
| Every pg93 file on the 3.9 AppRun against pg936 | 0 failed. 43 psycopg cases skipped with the Requires-Python reason. All pg8000 cases pass |

The eight rejections are 2 (m8_1) + 2×2 (m8_6 probe and product) + 2 (resilience).
The 2 skips are `test_live_pg_restricted_role_permission_denied_recovers_transaction`,
which needs `CBCS_PG_RESTRICTED_USER` / `CBCS_PG_RESTRICTED_PASSWORD`. The gate
does not create that role yet.

## Data created and removed

- Database `cbcs_dplus_db_repro` on `pg936`, commented `lease=run owner=claude/dplus-db`. Dropped. A count afterwards was 0.
- Two gate containers (`postgres:9.3`, `dev.lease=run`, tmpfs data). `docker rm -fv` ran in the gate's `finally`.
- One negative-control container (`postgres:9.3`, trust, `dev.lease=run`, tmpfs). Removed by an EXIT trap.
- `docker ps -a --filter label=dev.checkout=<worktree>` was empty at the end. The DSN files in the scratch directory were deleted.
