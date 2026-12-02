"""Feature registration (CONTRACTS.md sections 1 and 11).

Module-level imports stay on the standard library, ``typing``, and
``app.bootstrap.qt_binding_choice``. Qt and the tab provider are imported
inside ``install_form_builder``. ``form_builder_enabled`` does not import Qt.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from app.bootstrap.qt_binding_choice import select_binding

if TYPE_CHECKING:
    from app.shell.shell_composition_context import ShellCompositionContext

#: ``CBCS_FORM_BUILDER=0`` hides the feature even on PySide6.
KILL_SWITCH_ENV = "CBCS_FORM_BUILDER"

#: Tab-content provider id registered by this feature.
PROVIDER_ID = "form-builder.ui"

_START_ENTRIES = (
    {
        "id": "adopt-loaded-form",
        "title": "Adopt a form your code already loads",
        "action": "adopt_form",
    },
)


def form_builder_enabled() -> bool:
    """True when the kill switch is off and the active binding is PySide6.

    ``select_binding`` is the import-free equivalent of ``IS_QT6``. An
    ``ImportError`` means no binding can be chosen, so the feature stays off.
    """
    if os.environ.get(KILL_SWITCH_ENV, "1") == "0":
        return False
    try:
        return select_binding() == "PySide6"
    except ImportError:
        return False


def install_form_builder(ctx: "ShellCompositionContext") -> None:
    """Register the ``.ui`` provider, the New form tab, and the run, package
    and adopt hooks.

    Qt and shell imports stay inside this function so importing the module
    on PySide2 does not load a binding. ``form_builder_enabled`` is the gate.
    ``RememberingFormTabProvider`` owns ``.ui`` files and records recent forms.
    Sessions start when a tab opens.
    """
    from app.features.form_builder.integration.new_form import (
        RememberingFormTabProvider,
        attach_new_form,
        bind_adopt_entry,
        perform_create,
    )
    from app.features.form_builder.engine.project.written_files import set_written_file_listener
    from app.features.form_builder.engine.shell_commands import shortcut_rows
    from app.features.form_builder.integration.keys_ext import extra_shortcut_rows
    from app.features.form_builder.integration.form_menu import register_form_menu
    from app.features.form_builder.qtside.data_panel.column_insert_hooks import (
        register_search_screen,
    )
    from app.shell.shell_composition_context import bind_private_attrs
    from app.shell.shortcut_preferences import ShortcutCommand, register_shortcut_commands

    window = ctx.w

    def _note_written(paths: object) -> None:
        from app.qt.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return
        for widget in app.topLevelWidgets():
            workflow = getattr(widget, "_external_file_change_workflow", None)
            note = getattr(workflow, "note_own_writes", None)
            if callable(note):
                note(paths)
                return

    set_written_file_listener(_note_written)

    def save_form(ui_path: str) -> str:
        from app.packaging.form_files import save_packaged_form

        project = getattr(window, "_loaded_project", None)
        root = getattr(project, "project_root", None)
        if not root:
            return "Open a project before saving the form."
        return save_packaged_form(str(root), ui_path)

    def add_pictures(ui_path: str) -> str:
        from app.packaging.form_files import add_packaged_pictures

        project = getattr(window, "_loaded_project", None)
        root = getattr(project, "project_root", None)
        if not root:
            return "Open a project before adding pictures."
        return add_packaged_pictures(str(root), ui_path)

    def adopt(ui_path: str) -> None:
        from app.features.form_builder.integration.adopt_flow import adopt_from_tree

        adopt_from_tree(window, ui_path)

    def adopt_start() -> None:
        from app.features.form_builder.integration.adopt_flow import adopt_from_start

        adopt_from_start(window)

    def go_to_widget() -> bool:
        """Ctrl+R in a form tab. False lets the shell run Go to Symbol."""
        mod = sys.modules.get("app.features.form_builder.integration.surface")
        surface_cls = getattr(mod, "FormSurface", None) if mod is not None else None
        if surface_cls is None:
            return False
        surface = getattr(window, "_form_undo_surface", None)
        if surface is None or not isinstance(surface, surface_cls) or not surface.isVisible():
            return False
        return bool(surface.go_to_widget())

    def open_search_screen(table_name: str) -> None:
        from app.features.form_builder.qtside.dialogs.search_screen import (
            open_search_screen as _open_search_screen,
            register_form_creator,
        )

        register_form_creator(perform_create)
        _open_search_screen(table_name)

    window._tab_content_registry.register(RememberingFormTabProvider())
    attach_new_form(window)
    bind_adopt_entry(adopt_start)
    register_shortcut_commands(
        tuple(
            ShortcutCommand(action_id, label, shortcut, category)
            for action_id, label, shortcut, category in shortcut_rows() + extra_shortcut_rows()
        )
    )
    _refresh_shortcut_maps(window)
    register_form_menu(window)
    register_search_screen(open_search_screen)
    bind_private_attrs(
        window,
        {
            "_form_builder_save_form": save_form,
            "_form_builder_add_pictures": add_pictures,
            "_form_builder_adopt_form": adopt,
            "_form_builder_go_to_widget": go_to_widget,
            "_form_builder_start_entries": _START_ENTRIES,
        },
    )
    _reset_preview_on_quit()
    from app.features.form_builder.integration.run_links_ext import install_console_hook

    install_console_hook()
    from app.features.form_builder.integration.find_ext import install_find
    from app.features.form_builder.integration.rename_ext import install_rename

    install_find(window)
    install_rename(window)
    from app.features.form_builder.integration.form_removal import install_form_removal

    install_form_removal(window)
    from app.features.form_builder.integration.form_move import install_form_move

    install_form_move(window)


def _refresh_shortcut_maps(window: object) -> None:
    """Re-read keybindings now that form rows are known ids."""
    from app.shell.shortcut_preferences import (
        build_effective_shortcut_map,
        parse_shortcut_overrides,
    )

    service = getattr(window, "_settings_service", None)
    load_global = getattr(service, "load_global", None)
    if not callable(load_global):
        return
    overrides = parse_shortcut_overrides(load_global())
    setattr(window, "_shortcut_overrides", overrides)
    setattr(window, "_effective_shortcuts", build_effective_shortcut_map(overrides))


def ensure_schema_services_registered() -> None:
    """Register the schema helper and PostgreSQL tester on first form/connection use."""
    _register_schema_services()


def _register_schema_services() -> None:
    """The editor learns the helper and the PostgreSQL tester lazily on first use."""

    if getattr(_register_schema_services, "done", False):
        return
    from app.features.form_builder.engine.data.schema_cache import postgres_tester
    from app.features.form_builder.engine.data.tester import set_connection_tester
    from app.features.form_builder.qtside.schema_runner import register_schema_runner

    register_schema_runner()
    set_connection_tester(postgres_tester)
    _register_schema_services.done = True  # type: ignore[attr-defined]


def _reset_preview_on_quit() -> None:
    """The shell cannot import this feature. The quit hook lives here."""
    if getattr(_reset_preview_on_quit, "done", False):
        return
    from app.qt.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return

    def _reset_if_loaded() -> None:
        mod = sys.modules.get("app.features.form_builder.qtside.preview.pool")
        pool_cls = getattr(mod, "PreviewPool", None) if mod is not None else None
        if pool_cls is not None:
            pool_cls.reset_shared()

    app.aboutToQuit.connect(_reset_if_loaded)
    _reset_preview_on_quit.done = True  # type: ignore[attr-defined]


__all__ = [
    "KILL_SWITCH_ENV",
    "PROVIDER_ID",
    "ensure_schema_services_registered",
    "form_builder_enabled",
    "install_form_builder",
]
