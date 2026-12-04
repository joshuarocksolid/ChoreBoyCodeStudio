# review_fixes lane

All six review findings were real. One commit each on `eng/dplus-review`.

| # | Finding | Commit | Regression test |
| - | ------- | ------ | --------------- |
| 1 | Background scheduler respawn spin | a0263444 | `tests/unit/shell/test_background_tasks.py::test_occupied_background_lane_does_not_respawn_drain_loops` |
| 2 | Preview restart replays stale LoadForm | 6d9f1d7d | `tests/form_builder/engine/ipc/test_director.py::test_restart_after_update_form_does_not_replay_the_stale_load` |
| 3 | Tab-change lint dedup never invalidated | 4218ac5c | `tests/unit/shell/test_responsive_background_scheduling.py::test_lint_all_open_files_relints_unchanged_buffers_after_inputs_change` |
| 4 | Code view caches stale generated code | 85b2c02b | none (needs a live workbench) |
| 5 | Find in Files line numbers (splitlines) | 2dd2684e | `tests/unit/editors/test_search_panel.py::test_find_in_files_line_numbers_ignore_form_feed_in_both_paths` |
| 6 | `project_codegen_options` drops options | 8565a477 | `tests/form_builder/engine/project/test_project.py::test_project_codegen_options_keep_the_other_user_options` |

1. `_drain_loop`'s `finally` now resubmits only when the queue head can start
   (`_has_runnable_work_locked`). The worker that finishes the background task keeps
   draining. `spin.py` under AppRun: 3 entries (was ~74k).
2. The director marks a view's desired LoadForm stale after a successful UpdateForm
   and skips replaying it on restart. The host (`PreviewNotices._on_message`) answers
   FB601 for a view with a synced preview by sending a fresh LoadForm
   (`preview(force_reload=True)`), which the director queues as pending and sends on
   ready. Paths: idle crash (this fix); crash with UpdateForm in flight (host already
   reloads on `crashed`); circuit-open loads (desired kept and replayed on retry, as
   before).
3. New trigger `refresh` (lint_all_open_files, relint_open_python_files, external
   reloads) bypasses the `tab_change` dedup. Typing and plain tab switches keep it. No
   project-inventory generation was added: the relint callers are the "inputs changed"
   events, and a new file alone does not relint until one of them fires.
4. `open()` clears the codegen key; the key also holds the window file mtime_ns.
5. Splits on `\n` only (fast path and `replace_in_files`, which used the same
   `splitlines` line numbers).
6. `dataclasses.replace(base, python_paths=(root,))`.
