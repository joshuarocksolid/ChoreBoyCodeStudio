import cProfile, json, os, pstats, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen"); os.environ["CBCS_FB_VALIDATE"] = "0"
root = os.environ["BENCH_ROOT"]; sys.path.insert(0, root); os.chdir(root)
from app.qt.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from tests.form_builder.perf import m5_paths as m5
specs, teardown = m5.shell_group()
spec = [s for s in specs if s.point == "m5 view code refresh"][0]
for _ in range(3):
    spec.prepare(); spec.fn()
spec.prepare()
p = cProfile.Profile(); p.enable(); spec.fn(); p.disable()
st = pstats.Stats(p); rows = {}; total = 0
for (f, l, fn), (cc, nc, tt, ct, _c) in st.stats.items():
    k = "%s:%s" % (f.replace(root + "/", ""), fn); prev = rows.get(k, [0, 0, 0]); rows[k] = [prev[0] + nc, 0, 0]; total += nc
json.dump({"refresh": {"total_calls": total, "funcs": rows}}, open(os.environ["BENCH_OUT"], "w"))
teardown(); os._exit(0)
