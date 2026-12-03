"""Developer-productivity and defect telemetry for the challenge corpus.

Automated workflow timings are explicitly separated from human usability
evidence. An automated script's wall-clock time never proves human speed; it
only tracks automated regression, while interaction counts, dialog/context
switches, repetitive config steps, handwritten glue LOC, and defect counts
quantify real workflow friction.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""
    severity: str = "high"


@dataclass
class MilestoneTiming:
    milestone: str
    automated_ms: float
    interactions_so_far: int
    dialogs_so_far: int


@dataclass
class AppWorkflowMetrics:
    app_id: str
    title: str
    backend: str
    interactions: int = 0
    dialogs: int = 0
    context_switches: int = 0
    repetitive_manual_steps: int = 0
    failed_attempts: int = 0
    recovery_actions: int = 0
    forms_created: int = 0
    generated_loc: int = 0
    handwritten_glue_loc: int = 0
    handwritten_pyside_ref_loc: int = 0
    qt_designer_glue_est_loc: int = 0
    automated_total_ms: float = 0.0
    milestones: List[MilestoneTiming] = field(default_factory=list)
    checks: List[CheckResult] = field(default_factory=list)
    defects_found: List[str] = field(default_factory=list)
    screenshots: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        data = asdict(self)
        passed = sum(1 for item in self.checks if item.passed)
        total = len(self.checks)
        data["checks_passed"] = passed
        data["checks_total"] = total
        data["checks_failed"] = total - passed
        return data


class WorkflowRecorder:
    """Counts concrete developer actions while building a reference app."""

    def __init__(self, app_id: str, title: str, backend: str = "sqlite") -> None:
        self.metrics = AppWorkflowMetrics(app_id=app_id, title=title, backend=backend)
        self._started = time.perf_counter()

    def interaction(self, count: int = 1, *, repetitive: bool = False) -> None:
        self.metrics.interactions += count
        if repetitive:
            self.metrics.repetitive_manual_steps += count

    def dialog(self, count: int = 1) -> None:
        self.metrics.dialogs += count
        self.metrics.context_switches += count

    def context_switch(self, count: int = 1) -> None:
        self.metrics.context_switches += count

    def failed_attempt(self, defect: str, *, recovered: bool = False) -> None:
        self.metrics.failed_attempts += 1
        if defect not in self.metrics.defects_found:
            self.metrics.defects_found.append(defect)
        if recovered:
            self.metrics.recovery_actions += 1

    def milestone(self, name: str) -> None:
        elapsed = round((time.perf_counter() - self._started) * 1000.0, 2)
        self.metrics.milestones.append(
            MilestoneTiming(
                milestone=name,
                automated_ms=elapsed,
                interactions_so_far=self.metrics.interactions,
                dialogs_so_far=self.metrics.dialogs,
            )
        )

    def record_check(self, name: str, passed: bool, detail: str = "", severity: str = "high") -> None:
        self.metrics.checks.append(CheckResult(name=name, passed=passed, detail=detail, severity=severity))
        if not passed and detail:
            tag = "%s: %s" % (name, detail)
            if tag not in self.metrics.defects_found:
                self.metrics.defects_found.append(tag)

    def finish(self, project_root: Path, *, ref_pyside_loc: int = 0, qt_designer_glue_loc: int = 0) -> AppWorkflowMetrics:
        self.metrics.automated_total_ms = round((time.perf_counter() - self._started) * 1000.0, 2)
        gen_loc = 0
        glue_loc = 0
        forms_count = 0
        for path in sorted(project_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(project_root).as_posix()
            if path.suffix == ".ui":
                forms_count += 1
                continue
            if path.suffix != ".py":
                continue
            loc = count_nonempty_loc(path)
            if _is_generated_py(rel, path):
                gen_loc += loc
            else:
                glue_loc += loc
        self.metrics.forms_created = forms_count
        self.metrics.generated_loc = gen_loc
        self.metrics.handwritten_glue_loc = glue_loc
        self.metrics.handwritten_pyside_ref_loc = ref_pyside_loc
        self.metrics.qt_designer_glue_est_loc = qt_designer_glue_loc
        return self.metrics


def count_nonempty_loc(path: Path) -> int:
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            count += 1
    return count


def _is_generated_py(rel: str, path: Path) -> bool:
    name = path.name
    if name in ("cbcs_connections.py", "__init__.py"):
        return True
    if name.startswith("ui_") or name.endswith("_rc.py"):
        return True
    head = path.read_text(encoding="utf-8")[:200]
    return "Generated by ChoreBoy Code Studio" in head or "Created by: ChoreBoy Code Studio" in head
