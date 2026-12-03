"""Which lines of a generated ``ui_<name>.py`` belong to which widget (UX-PREV-004).

Pure text work, no Qt. The generated module names every widget, layout and
spacer as an attribute of the form class (``self.totalLabel = QLabel(Till)``).
The root widget is the ``setupUi`` argument (``Till.resize(480, 320)``). A
widget's lines are every line that names it; its first line is the one that
creates it.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Pattern, Tuple

_SETUP = re.compile(r"^\s*def setupUi\(self, (\w+)\)")
_SELF_NAME = re.compile(r"\bself\.([A-Za-z_]\w*)")
_CREATES = re.compile(r"^\s*self\.([A-Za-z_]\w*)\s*=")


class CodeIndex:
    """Lines (0-based) by object name for one generated text."""

    def __init__(self, text: str) -> None:
        self._lines: Dict[str, Tuple[int, ...]] = {}
        self._first: Dict[str, int] = {}
        self._text_lines: List[str] = text.splitlines()
        self._root = ""
        self._root_dot = ""
        self._root_re: Optional[Pattern[str]] = None
        found: Dict[str, List[int]] = {}
        for number, line in enumerate(self._text_lines):
            if not self._root and "def setupUi(" in line:
                setup = _SETUP.match(line)
                if setup is not None:
                    self._root = setup.group(1)
            if "self." in line:
                for match in _SELF_NAME.finditer(line):
                    name = match.group(1)
                    bucket = found.get(name)
                    if bucket is None:
                        found[name] = [number]
                    elif bucket[-1] != number:
                        bucket.append(number)
                if "=" in line:
                    creates = _CREATES.match(line)
                    if creates is not None and creates.group(1) not in self._first:
                        self._first[creates.group(1)] = number
        if self._root:
            self._root_dot = self._root + "."
            self._root_re = re.compile(r"(?<![\w.])%s\." % re.escape(self._root))
            root_dot = self._root_dot
            root_re = self._root_re
            numbers = [n for n, line in enumerate(self._text_lines) if root_dot in line and root_re.search(line) is not None]
            found[self._root] = numbers
            if numbers:
                self._first[self._root] = numbers[0]
        self._lines = {name: tuple(numbers) for name, numbers in found.items()}

    @classmethod
    def updated(cls, previous: Optional["CodeIndex"], text: str) -> "CodeIndex":
        """Reuse ``previous`` when only non-structural lines changed at the same line count."""
        if previous is None:
            return cls(text)
        new_lines = text.splitlines()
        old_lines = previous._text_lines
        if len(new_lines) != len(old_lines):
            return cls(text)
        changed = [idx for idx, (old, new) in enumerate(zip(old_lines, new_lines)) if old != new]
        if not changed:
            return previous
        if len(changed) > 32:
            return cls(text)
        for idx in changed:
            old_line = old_lines[idx]
            new_line = new_lines[idx]
            if "def setupUi(" in old_line or "def setupUi(" in new_line:
                return cls(text)
            if previous._line_signature(old_line) != previous._line_signature(new_line):
                return cls(text)
        previous._text_lines = new_lines
        return previous

    def _line_signature(self, line: str) -> Tuple[Tuple[str, ...], Optional[str], bool]:
        names: Tuple[str, ...] = ()
        creates_name: Optional[str] = None
        if "self." in line:
            seen: List[str] = []
            for match in _SELF_NAME.finditer(line):
                name = match.group(1)
                if name not in seen:
                    seen.append(name)
            names = tuple(sorted(seen))
            if "=" in line:
                creates = _CREATES.match(line)
                if creates is not None:
                    creates_name = creates.group(1)
        return (names, creates_name, self._on_root(line))

    def lines_of(self, name: str) -> Tuple[int, ...]:
        """Every line that names ``name``, or nothing when the generated text never mentions it."""
        return self._lines.get(name, ())

    def first_line(self, name: str) -> Optional[int]:
        """The line that creates ``name`` (for the root: its first mention)."""
        if name in self._first:
            return self._first[name]
        lines = self._lines.get(name)
        return lines[0] if lines else None

    def name_on(self, line: int) -> Optional[str]:
        """The widget ``line`` names (the first attribute on it that is a known widget), else None."""
        if line < 0 or line >= len(self._text_lines):
            return None
        text = self._text_lines[line]
        if "self." in text:
            for match in _SELF_NAME.finditer(text):
                name = match.group(1)
                if name in self._first:
                    return name
        if self._on_root(text):
            return self._root
        return None

    def _on_root(self, text: str) -> bool:
        """True for a line whose receiver is the form itself: ``Till.resize(...)``, not ``QLabel(Till)``."""
        if not self._root_dot or self._root_dot not in text or self._root_re is None:
            return False
        return self._root_re.search(text) is not None


__all__ = ["CodeIndex"]
