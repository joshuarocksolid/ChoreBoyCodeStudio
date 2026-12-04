"""Per-phase CPU breakdown of the harness 'read + build' open. Env: BENCH_ROOT, BENCH_OUT, BENCH_PROFILE(optional .prof path)."""
import gc
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["CBCS_FB_VALIDATE"] = "0"
root = os.path.abspath(os.environ["BENCH_ROOT"])
sys.path.insert(0, root)
os.chdir(root)
from app.qt.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication([])
from tests.form_builder.perf import harness as h  # noqa: E402
import importlib  # noqa: E402

realize = importlib.import_module("app.features.form_builder.qtside.realize")
session_mod = importlib.import_module("app.features.form_builder.engine.session")
forms = importlib.import_module("app.features.form_builder.engine.project.forms")
outline_mod = importlib.import_module("app.features.form_builder.integration.workbench")
inspector_mod = importlib.import_module("app.features.form_builder.qtside.inspector")
geometry_mod = importlib.import_module("app.features.form_builder.qtside.canvas.geometry")
hit_index_mod = importlib.import_module("app.features.form_builder.engine.query.hit_index")
form = h.reference_form(300, 1505)
scope = forms.FormScope(
    kind="project", ui_path="/tmp/forms/speed_form.ui", project_root="/tmp",
    generated_path="/tmp/forms/ui_speed_form.py", window_path="/tmp/forms/speed_form_window.py",
    module_name="forms.ui_speed_form", window_module_name="forms.speed_form_window",
)
phases = {}
held = []
prof = None
if os.environ.get("BENCH_PROFILE"):
    import cProfile
    prof = cProfile.Profile()


def tick(name, t0):
    t1 = time.process_time()
    phases.setdefault(name, []).append((t1 - t0) * 1000.0)
    return t1


def once(record):
    t = time.process_time()
    session = session_mod.FormSession.open(form.xml, path="/tmp/cbcs-speed.ui", scope=scope)
    t = tick("session.open", t) if record else t
    realizer = realize.Realizer(session)
    realizer.build()
    t = tick("realizer.build", t) if record else t
    host = QWidget()
    outline = outline_mod.OutlinePane(lambda _n: None, lambda _c: None, host)
    outline.rebuild(session.document, session.selection.state.current)
    t = tick("outline", t) if record else t
    inspector = inspector_mod.InspectorPane(session, realizer, data_tab=False, on_leave=lambda: None)
    t = tick("inspector.init", t) if record else t
    inspector.flush()
    t = tick("inspector.flush", t) if record else t
    realizer.root_widget.show()
    t = tick("show", t) if record else t
    index = hit_index_mod.HitIndex(geometry_mod.LiveGeometrySource(realizer))
    index.ensure_fresh()
    t = tick("hitindex", t) if record else t
    held.extend((inspector, outline, host, realizer, session))


def cleanup():
    while held:
        item = held.pop()
        rw = getattr(item, "root_widget", None)
        if rw is not None:
            try:
                rw.hide()
            except RuntimeError:
                pass
        d = getattr(item, "dispose", None)
        if callable(d):
            d()
        else:
            dl = getattr(item, "deleteLater", None)
            if callable(dl):
                dl()
    app.processEvents()


gc.collect()
gc.disable()
for _ in range(3):
    once(False)
    cleanup()
for i in range(int(os.environ.get("BENCH_SAMPLES", "15"))):
    t0 = time.process_time()
    if prof is not None:
        prof.enable()
    once(True)
    if prof is not None:
        prof.disable()
    phases.setdefault("total", []).append((time.process_time() - t0) * 1000.0)
    cleanup()
gc.enable()
if prof is not None:
    prof.dump_stats(os.environ["BENCH_PROFILE"])
med = {k: sorted(v)[len(v) // 2] for k, v in phases.items()}
with open(os.environ["BENCH_OUT"], "w") as fh:
    json.dump({"rows": {k: [v, None] for k, v in med.items()}}, fh)
os._exit(0)
