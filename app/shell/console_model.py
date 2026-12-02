"""In-memory console output model for run streams."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import time


@dataclass(frozen=True)
class ConsoleLine:
    """One console output line with stream metadata."""

    timestamp: str
    stream: str
    text: str


class ConsoleModel:
    """Captures console lines for the active session."""

    def __init__(self, *, max_lines: int = 5000) -> None:
        self._max_lines = max(100, max_lines)
        self._lines: deque[ConsoleLine] = deque(maxlen=self._max_lines)
        self._last_timestamp_sec: int = -1
        self._last_timestamp_text: str = ""

    def _current_timestamp(self) -> str:
        now_sec = int(time.time())
        if now_sec != self._last_timestamp_sec:
            self._last_timestamp_sec = now_sec
            self._last_timestamp_text = datetime.fromtimestamp(now_sec).isoformat(timespec="seconds")
        return self._last_timestamp_text

    def append(self, stream: str, text: str) -> ConsoleLine:
        """Append output text for a stream and return stored line metadata."""
        line = ConsoleLine(
            timestamp=self._current_timestamp(),
            stream=stream,
            text=text,
        )
        self._lines.append(line)
        return line

    def clear(self) -> None:
        """Clear all buffered lines."""
        self._lines.clear()

    def lines(self) -> list[ConsoleLine]:
        """Return buffered lines in append order."""
        return list(self._lines)
