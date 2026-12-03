"""One independent process sample of the regressed speed rows.

Usage: AppRun bench_rows.py REPO_ROOT OUT_JSON [--code-refresh]

Uses the tree's own tests/form_builder/perf/harness.py (identical in C and D)
so the rows measure exactly what tools/form_builder_speed.py measures.
"""
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["CBCS_FB_VALIDATE"] = "0"

root = os.path.abspath(os.environ["BENCH_ROOT"])
out = os.environ["BENCH_OUT"]
code_refresh = os.environ.get("BENCH_CODE_REFRESH") == "1"
sys.path.insert(0, root)
os.chdir(root)

from app.qt.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from app.features.form_builder.engine.ids import IdAllocator  # noqa: E402,F401
from tests.form_builder.perf import harness as h  # noqa: E402
from tests.form_builder.perf.reference import reference_form  # noqa: E402

SAMPLES = int(os.environ.get("BENCH_SAMPLES", "15"))
WARMUP = int(os.environ.get("BENCH_WARMUP", "3"))

form = h.reference_form(300, 1505) if hasattr(h, "reference_form") else reference_form(300, 1505)
document = h.read_ui(form.xml, allocator=h.IdAllocator()).document
rows = {}
t0 = time.time()
# Same order as _collect: realize, (outline), open, ..., codegen/save.
for row in h._realize_rows(form, SAMPLES, WARMUP, False, False):
    rows[row.point] = (row.p50, row.p95, row.verdict, row.detail)
row = h._open_read_build_row(form, SAMPLES, WARMUP, False, False)
rows[row.point] = (row.p50, row.p95, row.verdict, row.detail)
for row in h._codegen_and_save(document, form, SAMPLES, WARMUP, False, False):
    rows[row.point] = (row.p50, row.p95, row.verdict, row.detail)
if code_refresh:
    m5 = __import__("tests.form_builder.perf.m5_paths", fromlist=["x"])
    specs, teardown = m5.shell_group()
    try:
        for spec in specs:
            if spec.point != "m5 view code refresh":
                continue
            row, _dist = h._timed(
                spec.point, spec.widgets, spec.fn, spec.budget_ms,
                samples=SAMPLES, warmup=WARMUP, enforce_absolute=False, wall_on=False,
                prepare=spec.prepare, cleanup=spec.cleanup,
            )
            rows[row.point] = (row.p50, row.p95, row.verdict, row.detail)
    finally:
        teardown()
with open(out, "w") as fh:
    json.dump({"rows": rows, "secs": time.time() - t0, "py": sys.version.split()[0]}, fh)
sys.stdout.flush()
os._exit(0)
