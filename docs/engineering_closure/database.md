# Program D+ lane `database`: PostgreSQL 9.3 failures and password auth

Branch `eng/dplus-db`, base `596f97aa` (Program D HEAD). Date 2026-12-03.

## Server version

Docker cannot run a real 9.3.6: `postgres:9.3.6` is a schema-1 manifest that
Docker 29 / containerd 2.1 refuse. `pg936` (127.0.0.1:5435) and the gate's
`postgres:9.3` are both 9.3.25. A real 9.3.6 runs on the cbfarm ChoreBoyExp
golden (template `exp`, net1 77.77.77.1:5432):
`PostgreSQL 9.3.6 on x86_64-unknown-linux-gnu, compiled by gcc (GCC) 4.1.2 20080704 (Red Hat 4.1.2-52), 64-bit`.
It ships with `trust` for every user and every database is `SQL_ASCII`. See
"Real 9.3.6 on a ChoreBoy" below.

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
| 24 `[psycopg]` cases on 3.9 (m8_1, m8_2_followup, m8_3c, m8_3d, m8_5, m8_6, resilience) | Test-harness defect (first classified wrongly as an environment constraint) | `run_tests.py` and the gate payload put `vendor_pgtest` first on every interpreter. Its psycopg 3.3.4 (`Requires-Python >=3.10`) hid the 3.9 AppRun's own psycopg 3.2.13. `testing/pgtest_vendor.place_vendor` now runs inside the interpreter under test. When a vendored wheel excludes this Python and the runtime has its own copy, the tree goes right after site-packages, for `sys.path` and for children's `PYTHONPATH`, so it only adds pg8000 and its dependencies. Any remaining case fails and names the shadowing copy; none skip | `ImportError: cannot import name 'TypeAlias'`; `~/opt/freecad/lib/python3.9/site-packages/psycopg-3.2.13.dist-info`; after the fix every psycopg case runs on 3.2.13 |

Cause: `_driver()` chose psycopg whenever it imported and fell back to pg8000
only otherwise. Under the 3.11 gate, pg8000 never ran these five tests, which
breaks the contract "psycopg and pg8000 each run the pg93 suite" (CONTRACTS.md).
Their assertions had also come to depend on psycopg's tuple rows. On 3.9,
psycopg cannot import, so the same tests took the pg8000 branch, which returns
lists. The product code is not at fault: on pg8000 the generated module saved,
reloaded and reported correctly, and only the tests' own row comparisons failed.
There is no SIGPIPE or AppRun import fault in this set.

Also fixed for the 3.9 AppRun: `test_m8_6_helper.py` failed 4 cases there.
One was `Path.write_text(newline=...)`, which is 3.10+; it is now
`open(..., newline=...)`. Three started the fake helper with `sys.executable`,
which is `freecadcmd` on AppRun and cannot run a script path; they now use the
product's `current_runtime_python()`. Two cancel cases had passed without
testing anything for the same reason. Result: 8 of 8 pass on 3.9 and on 3.11.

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
- A SELECT-only `cbcs_reader` login gets its own generated password; its SQL
  goes over stdin. `CBCS_PG_RESTRICTED_USER` and `CBCS_PG_RESTRICTED_PASSWORD`
  are passed to the tests, so the permission-denied case runs. No pg93 case
  skips in the gate.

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

| Runtime and server | Pass | Skip | Fail |
| --- | --- | --- | --- |
| `--only pg93` gate, FreeCAD 1.1 Python 3.11, `postgres:9.3` (9.3.25) md5-only, final code | 96 | 0 | 0 ("8 logins rejected by the server") |
| 3.9 AppRun (`~/opt/freecad`, psycopg 3.2.13 + vendored pg8000), every pg93 file against pg936, through the gate payload | 96 | 0 | 0 (the restricted case used a temporary role, `cbcs_dplus_reader_tmp`, since dropped) |
| ChoreBoyExp VM, real 9.3.6, Python 3.11.14, psycopg 3.3.4 / pg8000 1.31.5: m8_1, m8_2, m8_3a, m8_3b, m8_6, resilience | 30 | 0 | 0 |
| The six auth cases against a trust-auth `postgres:9.3` (negative control) | 0 | 0 | 6, as they should |

Before this lane, `--only pg93` gave 89 passed and 2 skipped. On the 3.9 AppRun
27 cases failed.

## Real 9.3.6 on a ChoreBoy

Lease `ez2e`, template `exp`, released, and `status` no longer lists it.

- `pg_hba` was rewritten as the postgres superuser with `COPY ... TO hba_file`
  and `pg_reload_conf()`. The new head is `host all cbcs_md5 0.0.0.0/0 md5`,
  `host all cbcs_reader 0.0.0.0/0 md5`, plus the matching `local` lines.
- Roles `cbcs_md5` (owner of database `cbcs_dplus`) and `cbcs_reader` were
  created. Their passwords were generated on the VM and never printed.
- Probe: `FATAL:  password authentication failed for user "cbcs_md5"`.
- COPY's text format writes a tab as a literal `\t`, which pg_hba cannot parse.
  On a parse error the server keeps the old rules, so the first attempt still
  trusted every login. Lines were rewritten with spaces.
- Finding: ChoreBoy databases are `SQL_ASCII`. With libpq's default client
  encoding, psycopg 3 then returns `bytes` for text. The generated module
  already sends `SET client_encoding TO 'UTF8'` (`_prepare`), so product rows
  were str. The tests' own psycopg side connection in `_driver()` did not, and
  failed with `b'INV-PG' != 'INV-PG'`. It now connects with
  `client_encoding="UTF8"`.
- m8_6 first failed with "The helper stopped.". `run_schema_helper.py` had not
  been pushed to the VM. That was a gap in what I staged, not a product fault;
  with it pushed, the cases pass.

## Data created and removed

- Database `cbcs_dplus_db_repro` on `pg936`, commented `lease=run owner=claude/dplus-db`. Dropped. A count afterwards was 0.
- Two gate containers (`postgres:9.3`, `dev.lease=run`, tmpfs data). `docker rm -fv` ran in the gate's `finally`.
- One negative-control container (`postgres:9.3`, trust, `dev.lease=run`, tmpfs). Removed by an EXIT trap.
- Follow-up: `cbcs_dplus_db_repro` on pg936 was created again and dropped again. Role `cbcs_dplus_reader_tmp` was created and dropped after `DROP OWNED`. Three more gate containers were removed in the gate's `finally`. cbfarm lease `ez2e` was released.
- `docker ps -a --filter label=dev.checkout=<worktree>` was empty at the end. The DSN files in the scratch directory were deleted.
