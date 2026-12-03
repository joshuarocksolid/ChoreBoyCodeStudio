"""View Python code: the read-only split beside the canvas (M5.5a, UX-PREV-004, D22, R3 181).

Form > View Python code and Ctrl+K, C toggle the split. The text is the module
the preview and Save generate (``generate_form_module``), built in memory from
the current, unsaved form 300 ms after the last change. Selecting a widget
scrolls the code to the line that creates it and marks its lines; a click on a
code line that names a widget selects that widget. Nothing here writes a file or
a command to the undo stack.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from typing import TYPE_CHECKING, Any, Optional, Tuple

from app.qt.QtCore import QTimer
from app.qt.QtWidgets import QPlainTextEdit, QWidget

if TYPE_CHECKING:
    from app.features.form_builder.engine.project.forms import FormScope
    from app.features.form_builder.qtside.code_view.lines import CodeIndex
    from app.features.form_builder.qtside.code_view.panel import CodeViewPanel

logger = logging.getLogger(__name__)

KEY = "code"
READABLE_CHARS = 60
CHANGE_MS = 300
TOO_NARROW = "Make the window wider to see the code beside the form."
RAILED_LEFT = "The Outline is on the left rail while the code is open."
RAILED_BOTH = "The Outline and the inspector are on their rails while the code is open."
NOT_GENERATED = "The code can't be shown for this form."


def register(slots: Any) -> None:
    slots.on_workbench(attach, module=__name__)


def attach(workbench: Any) -> None:
    try:
        session = workbench.outline.session()
    except (AssertionError, AttributeError):
        return
    controller = CodeViewController(workbench, session)
    workbench.code_view = controller
    workbench.destroyed.connect(lambda *_args: controller.dispose())


def make_editor(parent: QWidget) -> QPlainTextEdit:
    """The shell's code editor with Python highlighting, or a plain text edit when the shell's cannot be made."""
    try:
        from app.editors.code_editor_widget import CodeEditorWidget

        editor = CodeEditorWidget(parent)
        editor.set_language_for_path("ui_form.py")
        return editor
    except Exception:
        logger.exception("the code view could not make the code editor")
        return QPlainTextEdit(parent)


def _mtime_ns(path: Optional[str]) -> Optional[int]:
    if not path:
        return None
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def view_scope(scope: FormScope, form_path: str) -> FormScope:
    """The scope to generate for. A form that is not in a project is shown as it would be written beside it."""
    if scope.generates:
        return scope
    path = os.path.abspath(scope.ui_path or form_path or "form.ui")
    stem = os.path.splitext(os.path.basename(path))[0]
    folder = os.path.dirname(path)
    return dataclasses.replace(
        scope,
        kind="project",
        ui_path=path,
        generated_path=os.path.join(folder, "ui_%s.py" % stem),
        window_path=os.path.join(folder, "%s_window.py" % stem),
        module_name="ui_%s" % stem,
        window_module_name="%s_window" % stem,
    )


def generate_view(session: Any, form_path: str) -> Tuple[Optional[str], str]:
    """``(text, "")`` for the current form, or ``(None, sentence)`` when it cannot be generated."""
    from app.features.form_builder.engine.codegen.api import generate_form_module
    from app.features.form_builder.engine.codegen.names import ui_basename_ok

    scope = view_scope(session.scope, form_path)
    basename = os.path.basename(scope.ui_path)
    if not ui_basename_ok(basename):
        stem_note = 'The file name "%s" can\'t be a Python module.' % basename
        return None, stem_note
    from app.features.form_builder.engine.project.save import project_codegen_options

    made = generate_form_module(
        session.document,
        scope=scope,
        source_bytes=None,
        options=project_codegen_options(scope),
    )
    if made.text is not None:
        return made.text, ""
    for diagnostic in made.diagnostics:
        if diagnostic.message:
            return None, diagnostic.message
    return None, NOT_GENERATED


class CodeViewController:
    def __init__(self, workbench: Any, session: Any) -> None:
        self._workbench = workbench
        self._session = session
        self._panel: Optional[CodeViewPanel] = None
        self._index: Optional[CodeIndex] = None
        self._last_codegen_key: Optional[Tuple[Any, ...]] = None
        self._selecting = False
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHANGE_MS)
        self._timer.timeout.connect(self.refresh)
        self._log_sub = session.log.subscribe(self._changed, priority=960)
        self._selection_unsub = session.selection.subscribe(self._selection_changed)

    # ---- state

    @property
    def panel(self) -> Optional[CodeViewPanel]:
        return self._panel

    def is_open(self) -> bool:
        return self._workbench.beside_canvas_key() == KEY

    def dispose(self) -> None:
        try:
            self._timer.stop()
        except RuntimeError:
            pass
        self._log_sub.close()
        self._selection_unsub()

    # ---- open and close

    def toggle(self) -> bool:
        """Open or close the split. True when it is open afterwards."""
        if self.is_open():
            self.close()
            return False
        return self.open()

    def open(self) -> bool:
        if self.is_open():
            return True
        panel = self._ensure()
        if not self._workbench.open_beside_canvas(KEY, panel, readable=panel.readable_width(READABLE_CHARS)):
            self._say(TOO_NARROW)
            return False
        rails = getattr(self._workbench, "beside_rails", lambda: (False, False))()
        if rails[1]:
            self._say(RAILED_BOTH)
        elif rails[0]:
            self._say(RAILED_LEFT)
        self._retheme(panel)
        panel.fit_font(READABLE_CHARS, self._workbench.beside_width())
        # Output also reads the window .py, project formats and options, which the
        # key does not cover; a fresh open always regenerates.
        self._last_codegen_key = None
        self.refresh()
        self._mark_selection(scroll=True)
        panel.setFocus()
        return True

    def close(self, *, focus_canvas: bool = True) -> None:
        if not self.is_open():
            return
        self._timer.stop()
        self._workbench.close_beside_canvas()
        if self._panel is not None:
            self._panel.restore_font()
        if focus_canvas:
            self._workbench.canvas.setFocus()

    # ---- content

    def refresh(self) -> None:
        panel = self._panel
        if panel is None or not self.is_open() or self._session.disposed:
            return
        path = self._form_path()
        scope = view_scope(self._session.scope, path)
        module_file = os.path.basename(scope.generated_path or "") or "ui_form.py"
        saved = bool(scope.generated_path) and self._session.scope.generates and os.path.isfile(scope.generated_path)
        panel.set_header(module_file, can_open=saved)
        codegen_key = (
            getattr(self._session.document, "revision", None),
            path,
            scope.ui_path,
            scope.generated_path,
            scope.window_path,
            scope.generates,
            _mtime_ns(scope.window_path),
        )
        if codegen_key[0] is not None and self._last_codegen_key == codegen_key and self._index is not None:
            self._mark_selection(scroll=False)
            return
        text, problem = generate_view(self._session, path)
        from app.features.form_builder.qtside.code_view.lines import CodeIndex

        if text is None:
            self._last_codegen_key = None
            self._index = CodeIndex("")
            panel.show_error(problem)
            return
        self._last_codegen_key = codegen_key
        self._index = CodeIndex.updated(self._index, text)
        panel.show_code(text, apply_marks=False)
        self._mark_selection(scroll=False)

    def _changed(self, _change: object) -> None:
        if self.is_open():
            self._timer.start()

    def _form_path(self) -> str:
        surface = self._surface()
        getter = getattr(surface, "form_path", None)
        return str(getter()) if callable(getter) else str(getattr(self._session, "path", ""))

    # ---- selection and marks

    def _selection_changed(self, _change: object) -> None:
        if self.is_open():
            self._mark_selection(scroll=not self._selecting)

    def _selected_names(self) -> Tuple[str, ...]:
        document = self._session.document
        names = []
        for node_id in self._session.selection.state.ids:
            node = document.get(node_id)
            name = getattr(node, "object_name", "") or getattr(node, "name", "")
            if isinstance(name, str) and name:
                names.append(name)
        return tuple(names)

    def _mark_selection(self, *, scroll: bool) -> None:
        panel = self._panel
        index = self._index
        if panel is None or index is None or panel.error_text():
            return
        lines = []
        target: Optional[int] = None
        for name in self._selected_names():
            lines.extend(index.lines_of(name))
            if target is None:
                target = index.first_line(name)
        panel.mark(tuple(sorted(set(lines))), target if scroll else None)

    def _line_clicked(self, line: int) -> None:
        if self._index is None:
            return
        name = self._index.name_on(line)
        if not name:
            return
        found = self._session.document.by_name(name)
        if not found or tuple(self._session.selection.state.ids) == (found[0],):
            return
        from app.features.form_builder.engine.query.selection import SelectionSource

        self._selecting = True
        try:
            self._session.selection.set((found[0],), source=SelectionSource.PROGRAM)
        finally:
            self._selecting = False

    # ---- plumbing

    def _ensure(self) -> CodeViewPanel:
        if self._panel is not None:
            return self._panel
        from app.features.form_builder.qtside.code_view.panel import CodeViewPanel

        panel = CodeViewPanel(self._workbench, make_editor(self._workbench))
        panel.close_requested.connect(self.close)
        panel.open_file_requested.connect(self._open_file)
        panel.line_clicked.connect(self._line_clicked)
        self._panel = panel
        return panel

    def _open_file(self) -> None:
        scope = self._session.scope
        path = scope.generated_path
        window = self._workbench.window()
        factory = getattr(window, "_editor_tab_factory", None)
        if path and factory is not None and os.path.isfile(path):
            factory.open_file_in_editor(path)

    def _surface(self) -> Optional[QWidget]:
        widget: Optional[QWidget] = self._workbench.parentWidget()
        while widget is not None:
            if callable(getattr(widget, "narrate", None)):
                return widget
            widget = widget.parentWidget()
        return None

    def _say(self, sentence: str) -> None:
        surface = self._surface()
        if surface is not None:
            surface.narrate(sentence)  # type: ignore[attr-defined]

    def _retheme(self, panel: CodeViewPanel) -> None:
        tokens = getattr(self._surface(), "_tokens", None)
        if tokens is not None:
            self.apply_theme(tokens)

    def apply_theme(self, tokens: Any) -> None:
        """The tab's theme: the editor takes the shell tokens, the header and the marks take the form chrome."""
        panel = self._panel
        if panel is None:
            return
        apply = getattr(panel.editor, "apply_theme", None)
        if callable(apply):
            try:
                apply(tokens)
            except Exception:
                logger.exception("the code view could not apply the theme to its editor")
        from app.features.form_builder.integration.chrome import chrome_for

        panel.apply_chrome(chrome_for(tokens))


__all__ = ["CHANGE_MS", "CodeViewController", "RAILED_BOTH", "RAILED_LEFT", "TOO_NARROW", "generate_view", "view_scope"]
