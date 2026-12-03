import os, sys, time, gc, json
root = os.environ["BENCH_ROOT"]; sys.path.insert(0, root); os.chdir(root)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from tests.form_builder.perf import harness as h
form = h.reference_form(300, 1505)
doc = h.read_ui(form.xml, allocator=h.IdAllocator()).document
gc.disable()
for _ in range(50): tuple(doc.iter_preorder())
ts = []
for _ in range(400):
    t = time.process_time(); tuple(doc.iter_preorder()); ts.append(time.process_time() - t)
ts.sort()
json.dump({"rows": {"preorder walk (609 nodes)": [ts[200] * 1000, ts[380] * 1000]}}, open(os.environ["BENCH_OUT"], "w"))
os._exit(0)
