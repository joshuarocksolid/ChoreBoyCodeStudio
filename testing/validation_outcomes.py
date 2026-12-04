"""Classify validation outcomes without running anything.

Shared by ``run_form_builder_checks.py`` and ``run_production_validation.py``.
Everything here is a pure function of an exit code, the captured output and
the recorded collection floors, so tests can feed it synthetic results.

Statuses (one per gate):
  pass        ran, nothing wrong
  fail        a test failed or errored
  timeout     the command exceeded its time limit
  crash       killed by a signal, or exited without a pytest summary
  missing     the suite collected nothing, or fewer tests than its recorded floor
  budget      a speed row is over its absolute cap
  warnings    passed, but product code emitted warnings (see WARNING_POLICY)
  unverified  the runtime cannot run it here (no pg93, no display, no vendored module)
  skip        deliberately not requested (--quick, opt-in gates). Not a result.
Only ``pass`` and ``skip`` leave the overall result green. ``skip`` never
counts as verification, so a summary with a skip says so.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

PASS = "pass"
FAIL = "fail"
TIMEOUT = "timeout"
CRASH = "crash"
MISSING = "missing"
BUDGET = "budget"
WARNINGS = "warnings"
UNVERIFIED = "unverified"
SKIP = "skip"

# Every status except these makes the overall result non-PASS.
GREEN = frozenset({PASS, SKIP})
FLOORS_PATH = Path(__file__).resolve().parent / "collection_floors.json"

_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|skipped|errors|error|deselected|xfailed|xpassed)")

# Warning policy: product code (``app/``, ``tools/``) must not emit these.
# Warnings attributed to vendor/ or site-packages are third-party and ignored.
WARNING_POLICY = (
    "DeprecationWarning, PendingDeprecationWarning, ResourceWarning and "
    "RuntimeWarning raised from app/ or tools/, and Qt log lines (QObject::, "
    "QPainter::, QWidget::, QLayout::, qt.* categories, 'Unknown property', "
    "'Could not parse stylesheet'), are signals."
)
_PY_WARNING_RE = re.compile(
    r"(?P<path>[^\s:]+\.py):\d+:\s+(?P<kind>DeprecationWarning|PendingDeprecationWarning|ResourceWarning|RuntimeWarning)"
)
_PRODUCT_PREFIXES = ("app/", "tools/")
_QT_LOG_RE = re.compile(
    r"^(?:QObject::|QPainter::|QWidget::|QLayout::|QBasicTimer::|QSocketNotifier::|qt\.[a-z0-9_.]+: |"
    r"Unknown property |Could not parse stylesheet)"
)

# Output that means "this machine cannot run the check", not "the check failed".
_CAPABILITY_PATTERNS = (
    (re.compile(r"No module named ['\"]?([\w.]+)"), "missing module %s"),
    (re.compile(r"cannot connect to X display|could not connect to display|no Qt platform plugin could be initialized", re.I), "no display"),
    (re.compile(r"CBCS_PG93_DSN (?:is )?(?:not set|unset|missing)", re.I), "no pg93 database"),
)


def pytest_counts(text: str) -> Tuple[str, Dict[str, int]]:
    """Last pytest summary line and its counts (``errors`` folds into ``error``)."""
    last = ""
    counts: Dict[str, int] = {}
    for line in text.splitlines():
        found = _COUNT_RE.findall(line)
        if "no tests ran" in line and not found:
            last, counts = " ".join(line.split()), {}
            continue
        if not found or " in " not in line:
            continue
        last = " ".join(line.split())
        counts = {}
        for raw_count, raw_name in found:
            name = "error" if raw_name in {"error", "errors"} else raw_name
            counts[name] = counts.get(name, 0) + int(raw_count)
    return last, counts


_NOT_COLLECTED_RE = re.compile(r"ImportError while loading conftest|^ERROR collecting |Interrupted: \d+ errors? during collection", re.M)
_PYTEST_TIMEOUT_RE = re.compile(r"\++ Timeout \++")


def killed_by_test_timeout(text: str) -> bool:
    """pytest-timeout's thread method dumps stacks and exits the process: no summary line."""
    return bool(_PYTEST_TIMEOUT_RE.search(text)) and not pytest_counts(text)[0]


def selected_count(counts: Mapping[str, int]) -> int:
    """Tests pytest selected and ran or skipped (deselected ones are not selected)."""
    return sum(counts.get(key, 0) for key in ("passed", "failed", "error", "skipped", "xfailed", "xpassed"))


def load_floors(path: Path = FLOORS_PATH) -> Dict[str, Dict[str, int]]:
    """``{gate: {"selected": N, "passed": M}}``. Missing file means no floors."""
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: dict(value) for name, value in data.get("gates", {}).items()}


def product_warnings(text: str) -> List[str]:
    """Distinct warning signals in *text* that the policy counts."""
    seen: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        found = _PY_WARNING_RE.search(stripped)
        if found:
            path = found.group("path").replace("\\", "/")
            marker = path.lstrip("./")
            if "/site-packages/" in path or marker.startswith("vendor"):
                continue
            if any(marker.startswith(p) or ("/" + p) in path for p in _PRODUCT_PREFIXES):
                if stripped not in seen:
                    seen.append(stripped)
            continue
        if _QT_LOG_RE.match(stripped) and stripped not in seen:
            seen.append(stripped)
    return seen


def capability_gap(text: str) -> Optional[str]:
    """Reason the runtime cannot run the check, when the output says so."""
    for pattern, template in _CAPABILITY_PATTERNS:
        found = pattern.search(text)
        if found:
            return template % found.groups() if "%s" in template else template
    return None


def classify_pytest(
    code: int,
    text: str,
    *,
    timed_out: bool = False,
    floor: Optional[Mapping[str, int]] = None,
    stderr: str = "",
) -> Tuple[str, str]:
    """Return ``(status, detail)`` for one pytest invocation.

    *text* is stdout plus stderr. *floor* is the recorded ``selected`` and
    ``passed`` minimum for this gate. Precedence: timeout, crash, unverified,
    fail, missing, warnings, pass.
    """
    summary, counts = pytest_counts(text)
    if timed_out:
        return TIMEOUT, "timed out"
    if killed_by_test_timeout(text):
        return TIMEOUT, "a test hit the per-test timeout and pytest-timeout ended the process"
    if code < 0 or code >= 128:
        return CRASH, "killed by signal %d (exit %d)" % (code - 128 if code >= 128 else -code, code)
    if code == 127:
        gap = (stderr or text).strip().splitlines()
        return UNVERIFIED, gap[-1] if gap else "runtime or pytest not available"
    if _NOT_COLLECTED_RE.search(text):
        # A conftest or test module that cannot be imported means a suite did not load.
        gap = capability_gap(text)
        if gap:
            return UNVERIFIED, gap
        first = next((ln.strip() for ln in text.splitlines() if _NOT_COLLECTED_RE.search(ln)), "collection error")
        return MISSING, "suite did not load: %s" % first[:160]
    if not summary:
        gap = capability_gap(text)
        if gap:
            return UNVERIFIED, gap
        return CRASH, "exit %d without a pytest summary" % code
    failed = counts.get("failed", 0) + counts.get("error", 0)
    passed = counts.get("passed", 0)
    selected = selected_count(counts)
    if failed:
        gap = capability_gap(text) if counts.get("failed", 0) == 0 else None
        if gap:
            return UNVERIFIED, "%s (%s)" % (gap, summary)
        return FAIL, summary
    if code not in (0, 5):
        return FAIL, "%s (pytest exit %d)" % (summary, code)
    if selected == 0:
        return MISSING, "collected 0 tests (%s)" % summary
    if passed == 0:
        return UNVERIFIED, "every selected test was skipped (%s)" % summary
    if floor:
        if selected < floor.get("selected", 0):
            return MISSING, "selected %d tests, recorded floor is %d (%s)" % (selected, floor["selected"], summary)
        if passed < floor.get("passed", 0):
            # Same collection but more skips: this runtime cannot exercise them.
            return UNVERIFIED, "%d passed, recorded floor is %d; extra skips (%s)" % (passed, floor["passed"], summary)
    warned = product_warnings(text)
    if warned:
        return WARNINGS, "%s; %d warning signal(s), first: %s" % (summary, len(warned), warned[0][:160])
    return PASS, summary


def classify_speed(report: Mapping[str, Any]) -> Tuple[str, str]:
    """Status for a ``tools/form_builder_speed.py --json`` report.

    A ``fail`` row is over its absolute cap. A ``skip`` row was not measured,
    so the harness cannot claim it passed.
    """
    rows: Sequence[Mapping[str, Any]] = list(report.get("rows", []))
    if not rows:
        return MISSING, "speed report has no rows"
    over = [r for r in rows if r.get("verdict") == "fail"]
    skipped = [r for r in rows if r.get("verdict") == "skip"]
    if over:
        names = ", ".join(
            "%s@%s" % (r.get("point"), r.get("widgets")) if r.get("widgets") else str(r.get("point")) for r in over[:6]
        )
        return BUDGET, "%d of %d rows over cap: %s" % (len(over), len(rows), names)
    if skipped:
        reason = str(skipped[0].get("detail", "")).strip()[:120]
        return UNVERIFIED, "%d of %d rows not measured (%s)" % (len(skipped), len(rows), reason or "skipped")
    return PASS, "%d rows within caps" % len(rows)


def overall(statuses: Iterable[str]) -> str:
    """Worst status, as a word. ``pass`` only when every status is green and at least one passed."""
    found = list(statuses)
    order = (CRASH, TIMEOUT, FAIL, BUDGET, MISSING, UNVERIFIED, WARNINGS)
    for status in order:
        if status in found:
            return status
    if PASS in found:
        return PASS
    return UNVERIFIED if not found else SKIP
