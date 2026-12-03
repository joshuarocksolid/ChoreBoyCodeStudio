import os, sys, hashlib
root = os.environ["BENCH_ROOT"]; sys.path.insert(0, root); os.chdir(root)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from app.qt.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from tests.form_builder.perf import harness as h
form = h.reference_form(300, 1505)
doc = h.read_ui(form.xml, allocator=h.IdAllocator()).document
r = h._load_generate()(doc, form.xml.encode("utf-8"))
w = h.write_ui(doc).text
print("gen", hashlib.sha256(r.text.encode()).hexdigest()[:16], len(r.text), "ui", hashlib.sha256(w.encode()).hexdigest()[:16], "xml", hashlib.sha256(form.xml.encode()).hexdigest()[:16])
sys.stdout.flush(); os._exit(0)
