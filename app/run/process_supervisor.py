"""Editor-side external process supervision for runner execution."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import signal
import subprocess
import threading
from typing import IO, Callable, Literal, Mapping, Sequence

from app.core.errors import RunLifecycleError
from app.run.runtime_launch import (
    is_freecad_runtime_executable,
    resolve_runtime_executable,
    sanitize_apprun_child_env,
)

_LOGGER = logging.getLogger(__name__)

ProcessState = Literal["idle", "running", "stopping", "exited"]


@dataclass(frozen=True)
class ProcessEvent:
    """Event emitted by process supervisor during run lifecycle."""

    event_type: Literal["output", "exit", "state", "debug"]
    stream: Literal["stdout", "stderr"] | None = None
    text: str | None = None
    return_code: int | None = None
    state: ProcessState | None = None
    terminated_by_user: bool = False
    payload: object | None = None
    run_id: str | None = None


@dataclass(frozen=True)
class DetachResult:
    """Outcome of :meth:`ProcessSupervisor.detach`."""

    process_id: int
    output_path: str | None


# Shell-builtin-only drain loop: confined FreeCAD 0.21 AppRun may exec ``/bin/sh``
# but not ``cat``. fd 0 is the runner's stdout pipe and fd 2 is its stderr pipe.
_DRAIN_SCRIPT = (
    'drain() { while IFS= read -r line || [ -n "$line" ]; do printf "%s%s\\n" "$1" "$line"; done; }\n'
    'drain "[stderr] " <&2 &\n'
    'drain ""\n'
    "wait\n"
)
_DRAIN_SHELL = "/bin/sh"
# FreeCAD 1.1 AppArmor denies ``/bin/sh`` while permitting FreeCAD's Python / AppRun.
# Single-line inline Python fallback drains fd 0 and fd 2 into fd 1 safely.
_DRAIN_PYTHON_FALLBACK = (
    "import os, threading; "
    "lock = threading.Lock(); "
    "copy = lambda fd, prefix: ("
    "[lock.__enter__() or os.write(1, prefix + line) or lock.__exit__(None, None, None) "
    "for line in os.fdopen(fd, 'rb', buffering=0)]"
    "); "
    "t = threading.Thread(target=copy, args=(2, b'[stderr] '), daemon=True); "
    "t.start(); "
    "copy(0, b''); "
    "t.join(); "
    "os._exit(0)"
)


@dataclass
class _ProcessResources:
    reader_threads: list[threading.Thread]
    reader_streams: list[IO[str]]
    cleaned: bool = False


def _popen_env_for_command(command: Sequence[str], env: Mapping[str, str] | None) -> dict[str, str] | None:
    if command and is_freecad_runtime_executable(command[0]):
        return sanitize_apprun_child_env(env)
    return None if env is None else dict(env)


class ProcessSupervisor:
    """Launches and supervises one external process at a time."""

    def __init__(self, on_event: Callable[[ProcessEvent], None] | None = None) -> None:
        self._on_event = on_event
        self._process: subprocess.Popen[str] | None = None
        self._state: ProcessState = "idle"
        self._terminated_by_user = False
        self._lock = threading.RLock()
        self._process_resources: dict[int, _ProcessResources] = {}
        self._waiter_thread: threading.Thread | None = None
        # Strong refs, so an id() is never reused for a new run's pipe.
        self._detached_streams: list[IO[str]] = []

    @property
    def state(self) -> ProcessState:
        with self._lock:
            return self._state

    @property
    def process_id(self) -> int | None:
        with self._lock:
            return None if self._process is None else self._process.pid

    def is_running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    def start(self, command: list[str], *, cwd: str, env: Mapping[str, str] | None = None) -> int:
        """Start an external process and begin streaming output events."""
        state_event: ProcessEvent
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise RunLifecycleError("Runner process is already active.")
            pending_waiter = self._waiter_thread

        if pending_waiter is not None and pending_waiter.is_alive():
            pending_waiter.join()

        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise RunLifecycleError("Runner process is already active.")

            try:
                process = subprocess.Popen(
                    command,
                    cwd=cwd,
                    env=_popen_env_for_command(command, env),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8", errors="replace",
                    bufsize=1,
                    start_new_session=True,
                )
            except OSError as exc:
                raise RunLifecycleError(f"Failed to launch runner process: {exc}") from exc

            self._process = process
            self._terminated_by_user = False
            self._process_resources[process.pid] = _ProcessResources(reader_threads=[], reader_streams=[])
            self._state = "running"
            state_event = self._build_state_event("running")
            process_id = process.pid

        self._emit_event(state_event)
        self._start_reader_threads(process=process)
        self._start_waiter_thread(process)
        return process_id

    def stop(self, *, terminate_timeout_seconds: float = 2.0) -> int | None:
        """Stop active process gracefully, then force kill if needed."""
        with self._lock:
            process = self._process
        if process is None:
            return None

        if process.poll() is not None:
            self._cleanup_process_resources(process)
            self._join_waiter_thread()
            return process.returncode

        state_event: ProcessEvent
        with self._lock:
            self._terminated_by_user = True
            self._state = "stopping"
            state_event = self._build_state_event("stopping")

        self._emit_event(state_event)

        try:
            pgid = os.getpgid(process.pid)
        except OSError:
            pgid = None

        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                try:
                    process.terminate()
                except OSError:
                    pass
        else:
            try:
                process.terminate()
            except OSError:
                pass
        try:
            process.wait(timeout=terminate_timeout_seconds)
        except subprocess.TimeoutExpired:
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    try:
                        process.kill()
                    except OSError:
                        pass
            else:
                try:
                    process.kill()
                except OSError:
                    pass
            process.wait()
        self._cleanup_process_resources(process)
        self._join_waiter_thread()
        return process.returncode

    def detach(self, *, output_path: str | None = None) -> DetachResult | None:
        """Stop supervising the active process and leave its process group running.

        No signal is sent. The output pipes are handed to a small ``/bin/sh``
        drain process in its own session, which appends everything the group
        prints to *output_path* (or discards it). The pipes therefore stay open
        after the editor exits, so neither the runner nor a child it started
        (for example FreeCAD) gets ``SIGPIPE`` / ``BrokenPipeError`` on its next
        write. The runner's stdin is closed, so it reads EOF.
        """
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return None
            self._process = None
            self._waiter_thread = None
            self._state = "idle"
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    self._detached_streams.append(stream)

        drained = self._start_output_drain(process, output_path)
        self._close_streams([process.stdin])
        return DetachResult(process_id=process.pid, output_path=output_path if drained else None)

    def _drain_fallback_commands(self) -> list[list[str]]:
        commands: list[list[str]] = []
        fc_python = "/opt/freecad/usr/bin/python"
        if os.path.isfile(fc_python) and os.access(fc_python, os.X_OK):
            commands.append([fc_python, "-c", _DRAIN_PYTHON_FALLBACK])
        runtime = resolve_runtime_executable(None)
        if runtime and runtime != fc_python:
            commands.append([runtime, "-c", _DRAIN_PYTHON_FALLBACK])
        return commands

    def _start_output_drain(self, process: subprocess.Popen[str], output_path: str | None) -> bool:
        if process.stdout is None or process.stderr is None:
            return False
        try:
            stdout_fd = process.stdout.fileno()
            stderr_fd = process.stderr.fileno()
        except (OSError, ValueError):
            return False
        sink: IO[bytes] | None = None
        if output_path:
            try:
                sink = open(output_path, "ab")
            except OSError as exc:
                _LOGGER.warning("Cannot open %s for detached run output: %s", output_path, exc)
        candidates: list[list[str]] = [[_DRAIN_SHELL, "-c", _DRAIN_SCRIPT, "cbcs-run-drain"]]
        candidates.extend(self._drain_fallback_commands())
        last_exc: OSError | None = None
        started = False
        try:
            for cmd in candidates:
                try:
                    subprocess.Popen(
                        cmd,
                        stdin=stdout_fd,
                        stdout=sink if sink is not None else subprocess.DEVNULL,
                        stderr=stderr_fd,
                        cwd="/",
                        env=_popen_env_for_command(cmd, None),
                        close_fds=True,
                        start_new_session=True,
                    )
                    started = True
                    break
                except OSError as exc:
                    last_exc = exc
        finally:
            if sink is not None:
                sink.close()
        if not started:
            _LOGGER.warning("Detached run output drain failed to start: %s", last_exc)
            return False
        return sink is not None

    def pause(self) -> bool:
        """Request an interrupt signal for active process."""
        with self._lock:
            process = self._process
        if process is None or process.poll() is not None:
            return False
        try:
            process.send_signal(signal.SIGINT)
        except OSError as exc:
            raise RunLifecycleError(f"Failed to pause runner process: {exc}") from exc
        return True

    def send_input(self, text: str) -> None:
        """Send text to active process stdin."""
        with self._lock:
            process = self._process
        if process is None or process.poll() is not None:
            raise RunLifecycleError("Cannot send input because runner process is not active.")
        if process.stdin is None:
            raise RunLifecycleError("Runner process stdin is unavailable.")
        try:
            process.stdin.write(text)
            process.stdin.flush()
        except OSError as exc:
            raise RunLifecycleError(f"Failed to write to runner stdin: {exc}") from exc

    def _start_reader_threads(self, *, process: subprocess.Popen[str]) -> None:
        with self._lock:
            resources = self._process_resources.get(process.pid)
        if resources is None:
            return
        reader_threads: list[threading.Thread] = []
        reader_streams: list[IO[str]] = []
        for stream_name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            if stream is None:
                continue
            reader_streams.append(stream)
            reader = threading.Thread(
                target=self._read_stream,
                args=(stream_name, stream),
                daemon=True,
            )
            reader_threads.append(reader)
            reader.start()
        with self._lock:
            current_resources = self._process_resources.get(process.pid)
            if current_resources is None:
                self._join_reader_threads(reader_threads, timeout_seconds=0.2)
                self._close_streams(reader_streams)
                return
            current_resources.reader_threads.extend(reader_threads)
            current_resources.reader_streams.extend(reader_streams)

    def _start_waiter_thread(self, process: subprocess.Popen[str]) -> None:
        self._waiter_thread = threading.Thread(target=self._wait_for_exit, args=(process,), daemon=True)
        self._waiter_thread.start()

    def _read_stream(self, stream_name: Literal["stdout", "stderr"], stream: IO[str]) -> None:
        try:
            for chunk in iter(stream.readline, ""):
                with self._lock:
                    if any(detached is stream for detached in self._detached_streams):
                        # The drain process owns this pipe now; drop our copy.
                        return
                    terminated_by_user = self._terminated_by_user
                self._emit_event(
                    ProcessEvent(
                        event_type="output",
                        stream=stream_name,
                        text=chunk,
                        terminated_by_user=terminated_by_user,
                    )
                )
        except (OSError, ValueError):
            # Stream can be force-closed during shutdown/stop cleanup.
            return
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _wait_for_exit(self, process: subprocess.Popen[str]) -> None:
        return_code = process.wait()
        self._cleanup_process_resources(process)
        with self._lock:
            if self._process is not process:
                return
            self._process = None
            self._waiter_thread = None
            self._state = "exited"
            terminated_by_user = self._terminated_by_user
            state_event = self._build_state_event("exited")
            exit_event = ProcessEvent(
                event_type="exit",
                return_code=return_code,
                terminated_by_user=terminated_by_user,
            )
        self._emit_event(state_event)
        self._emit_event(exit_event)

    def _build_state_event(self, state: ProcessState) -> ProcessEvent:
        return ProcessEvent(
            event_type="state",
            state=state,
            terminated_by_user=self._terminated_by_user,
        )

    def _cleanup_process_resources(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            resources = self._process_resources.get(process.pid)
            if resources is None or resources.cleaned:
                return
            resources.cleaned = True
            reader_threads = list(resources.reader_threads)
            reader_streams = list(resources.reader_streams)

        self._join_reader_threads(reader_threads, timeout_seconds=0.2)

        self._close_streams([*reader_streams, process.stdout, process.stderr, process.stdin])

        self._join_reader_threads(reader_threads, timeout_seconds=0.2)
        with self._lock:
            self._process_resources.pop(process.pid, None)

    def _join_reader_threads(self, threads: list[threading.Thread], *, timeout_seconds: float) -> None:
        current_thread = threading.current_thread()
        for reader in threads:
            if reader is current_thread:
                continue
            reader.join(timeout=timeout_seconds)

    def _join_waiter_thread(self) -> None:
        with self._lock:
            waiter_thread = self._waiter_thread
        if waiter_thread is None:
            return
        if waiter_thread is threading.current_thread():
            return
        waiter_thread.join(timeout=0.5)

    def _emit_event(self, event: ProcessEvent) -> None:
        if self._on_event is None:
            return
        # CC-22 observer-path: shell callbacks must not crash supervisor threads.
        try:
            self._on_event(event)
        except Exception:
            _LOGGER.warning("Process event observer failed", exc_info=True)
            return

    @staticmethod
    def _close_streams(streams: Sequence[IO[str] | None]) -> None:
        seen_stream_ids: set[int] = set()
        for stream in streams:
            if stream is None:
                continue
            stream_id = id(stream)
            if stream_id in seen_stream_ids:
                continue
            seen_stream_ids.add(stream_id)
            try:
                stream.close()
            except OSError:
                pass
