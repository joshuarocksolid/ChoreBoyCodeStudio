# pyright: reportAttributeAccessIssue=false
"""Pytest entrypoint verifying the Program D four-app Challenge Corpus end-to-end."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.form_builder.challenge_apps.builders import (
    build_app_a,
    build_app_b,
    build_app_c,
    build_app_d,
)
from tests.form_builder.challenge_apps.metrics import WorkflowRecorder
from tests.form_builder.challenge_apps.runner import (
    verify_app_a,
    verify_app_b,
    verify_app_c,
    verify_app_d,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("app_id", "title", "builder", "verifier", "min_checks"),
    [
        ("app_a", "Invoice & Order Management", build_app_a, verify_app_a, 14),
        ("app_b", "Inventory Management", build_app_b, verify_app_b, 9),
        ("app_c", "Manufacturing Work Orders", build_app_c, verify_app_c, 9),
        ("app_d", "Advanced Desktop UI", build_app_d, verify_app_d, 8),
    ],
)
def test_challenge_app_builds_and_runs_standalone(
    tmp_path: Path, qapp, app_id: str, title: str, builder, verifier, min_checks: int
) -> None:
    root = tmp_path / app_id
    recorder = WorkflowRecorder(app_id, title)
    builder(root, recorder)
    verifier(root, recorder, qapp)
    metrics = recorder.finish(root)
    assert metrics.failed_attempts == 0, "Unexpected build failures: %r" % (metrics.failure_notes,)
    passed = [c for c in metrics.checks if c.passed]
    failed = [c for c in metrics.checks if not c.passed]
    assert not failed, "Failed checks in %s: %r" % (title, [(c.name, c.detail) for c in failed])
    assert len(passed) >= min_checks
