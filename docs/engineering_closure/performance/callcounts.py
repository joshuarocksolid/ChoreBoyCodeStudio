"""Deterministic call-count profile of the four regressed paths. Env: BENCH_ROOT, BENCH_OUT (json)."""
import cProfile
import json
import os
import pstats
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["CBCS_FB_VALIDATE"] = "0"
root = os.path.abspath(os.environ["BENCH_ROOT"])
sys.path.insert(0, root)
os.chdir(root)
from app.qt.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication([])
import importlib  # noqa: E402

from tests.form_builder.perf import harness as h  # noqa: E402

realize = importlib.import_module("app.features.form_builder.qtside.realize")
session_mod = importlib.import_module("app.features.form_builder.engine.session")
forms = importlib.import_module("app.features.form_builder.engine.project.forms")
outline_mod = importlib.import_module("app.features.form_builder.integration.workbench")
inspector_mod = importlib.import_module("app.features.form_builder.qtside.inspector")
geometry_mod = importlib.import_module("app.features.form_builder.qtside.canvas.geometry")
hit_index_mod = importlib.import_module("app.features.form_builder.engine.query.hit_index")
form = h.reference_form(300, 1505)
document = h.read_ui(form.xml, allocator=h.IdAllocator()).document
generate = h._load_generate()
held = []


def open_full():
    session, realizer = h._open_realized(form.xml, session_mod, forms, realize)
    host = QWidget()
    outline = outline_mod.OutlinePane(lambda _n: None, lambda _c: None, host)
    outline.rebuild(session.document, session.selection.state.current)
    inspector = inspector_mod.InspectorPane(session, realizer, data_tab=False, on_leave=lambda: None)
    inspector.flush()
    realizer.root_widget.show()
    index = hit_index_mod.HitIndex(geometry_mod.LiveGeometrySource(realizer))
    index.ensure_fresh()
    held.extend((inspector, outline, host, realizer, session))


def realize_only():
    session, realizer = h._open_realized(form.xml, session_mod, forms, realize)
    held.extend((realizer, session))


def codegen():
    generate(document, form.xml.encode("utf-8"))


def save():
    text = h.write_ui(document).text
    generate(document, text.encode("utf-8"))


result = {}
for name, fn in (("realize", realize_only), ("open", open_full), ("codegen", codegen), ("save", save)):
    for _ in range(3):
        fn()
    prof = cProfile.Profile()
    prof.enable()
    fn()
    prof.disable()
    st = pstats.Stats(prof)
    rows = {}
    total = 0
    for (fname, line, func), (cc, nc, tt, ct, _callers) in st.stats.items():
        rel = fname.replace(root + "/", "")
        key = "%s:%s" % (rel, func)
        prev = rows.get(key, [0, 0.0, 0.0])
        rows[key] = [prev[0] + nc, prev[1] + tt * 1000, prev[2] + ct * 1000]
        total += nc
    result[name] = {"total_calls": total, "funcs": rows}
with open(os.environ["BENCH_OUT"], "w") as fh:
    json.dump(result, fh)
os._exit(0)
