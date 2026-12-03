"""Bounded priority-aware keyed background scheduler for shell actions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import heapq
import os
import threading
import time
from typing import Any, Callable, TypeVar

from app.bootstrap.logging_setup import get_subsystem_logger

_LOGGER = get_subsystem_logger("shell.background_tasks")

T = TypeVar("T")

DispatchToMainThread = Callable[[Callable[[], None]], None]
TaskFunction = Callable[[threading.Event], T]
SuccessCallback = Callable[[T], None]
ErrorCallback = Callable[[Exception], None]

# Lower numeric priority runs first.
PRIORITY_INTERACTIVE = 10
PRIORITY_ACTIVE_DOC = 20
PRIORITY_VISIBLE_BG = 30
PRIORITY_BACKGROUND = 40

_DEFAULT_USER_ACTIVITY_WINDOW_SECONDS = 0.18
_MAX_BACKGROUND_DEFER_SECONDS = 0.60


def _default_worker_count() -> int:
    cpus = os.cpu_count() or 2
    return 2 if cpus <= 2 else 3


@dataclass(order=True)
class _QueuedTask:
    priority: int
    sequence: int
    enqueued_at: float = field(compare=False)
    key: str = field(compare=False)
    cancellation: threading.Event = field(compare=False)
    task: TaskFunction[Any] = field(compare=False)
    on_success: SuccessCallback[Any] | None = field(compare=False)
    on_error: ErrorCallback | None = field(compare=False)


class GeneralTaskScheduler:
    """Runs keyed background tasks on a priority-aware bounded thread pool.

    Features:
    - Explicit priority tiers so interactive and active-document work runs ahead
      of background maintenance.
    - Pre-execution cancellation skip so superseded queued tasks cost nothing.
    - Single-lane cap on low-priority background tasks when multiple workers
      exist, reserving capacity for interactive work and limiting GIL contention
      on constrained ChoreBoy hardware.
    - Bounded user-activity yielding for background work with an anti-starvation
      ceiling so typing stays responsive without starving diagnostics or indexing.
    """

    def __init__(
        self,
        *,
        dispatch_to_main_thread: DispatchToMainThread,
        max_workers: int | None = None,
    ) -> None:
        self._dispatch_to_main_thread = dispatch_to_main_thread
        worker_count = _default_worker_count() if max_workers is None else max(1, int(max_workers))
        self._max_workers = worker_count
        self._max_background_workers = 1
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._active_cancellations: dict[str, threading.Event] = {}
        self._heap: list[_QueuedTask] = []
        self._sequence = 0
        self._running_workers = 0
        self._running_background = 0
        self._user_active_until = 0.0
        self._executor = ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="shell-task",
        )
        # The first worker start is expensive. Pay it when the shell is built,
        # so a later tab switch only queues work on a thread that already exists.
        self._executor.submit(lambda: None)
        self._closed = False

    def note_user_activity(self, *, window_ms: float = _DEFAULT_USER_ACTIVITY_WINDOW_SECONDS * 1000.0) -> None:
        """Signal recent interactive input so low-priority background tasks yield briefly."""
        deadline = time.perf_counter() + max(0.0, float(window_ms) / 1000.0)
        with self._lock:
            if deadline > self._user_active_until:
                self._user_active_until = deadline

    def is_user_active(self) -> bool:
        with self._lock:
            return time.perf_counter() < self._user_active_until

    def wait_for_idle_slot(
        self,
        cancel_event: threading.Event | None = None,
        *,
        max_wait_ms: float = 400.0,
    ) -> bool:
        """Yield a background task while interactive input is active.

        Returns False if the task was cancelled or the scheduler shut down.
        """
        deadline = time.perf_counter() + max(0.0, float(max_wait_ms) / 1000.0)
        with self._condition:
            while True:
                if self._closed or (cancel_event is not None and cancel_event.is_set()):
                    return False
                now = time.perf_counter()
                remaining_busy = self._user_active_until - now
                if remaining_busy <= 0.0 or now >= deadline:
                    return True
                wait_for = min(remaining_busy, deadline - now, 0.05)
                if wait_for <= 0.0:
                    return True
                self._condition.wait(timeout=wait_for)

    def run(
        self,
        *,
        key: str,
        task: TaskFunction[T],
        on_success: SuccessCallback[T] | None = None,
        on_error: ErrorCallback | None = None,
        priority: int = PRIORITY_VISIBLE_BG,
    ) -> None:
        cancellation = threading.Event()
        now = time.perf_counter()
        with self._condition:
            if self._closed:
                return
            previous = self._active_cancellations.get(key)
            if previous is not None:
                previous.set()
            self._active_cancellations[key] = cancellation
            self._sequence += 1
            heapq.heappush(
                self._heap,
                _QueuedTask(
                    priority=int(priority),
                    sequence=self._sequence,
                    enqueued_at=now,
                    key=key,
                    cancellation=cancellation,
                    task=task,
                    on_success=on_success,
                    on_error=on_error,
                ),
            )
            if self._running_workers < self._max_workers:
                self._running_workers += 1
                self._executor.submit(self._drain_loop)
            self._condition.notify()

    def cancel(self, key: str) -> None:
        with self._condition:
            cancellation = self._active_cancellations.pop(key, None)
            if cancellation is not None:
                cancellation.set()
            self._condition.notify_all()

    def cancel_all(self) -> None:
        with self._condition:
            for cancellation in self._active_cancellations.values():
                cancellation.set()
            self._active_cancellations.clear()
            self._heap.clear()
            self._condition.notify_all()

    def shutdown(self, *, wait: bool = False) -> None:
        """Cancel outstanding work and stop accepting new tasks."""
        with self._condition:
            self._closed = True
            for cancellation in self._active_cancellations.values():
                cancellation.set()
            self._active_cancellations.clear()
            self._heap.clear()
            self._condition.notify_all()
        self._executor.shutdown(wait=wait, cancel_futures=False)

    def _drain_loop(self) -> None:
        try:
            while True:
                item, is_background = self._next_runnable_task()
                if item is None:
                    return
                try:
                    self._execute_item(item)
                finally:
                    if is_background:
                        with self._condition:
                            self._running_background = max(0, self._running_background - 1)
                            self._condition.notify_all()
        finally:
            with self._condition:
                self._running_workers = max(0, self._running_workers - 1)
                if (
                    self._has_runnable_work_locked()
                    and not self._closed
                    and self._running_workers < self._max_workers
                ):
                    self._running_workers += 1
                    self._executor.submit(self._drain_loop)

    def _has_runnable_work_locked(self) -> bool:
        """True when the queue head could start now (caller holds the lock).

        A background head with the single background lane taken is not runnable;
        resubmitting a worker for it would spin until the lane frees. The worker
        finishing the background task keeps draining, so nothing is lost.
        """
        self._discard_cancelled_head()
        if not self._heap:
            return False
        if self._heap[0].priority >= PRIORITY_BACKGROUND:
            return self._running_background < self._max_background_workers
        return True

    def _next_runnable_task(self) -> tuple[_QueuedTask | None, bool]:
        with self._condition:
            while True:
                if self._closed:
                    return None, False
                self._discard_cancelled_head()
                if not self._heap:
                    return None, False
                head = self._heap[0]
                is_background = head.priority >= PRIORITY_BACKGROUND
                if is_background:
                    if self._running_background >= self._max_background_workers:
                        # Another worker already holds the background lane. If no
                        # higher-priority task exists, release this worker cleanly.
                        return None, False
                    now = time.perf_counter()
                    remaining_busy = self._user_active_until - now
                    waited = now - head.enqueued_at
                    if remaining_busy > 0.0 and waited < _MAX_BACKGROUND_DEFER_SECONDS:
                        wait_for = min(remaining_busy, _MAX_BACKGROUND_DEFER_SECONDS - waited, 0.05)
                        if wait_for > 0.0:
                            self._condition.wait(timeout=wait_for)
                            continue
                item = heapq.heappop(self._heap)
                if item.cancellation.is_set() or self._active_cancellations.get(item.key) is not item.cancellation:
                    continue
                if is_background:
                    self._running_background += 1
                return item, is_background

    def _discard_cancelled_head(self) -> None:
        while self._heap:
            top = self._heap[0]
            if top.cancellation.is_set() or self._active_cancellations.get(top.key) is not top.cancellation:
                heapq.heappop(self._heap)
                continue
            return

    def _execute_item(self, item: _QueuedTask) -> None:
        if item.cancellation.is_set():
            return
        try:
            result = item.task(item.cancellation)
        except Exception as exc:  # pragma: no cover - defensive guard
            if item.cancellation.is_set():
                return
            self._dispatch_to_main_thread(
                lambda exc=exc, item=item: self._handle_error(item.key, item.cancellation, exc, item.on_error)
            )
            return
        if item.cancellation.is_set():
            return
        self._dispatch_to_main_thread(
            lambda result=result, item=item: self._handle_success(item.key, item.cancellation, result, item.on_success)
        )

    def _handle_success(
        self,
        key: str,
        cancellation: threading.Event,
        result: T,
        on_success: SuccessCallback[T] | None,
    ) -> None:
        if not self._is_current(key, cancellation):
            return
        if on_success is not None and not cancellation.is_set():
            on_success(result)

    def _handle_error(
        self,
        key: str,
        cancellation: threading.Event,
        exc: Exception,
        on_error: ErrorCallback | None,
    ) -> None:
        if not self._is_current(key, cancellation):
            return
        _LOGGER.warning(
            "Background task %r failed: %s",
            key,
            exc,
            exc_info=(type(exc), exc, exc.__traceback__) if exc.__traceback__ is not None else None,
        )
        if on_error is not None and not cancellation.is_set():
            on_error(exc)

    def _is_current(self, key: str, cancellation: threading.Event) -> bool:
        with self._lock:
            current = self._active_cancellations.get(key)
            if current is not cancellation:
                return False
            self._active_cancellations.pop(key, None)
            return True


