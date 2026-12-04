"""Outcome classification for the permanent validation gates.

Inputs are synthetic exit codes and pytest output. No suite runs here.
"""
from __future__ import annotations

import pytest

from testing import validation_outcomes as vo
from testing.run_form_builder_checks import CommandResult, GateResult, _judge_pytest, _summarize
from testing.run_production_validation import _local_outcome, _overall

FLOOR = {"selected": 100, "passed": 90}


def _summary(passed=100, failed=0, skipped=0, error=0):
    parts = ["%d %s" % (n, name) for name, n in (("failed", failed), ("error", error), ("passed", passed), ("skipped", skipped)) if n]
    return "%s in 1.00s" % ", ".join(parts) if parts else "no tests ran in 0.01s"


def test_clean_run_above_floor_passes():
    assert vo.classify_pytest(0, _summary(100), floor=FLOOR)[0] == vo.PASS


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"code": 1, "text": _summary(99, failed=1)}, vo.FAIL),
        ({"code": 0, "text": _summary(100), "timed_out": True}, vo.TIMEOUT),
        ({"code": 139, "text": "Fatal Python error: Segmentation fault"}, vo.CRASH),
        ({"code": -11, "text": ""}, vo.CRASH),
        ({"code": 1, "text": "+++++ Timeout +++++\nStack of MainThread"}, vo.TIMEOUT),
        ({"code": 1, "text": "Traceback...\nRuntimeError: boom"}, vo.CRASH),
        ({"code": 0, "text": ""}, vo.CRASH),
        (
            {"code": 4, "text": "ImportError while loading conftest 'tests/form_builder/conftest.py'.\nAttributeError: 'FemMigrateApp' object has no attribute 'find_spec'"},
            vo.MISSING,
        ),
        ({"code": 2, "text": "ERROR collecting tests/x/test_y.py\nInterrupted: 1 error during collection\n1 error in 0.5s"}, vo.MISSING),
        ({"code": 5, "text": _summary(0)}, vo.MISSING),
        ({"code": 0, "text": _summary(60, skipped=0)}, vo.MISSING),
        ({"code": 0, "text": _summary(88, skipped=12)}, vo.UNVERIFIED),
        ({"code": 0, "text": _summary(0, skipped=100)}, vo.UNVERIFIED),
        ({"code": 127, "text": "", "stderr": "runtime missing: /x"}, vo.UNVERIFIED),
        ({"code": 2, "text": "ModuleNotFoundError: No module named 'psycopg'\n1 error in 0.5s"}, vo.UNVERIFIED),
    ],
)
def test_pytest_outcomes_are_distinct(kwargs, expected):
    status, _detail = vo.classify_pytest(
        kwargs["code"], kwargs["text"], timed_out=kwargs.get("timed_out", False), floor=FLOOR, stderr=kwargs.get("stderr", "")
    )
    assert status == expected


def test_product_deprecation_warning_is_a_signal_but_vendor_is_not():
    product = "app/features/x.py:12: DeprecationWarning: old api\n" + _summary(100)
    vendor = "vendor/rope/y.py:3: DeprecationWarning: old api\n" + _summary(100)
    qt = "QObject::startTimer: Timers can only be used with threads\n" + _summary(100)
    assert vo.classify_pytest(0, product, floor=FLOOR)[0] == vo.WARNINGS
    assert vo.classify_pytest(0, qt, floor=FLOOR)[0] == vo.WARNINGS
    assert vo.classify_pytest(0, vendor, floor=FLOOR)[0] == vo.PASS


def test_speed_rows_over_cap_or_unmeasured_never_pass():
    ok = {"rows": [{"point": "a", "widgets": 300, "verdict": "pass"}]}
    over = {"rows": [{"point": "a", "widgets": 300, "verdict": "pass"}, {"point": "b", "widgets": 600, "verdict": "fail"}]}
    unmeasured = {"rows": [{"point": "a", "widgets": 300, "verdict": "skip", "detail": "capped profile skipped"}]}
    assert vo.classify_speed(ok)[0] == vo.PASS
    assert vo.classify_speed(over)[0] == vo.BUDGET
    assert vo.classify_speed(unmeasured)[0] == vo.UNVERIFIED
    assert vo.classify_speed({"rows": []})[0] == vo.MISSING


def test_crashed_shard_is_a_crash_even_when_other_shards_summarise():
    result = CommandResult(code=1, seconds=1.0, stdout=_summary(100), stderr="", crashed=True)
    assert _judge_pytest("unit-py311", result, require_pass=True).status == vo.CRASH


def test_overall_is_pass_only_when_everything_that_ran_passed():
    assert vo.overall([vo.PASS, vo.SKIP]) == vo.PASS
    assert vo.overall([]) == vo.UNVERIFIED
    assert vo.overall([vo.SKIP]) == vo.SKIP
    for bad in (vo.CRASH, vo.TIMEOUT, vo.MISSING, vo.UNVERIFIED, vo.WARNINGS, vo.BUDGET, vo.FAIL):
        assert vo.overall([vo.PASS, bad]) == bad


def test_checks_summary_exit_codes(capsys):
    def row(status):
        return GateResult("g", status, 0.0, "")

    assert _summarize([row(vo.PASS), row(vo.SKIP)]) == 0
    assert _summarize([row(vo.PASS), row(vo.UNVERIFIED)]) == 3
    assert _summarize([row(vo.SKIP)]) == 3
    for bad in (vo.FAIL, vo.TIMEOUT, vo.CRASH, vo.MISSING, vo.BUDGET):
        assert _summarize([row(vo.PASS), row(bad)]) == 1
    out = capsys.readouterr().out
    assert out.count("form-builder checks: PASS") == 1
    assert "NOT VERIFIED" in out and "FAIL (g=" in out


def test_production_overall_treats_unsupported_and_blocked_as_not_verified():
    assert _overall({"pass": 5}) == "pass"
    assert _overall({"pass": 5, "not_applicable": 1}) == "pass"
    assert _overall({"pass": 5, "unsupported": 1}) == "unsupported"
    assert _overall({"pass": 5, "blocked": 1}) == "blocked"
    assert _overall({"pass": 5, "crash": 1, "fail": 1}) == "crash"
    assert _overall({}) == "unverified"


def test_local_exit_codes_map_to_distinct_statuses():
    assert _local_outcome("g", 0, 1.0, "").status == "pass"
    assert _local_outcome("g", 1, 1.0, "").status == "fail"
    assert _local_outcome("g", -11, 1.0, "").status == "crash"
    assert _local_outcome("g", 3, 1.0, "form-builder checks: NOT VERIFIED (pg93=unverified)").status == "unverified"
    assert _local_outcome("g", 3, 1.0, "form-builder checks: NOT VERIFIED (unit=warnings)").status == "warnings"


def test_recorded_floors_name_real_gates_and_are_consistent():
    from testing.run_form_builder_checks import _GATE_RUNNERS

    floors = vo.load_floors()
    assert floors, "testing/collection_floors.json is missing or empty"
    assert set(floors) <= set(_GATE_RUNNERS)
    for name, floor in floors.items():
        assert 0 < floor["passed"] <= floor["selected"], name
