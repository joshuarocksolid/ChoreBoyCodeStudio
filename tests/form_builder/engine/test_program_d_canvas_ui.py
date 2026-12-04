# pyright: reportAttributeAccessIssue=false
"""Program D regression tests for InsertFormRow(QLabel), standalone qrc imports, and Data UI panels."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from app.features.form_builder.engine.commands.catalog import SetProperty
from app.features.form_builder.engine.commands.catalog_ext.drop import InsertFormRow
from app.features.form_builder.engine.project.create import create_form
from app.features.form_builder.engine.project.forms import FormScope
from app.features.form_builder.engine.project.fs import OsFileSystem
from app.features.form_builder.engine.project.picture_adopt import plan_add
from app.features.form_builder.engine.project.save import write_generated
from app.features.form_builder.engine.session import FormSession
from app.features.form_builder.engine.ui4.nodes import LayoutNode
from app.features.form_builder.engine.ui4.spec import Fragment, NodeSpec, PropertyEntry
from app.features.form_builder.engine.ui4.values import IconSetValue, ResourcePixmap, StringValue
from app.features.form_builder.qtside.data_panel.chrome import chrome_qss
from app.features.form_builder.qtside.data_panel.panel import DataPanel
from app.features.form_builder.qtside.inspector.pane import InspectorPane
from app.features.form_builder.qtside.preview.child.modules import release_resources
from app.features.form_builder.qtside.realize import Realizer
from app.qt.QtWidgets import QScrollArea, QWidget
from app.shell.theme_tokens import ShellThemeTokens

pytestmark = pytest.mark.unit

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _blank_scope(path: str = "summary.ui") -> FormScope:
    return FormScope(
        kind="external",
        ui_path=path,
        project_root=None,
        generated_path=None,
        window_path=None,
        module_name=None,
    )


def test_insert_form_row_places_qlabel_in_field_column_without_conflict() -> None:
    ui = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Summary</class>
 <widget class="QWidget" name="Summary">
  <layout class="QFormLayout" name="formLayout"/>
 </widget>
 <resources/>
 <connections/>
</ui>
"""
    session = FormSession.open(ui, path="summary.ui", scope=_blank_scope())
    layout = session.document.root.layout
    assert isinstance(layout, LayoutNode)
    spec = NodeSpec(
        "widget",
        None,
        (("class_name", "QLabel"), ("object_name", "grandTotalLabel")),
        (PropertyEntry("property", "text", StringValue("$0.00")),),
    )
    with session.log.transaction("Insert summary label") as txn:
        label_id, field_id = txn.execute(InsertFormRow(layout.id, 0, fragment=Fragment((spec,))))
    assert label_id != field_id
    items = session.document.node(layout.id).children("layout_items")
    assert len(items) == 2
    roles = {item.column: item.children("content")[0].object_name for item in items}
    assert roles[1] == "grandTotalLabel"
    assert roles[0] != "grandTotalLabel"


def test_saved_project_form_with_qrc_imports_standalone_from_project_root(tmp_path: Path) -> None:
    root = tmp_path / "app_res"
    (root / "cbcs").mkdir(parents=True)
    (root / "cbcs" / "project.json").write_text('{"schema_version": 2, "name": "ResApp"}\n', encoding="utf-8")
    src = tmp_path / "dot.png"
    src.write_bytes(_PNG)

    fs = OsFileSystem()
    create_form(str(root), "main", fs, template="widget")
    ui_path = root / "forms" / "main.ui"
    scope = FormScope(
        kind="project",
        ui_path=str(ui_path),
        project_root=str(root),
        generated_path=str(root / "forms" / "ui_main.py"),
        window_path=str(root / "forms" / "main_window.py"),
        module_name="forms.ui_main",
    )
    session = FormSession.open(ui_path.read_text(encoding="utf-8"), path=scope.ui_path, scope=scope)
    plan = plan_add(session.document, scope.ui_path, str(root), [str(src)])
    with session.log.transaction(plan.label) as txn:
        for cmd in plan.commands:
            txn.execute(cmd)
        txn.execute(
            SetProperty(
                session.document.root.id,
                "windowIcon",
                IconSetValue(normaloff=ResourcePixmap(plan.outcome.resource_paths[0])),
            )
        )
    ui_text = session.text()
    ui_path.write_text(ui_text, encoding="utf-8")

    result = write_generated(scope, session.document, ui_text.encode("utf-8"), fs)
    assert result.text_written is True
    ui_py = (root / "forms" / "ui_main.py").read_text(encoding="utf-8")
    assert "import forms.resources_rc" in ui_py
    assert (root / "forms" / "resources_rc.py").is_file()

    # Verify clean standalone import using ONLY project_root on sys.path.
    saved_modules = {k: v for k, v in sys.modules.items() if k == "forms" or k.startswith("forms.") or k == "resources_rc"}
    for key in list(saved_modules):
        sys.modules.pop(key, None)
    sys.path.insert(0, str(root))
    try:
        mod = importlib.import_module("forms.ui_main")
        assert hasattr(mod, "Ui_Main")
        assert "forms.resources_rc" in sys.modules
    finally:
        sys.path.remove(str(root))
        for key in [k for k in list(sys.modules) if k == "forms" or k.startswith("forms.")]:
            # Unregister forms.resources_rc first, or Qt keeps reading its freed bytes.
            release_resources(sys.modules.pop(key, None))
        sys.modules.update(saved_modules)


def test_inspector_data_tab_and_left_data_panel_use_scroll_areas_and_theme_buttons(qapp) -> None:
    del qapp
    ui = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Form</class>
 <widget class="QWidget" name="Form"/>
 <resources/>
 <connections/>
</ui>
"""
    session = FormSession.open(ui, path="form.ui", scope=_blank_scope("form.ui"))
    realizer = Realizer(session)
    pane = InspectorPane(session, realizer, data_tab=True, on_leave=lambda: None)
    try:
        data_scroll = pane.findChild(QScrollArea, "formBuilder.dataScroll")
        assert data_scroll is not None
        assert data_scroll.widget() is pane.data
    finally:
        pane.close()
        pane.deleteLater()

    class _StubWorkbench(QWidget):
        def __init__(self, sess: FormSession) -> None:
            super().__init__()
            self.session = sess

    wb = _StubWorkbench(session)
    panel = DataPanel(wb)
    try:
        assert panel.layout() is not None
    finally:
        panel.close()
        wb.close()
        wb.deleteLater()

    dark = ShellThemeTokens(
        window_bg="#181A1F",
        panel_bg="#21252B",
        editor_bg="#1E2228",
        text_primary="#E6EDF3",
        text_muted="#9BA3B0",
        border="#363C46",
        accent="#58A6FF",
        gutter_bg="#1E2228",
        gutter_text="#7D8590",
        line_highlight="#2A2F38",
        is_dark=True,
        input_bg="#282C34",
        tree_hover_bg="#2C313A",
    )
    qss = chrome_qss(dark, "formBuilder.dataPanel")
    assert "QPushButton { background: #282C34; color: #E6EDF3;" in qss
    assert "QScrollArea" in qss


def test_steps_expander_emits_qaction_triggered_and_button_clicked_without_keyerror(tmp_path: Path) -> None:
    from app.features.form_builder.engine.codegen.api import generate_form_module
    from app.features.form_builder.engine.ids import IdAllocator
    from app.features.form_builder.engine.ui4.reader import read_ui

    ui = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Desk</class>
 <widget class="QMainWindow" name="Desk">
  <property name="cbcsLogic" stdset="0"><string notr="true">{"version":1}</string></property>
  <widget class="QWidget" name="centralwidget">
   <layout class="QVBoxLayout" name="rootLayout">
    <item>
     <widget class="QPushButton" name="goBtn">
      <property name="cbcsOnClicked" stdset="0"><string notr="true">[{"do": "call", "method": "run_it"}]</string></property>
     </widget>
    </item>
   </layout>
  </widget>
  <action name="actionRun">
   <property name="text"><string>Run</string></property>
   <property name="cbcsOnTriggered" stdset="0"><string notr="true">[{"do": "call", "method": "run_it"}]</string></property>
  </action>
 </widget>
 <resources/>
 <connections/>
</ui>
"""
    doc = read_ui(ui, allocator=IdAllocator()).document
    scope = FormScope(
        kind="project",
        ui_path=str(tmp_path / "forms" / "desk.ui"),
        project_root=str(tmp_path),
        generated_path=str(tmp_path / "forms" / "ui_desk.py"),
        window_path=str(tmp_path / "forms" / "desk_window.py"),
        module_name="forms.ui_desk",
    )
    res = generate_form_module(doc, scope=scope, source_bytes=ui.encode("utf-8"))
    assert res.text is not None
    assert not [d for d in res.diagnostics if d.code == "FB504"]
    assert "def _cbcs_actionRun_triggered(" in res.text
    assert "def _cbcs_goBtn_clicked(" in res.text
    assert "self.actionRun.triggered" in res.text
    assert "self.goBtn.clicked" in res.text
