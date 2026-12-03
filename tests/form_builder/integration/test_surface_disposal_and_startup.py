"""Regression checks for FormSurface disposal and deferred startup imports."""

from __future__ import annotations

import gc
import importlib.util
import sys
import weakref
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("app.qt.QtWidgets", exc_type=ImportError)

from app.features.form_builder.engine.commands.catalog import SetProperty  # noqa: E402
from app.features.form_builder.engine.ui4.values import StringValue  # noqa: E402
from app.features.form_builder.install import form_builder_enabled  # noqa: E402
from app.features.team_sync.install import make_team_sync_service  # noqa: E402
from app.qt import QtCore  # noqa: E402
from app.shell.main_window import MainWindow  # noqa: E402
from testing.main_window_shutdown import shutdown_main_window_for_test  # noqa: E402

pytestmark = pytest.mark.unit

_FORM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>OrderForm</class>
 <widget class="QWidget" name="OrderForm">
  <layout class="QVBoxLayout" name="mainLayout">
   <item>
    <widget class="QPushButton" name="saveButton">
     <property name="text"><string>Save</string></property>
    </widget>
   </item>
  </layout>
 </widget>
 <resources/>
 <connections/>
</ui>
"""


def _require_feature() -> None:
    if not form_builder_enabled():
        pytest.skip("form builder is registered on PySide6")


def _drain_deferred_deletes(qapp: Any) -> None:
    qevent = getattr(QtCore, "QEvent")
    qcoreapp = getattr(QtCore, "QCoreApplication")
    ev_del = getattr(getattr(qevent, "Type", qevent), "DeferredDelete")
    ev_del_int = int(getattr(ev_del, "value", ev_del))
    for _ in range(4):
        qapp.processEvents()
        qcoreapp.sendPostedEvents(None, ev_del_int)
        gc.collect()


def test_edited_form_surfaces_dispose_completely_on_tab_close(
    tmp_path: Path, qapp: Any
) -> None:
    """Closing an edited form tab releases MainWindow hooks, FormSurface, and FormSession."""
    _require_feature()
    window = MainWindow(state_root=str((tmp_path / "state").resolve()))
    surface_refs = []
    session_refs = []
    try:
        center = window._center_stack  # noqa: SLF001
        if center is not None:
            center.setCurrentIndex(1)
        window.resize(1200, 800)
        window.show()
        qapp.processEvents()

        for cycle in range(5):
            ui_path = tmp_path / f"order_{cycle}.ui"
            ui_path.write_text(_FORM_XML, encoding="utf-8")
            assert window._editor_tab_factory.open_file_in_editor(str(ui_path))  # noqa: SLF001
            qapp.processEvents()
            surface = window._tab_content_registry.surface_for_path(str(ui_path))  # noqa: SLF001
            assert surface is not None
            surface_refs.append(weakref.ref(surface))
            session_refs.append(weakref.ref(surface.session))

            # Commit an edit so handler_checks_bridge and LogicPanel queue idle work,
            # and ensure shell undo / return hooks are bound to MainWindow.
            button = next(
                (
                    node
                    for node in surface.session.document.iter_preorder()
                    if getattr(node, "object_name", None) == "saveButton"
                ),
                None,
            )
            assert button is not None
            surface.session.log.execute(
                SetProperty(
                    owner=button.id,
                    name="text",
                    value=StringValue(f"Save {cycle}"),
                )
            )
            surface._bind_shell_undo()  # noqa: SLF001
            assert getattr(window, "_form_undo_surface", None) is surface

            del button
            del surface
            window._editor_tab_workflow.close_tab_discarding_edits(  # noqa: SLF001
                str(ui_path), skip_close_blockers=True
            )
            _drain_deferred_deletes(qapp)

            assert getattr(window, "_form_undo_surface", None) is None
            assert getattr(window, "_form_return_from_code", None) is None

        assert all(ref() is None for ref in surface_refs)
        assert all(ref() is None for ref in session_refs)
    finally:
        shutdown_main_window_for_test(window, qapp)


def test_team_sync_install_defers_service_module_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """make_team_sync_service avoids eagerly importing app.features.team_sync.core.service."""
    monkeypatch.delenv("CBCS_TEAM_SYNC_FAKE", raising=False)
    prior = sys.modules.pop("app.features.team_sync.core.service", None)
    real_find_spec = importlib.util.find_spec
    try:
        # Simulate dulwich present: real IdleTeamSync returned without importing core.service.
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *args, **kwargs: object() if name == "dulwich" else real_find_spec(name, *args, **kwargs),
        )
        service, dormant, is_fake = make_team_sync_service()
        assert service is not None
        assert dormant is False
        assert is_fake is False
        assert "app.features.team_sync.core.service" not in sys.modules

        # Simulate dulwich absent: dormant fake fallback without importing core.service.
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *args, **kwargs: None if name == "dulwich" else real_find_spec(name, *args, **kwargs),
        )
        fallback_service, fallback_dormant, fallback_fake = make_team_sync_service()
        assert fallback_service is not None
        assert fallback_dormant is True
        assert fallback_fake is True
        assert "app.features.team_sync.core.service" not in sys.modules
    finally:
        if prior is not None:
            sys.modules["app.features.team_sync.core.service"] = prior
