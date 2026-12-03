"""Priority scheduling, cancellation, typing backpressure, and lint dedupe tests."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from app.shell.background_tasks import (
    PRIORITY_ACTIVE_DOC,
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    GeneralTaskScheduler,
)
from tests.support.shell_host_stubs import lint_workflow_stub

pytestmark = pytest.mark.unit


def test_scheduler_skips_superseded_queued_tasks_before_execution() -> None:
    gate = threading.Event()
    executed: list[int] = []
    done = threading.Event()
    scheduler = GeneralTaskScheduler(dispatch_to_main_thread=lambda cb: cb(), max_workers=1)
    try:
        scheduler.run(
            key="blocker",
            priority=PRIORITY_INTERACTIVE,
            task=lambda _cancel: gate.wait(timeout=2.0),
        )
        time.sleep(0.02)
        for index in range(1, 6):
            scheduler.run(
                key="same-key",
                priority=PRIORITY_ACTIVE_DOC,
                task=lambda _cancel, idx=index: executed.append(idx) or idx,
                on_success=lambda value: done.set() if value == 5 else None,
            )
        gate.set()
        assert done.wait(timeout=2.0)
        assert executed == [5]
    finally:
        scheduler.shutdown(wait=False)


def test_scheduler_runs_interactive_ahead_of_background_and_caps_background_concurrency() -> None:
    order: list[str] = []
    order_lock = threading.Lock()
    bg_active = 0
    bg_peak = 0
    done = threading.Event()
    bg_gate = threading.Event()
    scheduler = GeneralTaskScheduler(dispatch_to_main_thread=lambda cb: cb(), max_workers=2)
    try:
        def bg_first(_cancel: threading.Event) -> None:
            nonlocal bg_active, bg_peak
            with order_lock:
                bg_active += 1
                bg_peak = max(bg_peak, bg_active)
                order.append("bg-1-start")
            bg_gate.wait(timeout=2.0)
            with order_lock:
                bg_active -= 1
                order.append("bg-1-end")

        def bg_second(_cancel: threading.Event) -> None:
            nonlocal bg_active, bg_peak
            with order_lock:
                bg_active += 1
                bg_peak = max(bg_peak, bg_active)
                order.append("bg-2")
                bg_active -= 1
            done.set()

        def interactive(_cancel: threading.Event) -> None:
            with order_lock:
                order.append("interactive")

        scheduler.run(key="bg1", priority=PRIORITY_BACKGROUND, task=bg_first)
        time.sleep(0.02)
        scheduler.run(key="bg2", priority=PRIORITY_BACKGROUND, task=bg_second)
        scheduler.run(key="int", priority=PRIORITY_INTERACTIVE, task=interactive)

        # Interactive task runs on the reserved worker even while bg1 blocks the background lane.
        deadline = time.perf_counter() + 1.5
        while "interactive" not in order and time.perf_counter() < deadline:
            time.sleep(0.005)
        assert "interactive" in order
        assert "bg-2" not in order

        bg_gate.set()
        assert done.wait(timeout=2.0)
        assert bg_peak == 1
        assert order.index("interactive") < order.index("bg-2")
    finally:
        scheduler.shutdown(wait=False)


def test_scheduler_defers_background_during_typing_without_starving() -> None:
    ran_at: list[float] = []
    done = threading.Event()
    scheduler = GeneralTaskScheduler(dispatch_to_main_thread=lambda cb: cb(), max_workers=2)
    try:
        started = time.perf_counter()
        scheduler.note_user_activity(window_ms=120.0)
        scheduler.run(
            key="bg-deferred",
            priority=PRIORITY_BACKGROUND,
            task=lambda _cancel: (ran_at.append(time.perf_counter() - started), done.set()),
        )
        assert done.wait(timeout=2.0)
        assert ran_at and ran_at[0] >= 0.08
    finally:
        scheduler.shutdown(wait=False)


def test_lint_workflow_dedupes_unchanged_tab_switches_and_prioritizes_active_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow, host = lint_workflow_stub()
    host._editor_widgets_by_path = {
        "/tmp/a.py": SimpleNamespace(toPlainText=lambda: "x = 1\n"),
        "/tmp/b.py": SimpleNamespace(toPlainText=lambda: "y = 2\n"),
        "/tmp/c.py": SimpleNamespace(toPlainText=lambda: "z = 3\n"),
    }
    host._editor_manager = SimpleNamespace(
        active_tab=lambda: SimpleNamespace(file_path="/tmp/b.py", buffer_id="/tmp/b.py")
    )
    monkeypatch.setattr(
        "app.shell.lint_workflow.analyze_python_with_workflow",
        lambda _broker, **_kwargs: (SimpleNamespace(title="lint"), []),
    )

    workflow.lint_all_open_files()
    assert len(host.background_tasks().calls) == 3
    # Active tab is scheduled first at PRIORITY_ACTIVE_DOC; inactive tabs at PRIORITY_BACKGROUND.
    assert host.background_tasks().calls[0]["key"] == "lint::/tmp/b.py"
    assert host.background_tasks().calls[0]["priority"] == PRIORITY_ACTIVE_DOC
    assert host.background_tasks().calls[1]["priority"] == PRIORITY_BACKGROUND
    assert host.background_tasks().calls[2]["priority"] == PRIORITY_BACKGROUND

    # Switching back to unchanged tabs does not re-queue duplicate lint runs.
    workflow.render_diagnostics_for_file("/tmp/a.py", trigger="tab_change")
    workflow.render_diagnostics_for_file("/tmp/b.py", trigger="tab_change")
    assert len(host.background_tasks().calls) == 3

    # Manual trigger or buffer revision change still runs cleanly.
    workflow.render_diagnostics_for_file("/tmp/b.py", trigger="manual")
    assert len(host.background_tasks().calls) == 4
    assert host.background_tasks().calls[-1]["priority"] == PRIORITY_INTERACTIVE


def test_lint_all_open_files_relints_unchanged_buffers_after_inputs_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow, host = lint_workflow_stub()
    host._editor_widgets_by_path = {"/tmp/a.py": SimpleNamespace(toPlainText=lambda: "import foo\n")}
    host._editor_manager = SimpleNamespace(
        active_tab=lambda: SimpleNamespace(file_path="/tmp/a.py", buffer_id="/tmp/a.py")
    )
    monkeypatch.setattr(
        "app.shell.lint_workflow.analyze_python_with_workflow",
        lambda _broker, **_kwargs: (SimpleNamespace(title="lint"), []),
    )

    workflow.lint_all_open_files()
    assert len(host.background_tasks().calls) == 1
    # Tab switches stay deduplicated, but a project reopen / runtime or profile
    # relint means the inputs changed (for example a new foo.py) and must lint again.
    workflow.render_diagnostics_for_file("/tmp/a.py", trigger="tab_change")
    assert len(host.background_tasks().calls) == 1
    workflow.lint_all_open_files()
    assert len(host.background_tasks().calls) == 2
