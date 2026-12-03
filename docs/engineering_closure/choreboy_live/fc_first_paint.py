"""Child for the cold-fontconfig probe: time QApplication -> fonts -> first paint.

Run under /opt/freecad/AppRun (confined by the freecad AppArmor profile).
Prints one JSON line. Nothing here writes outside stdout.
"""
import json
import os
import sys
import time

t0 = time.perf_counter()
from PySide6 import QtGui, QtWidgets  # noqa: E402

t_imp = time.perf_counter()
app = QtWidgets.QApplication([])
t_app = time.perf_counter()
fams = len(QtGui.QFontDatabase.families())
t_fam = time.perf_counter()
w = QtWidgets.QWidget()
lay = QtWidgets.QVBoxLayout(w)
for cls in (QtWidgets.QLabel, QtWidgets.QLineEdit, QtWidgets.QPushButton, QtWidgets.QComboBox, QtWidgets.QTextEdit):
    x = cls()
    if hasattr(x, "setText"):
        x.setText("The quick brown fox")
    lay.addWidget(x)
w.resize(480, 360)
w.show()
app.processEvents()
t_show = time.perf_counter()
w.grab()
app.processEvents()
t_paint = time.perf_counter()
print(
    "FCJSON "
    + json.dumps(
        {
            "import_pyside_s": round(t_imp - t0, 3),
            "qapp_s": round(t_app - t_imp, 3),
            "families_s": round(t_fam - t_app, 3),
            "show_s": round(t_show - t_fam, 3),
            "grab_paint_s": round(t_paint - t_show, 3),
            "inproc_total_s": round(t_paint - t0, 3),
            "families": fams,
            "platform": app.platformName(),
        }
    )
)
sys.stdout.flush()
os._exit(0)
