"""Unit tests for keyed shell background task runner."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest

from app.shell.background_tasks import PRIORITY_BACKGROUND, PRIORITY_INTERACTIVE, GeneralTaskScheduler

pytestmark = pytest.mark.unit


def test_run_after_shutdown_does_not_submit() -> None:
    runner = GeneralTaskScheduler(dispatch_to_main_thread=lambda callback: callback())
    runner.shutdown(wait=False)
    runner.run(key="late", task=lambda _cancel: 1)


def test_background_task_runner_dispatches_success_callback() -> None:
    seen: list[int] = []
    done = threading.Event()
    runner = GeneralTaskScheduler(dispatch_to_main_thread=lambda callback: callback())
    try:
        runner.run(
            key="health",
            task=lambda _cancel: 42,
            on_success=lambda result: (seen.append(result), done.set()),
        )

        assert done.wait(timeout=1.0)
        assert seen == [42]
    finally:
        runner.shutdown(wait=False)


def test_background_task_runner_cancels_previous_task_for_same_key() -> None:
    seen: list[int] = []
    done = threading.Event()
    gate = threading.Event()
    runner = GeneralTaskScheduler(dispatch_to_main_thread=lambda callback: callback())

    def slow_task(cancel_event: threading.Event) -> int:
        gate.wait(timeout=1.0)
        if cancel_event.is_set():
            return -1
        return 1

    try:
        runner.run(key="search", task=slow_task, on_success=lambda result: seen.append(result))
        runner.run(
            key="search",
            task=lambda _cancel: 2,
            on_success=lambda result: (seen.append(result), done.set()),
        )

        gate.set()
        assert done.wait(timeout=1.0)
        time.sleep(0.05)
        assert seen == [2]
    finally:
        runner.shutdown(wait=False)


def test_background_task_runner_routes_errors() -> None:
    errors: list[str] = []
    done = threading.Event()
    runner = GeneralTaskScheduler(dispatch_to_main_thread=lambda callback: callback())
    try:
        runner.run(
            key="bundle",
            task=lambda _cancel: (_ for _ in ()).throw(RuntimeError("boom")),
            on_error=lambda exc: (errors.append(str(exc)), done.set()),
        )

        assert done.wait(timeout=1.0)
        assert errors == ["boom"]
    finally:
        runner.shutdown(wait=False)


def test_background_task_runner_routes_errors_with_deferred_dispatch() -> None:
    """Regression: except-as exc must be bound before queued main-thread dispatch."""
    pending: list[Callable[[], None]] = []
    errors: list[str] = []
    done = threading.Event()
    worker_done = threading.Event()
    runner = GeneralTaskScheduler(dispatch_to_main_thread=pending.append)

    def failing_task(_cancel: threading.Event) -> None:
        try:
            raise RuntimeError("boom")
        finally:
            worker_done.set()

    try:
        runner.run(
            key="deferred-error",
            task=failing_task,
            on_error=lambda exc: (errors.append(str(exc)), done.set()),
        )

        assert worker_done.wait(timeout=1.0)
        assert len(pending) == 1
        pending[0]()

        assert done.wait(timeout=1.0)
        assert errors == ["boom"]
    finally:
        runner.shutdown(wait=False)


def test_occupied_background_lane_does_not_respawn_drain_loops() -> None:
    runner = GeneralTaskScheduler(dispatch_to_main_thread=lambda callback: callback(), max_workers=3)
    entries = {"n": 0}
    original = runner._drain_loop

    def counting() -> None:
        entries["n"] += 1
        original()

    runner._drain_loop = counting  # type: ignore[method-assign]
    order: list[int] = []
    done = threading.Event()

    def make(index: int) -> Callable[[threading.Event], int]:
        def task(_cancel: threading.Event) -> int:
            time.sleep(0.15)
            order.append(index)
            if index == 2:
                done.set()
            return index

        return task

    try:
        for index in range(3):
            runner.run(key="bg%d" % index, task=make(index), priority=PRIORITY_BACKGROUND)
        # A foreground task must still run while the background lane is busy.
        time.sleep(0.05)
        fg = threading.Event()
        runner.run(key="fg", task=lambda _c: fg.set(), priority=PRIORITY_INTERACTIVE)
        assert fg.wait(timeout=0.1)
        assert done.wait(timeout=3.0)
        assert order == [0, 1, 2]
        assert entries["n"] <= 10
    finally:
        runner.shutdown(wait=False)
