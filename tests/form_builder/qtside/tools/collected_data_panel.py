# pyright: reportAttributeAccessIssue=false
"""Leave a parentless host and its Data panel to Python's cyclic collector, six times.

The parent test asserts the exit status and the closing line. Usage: ``collected_data_panel ROOT``.
"""

from __future__ import annotations

import gc
import os
import sys
from pathlib import Path


def main(root: Path) -> None:
    from app.features.form_builder.engine.project.forms import FormScope
    from app.features.form_builder.engine.session import FormSession
    from app.features.form_builder.qtside.data_panel.panel import DataPanel
    from app.qt.QtWidgets import QApplication, QWidget
    from tests.form_builder.engine.test_m8_3c_list import _source, _widgets, _xml

    app = QApplication.instance() or QApplication([])
    text = _xml(_source(500), _widgets())
    for round_index in range(6):
        forms = root / str(round_index) / "forms"
        forms.mkdir(parents=True)
        ui_path = forms / "customers.ui"
        ui_path.write_text(text, encoding="utf-8")
        scope = FormScope(
            kind="project",
            ui_path=str(ui_path),
            project_root=str(forms.parent),
            generated_path=str(forms / "ui_customers.py"),
            window_path=str(forms / "customers_window.py"),
            module_name="forms.ui_customers",
        )
        host = QWidget()
        host.session = FormSession.open(text, path=str(ui_path), scope=scope)  # type: ignore[attr-defined]
        DataPanel(host).show()
        del host
        gc.collect()
    print("collected" if app is not None else "no app", flush=True)


if __name__ == "__main__":
    # No sys.exit: the macOS FreeCAD 3.9 runtime aborts when SystemExit unwinds
    # with Qt state alive (see form_shutdown_probe). A crash still exits non-zero.
    main(Path(sys.argv[1] if len(sys.argv) > 1 else os.getcwd()))
