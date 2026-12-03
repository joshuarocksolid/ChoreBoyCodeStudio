"""GUI-thread request handler for the preview child."""

from __future__ import annotations

import base64
import os
import queue
import sys
import time
import traceback
import types
import weakref
from typing import Dict, List, Optional, Tuple

from app.features.form_builder.engine.ipc.protocol import (
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
    Appearance,
    ChildMessage,
    CloseView,
    ErrorReport,
    Grab,
    Hello,
    HostMessage,
    LayoutPatch,
    LoadForm,
    Log,
    NoiseLine,
    Ping,
    PromotedClass,
    ProtocolViolation,
    NeedSecret,
    ProvideSecret,
    Response,
    SetAppearance,
    Shutdown,
    TryStart,
    TryStop,
    UpdateForm,
    ViewClosed,
    decode_line,
)
from app.features.form_builder.engine.ipc.timing import IDLE_EXIT_SECONDS
from app.qt.QtCore import QBuffer, QEvent, QIODevice, QObject, QSize, Qt
from app.qt.QtGui import QFont, QPalette, QPixmap
from app.qt.QtWidgets import QApplication, QLayout, QStyleFactory, QWidget

from app.features.form_builder.qtside.preview.child.materialize import FormMaterializer
from app.features.form_builder.qtside.preview.child.modules import (
    describe,
    index_layouts,
    index_widgets,
    install_promoted,
    install_resource_module,
    purge_project_modules,
    replace_sys_path,
    resolve_qt_class,
    restore_texts,
    snapshot_texts,
)
from app.features.form_builder.qtside.preview.child.stdio import FrameWriter


def _form_root_of(widget: QWidget) -> QWidget:
    """Return the user form widget, unwrapping TryChrome when present."""
    if widget.objectName() == "formBuilder.previewShell":
        form_layout = getattr(widget, "_form_layout", None)
        if form_layout is not None and form_layout.count() > 0:
            item = form_layout.itemAt(0)
            hosted = item.widget() if item is not None else None
            if isinstance(hosted, QWidget):
                return hosted
    return widget


class _View:
    def __init__(
        self,
        widget: QWidget,
        revision: int,
        scale: float,
        module_name: str = "",
        module: object = None,
        *,
        form_path: str = "",
        project_root: Optional[str] = None,
        appearance: Optional[object] = None,
    ) -> None:
        self.widget = widget
        self.form_root = _form_root_of(widget)
        self.revision = revision
        self.scale = scale
        self.module_name = module_name
        self.module = module
        self.form_path = form_path
        self.project_root = project_root
        self.appearance = appearance if appearance is not None else Appearance()
        #: The size the form asked for, before a screen profile clamped it.
        self.natural = (widget.width(), widget.height())
        self.screen: tuple = ()
        self._widgets_by_name: Optional[Dict[str, List[QWidget]]] = None
        self._layouts_by_name: Optional[Dict[str, List[QLayout]]] = None

    def lookup_widgets(self, object_name: str) -> List[QWidget]:
        if self._widgets_by_name is None:
            self._widgets_by_name = index_widgets(self.form_root)
        return self._widgets_by_name.get(object_name, [])

    def lookup_layouts(self, object_name: str) -> List[QLayout]:
        if self._layouts_by_name is None:
            self._layouts_by_name = index_layouts(self.form_root)
        return self._layouts_by_name.get(object_name, [])

    def resolve_path(self, rel_path: str) -> str:
        if not rel_path:
            return ""
        if rel_path.startswith(":") or os.path.isabs(rel_path):
            return rel_path
        if self.form_path:
            candidate = os.path.normpath(os.path.join(os.path.dirname(self.form_path), rel_path))
            if os.path.exists(candidate):
                return candidate
        if self.project_root:
            candidate = os.path.normpath(os.path.join(self.project_root, rel_path))
            if os.path.exists(candidate):
                return candidate
        return rel_path


class _UserClose(QObject):
    """Esc on a preview window closes it, and a closed window tells the editor (UX-PREV-004, K20).

    One filter on the application: a key press goes to the focused widget, which can be any
    child of the window. A popup (an open combo list) is its own window, so Esc still closes only the popup.
    """

    def __init__(self, session: "ChildSession") -> None:
        super().__init__()
        self._session = weakref.ref(session)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        session = self._session()
        if session is None:
            return False
        kind = event.type()
        event_type = getattr(QEvent, "Type", QEvent)
        if kind == event_type.KeyPress and isinstance(watched, QWidget):
            if event.key() == Qt.Key_Escape and not event.modifiers():  # type: ignore[attr-defined]
                if session.close_window_of(watched):
                    return True
        elif kind == event_type.Close and isinstance(watched, QWidget):
            session.window_closed(watched)
        return False


def _drop_app_filter(app: QApplication, filt: QObject) -> None:
    """Take the preview filter off the application. Safe if either side is already gone."""

    try:
        app.removeEventFilter(filt)
    except RuntimeError:
        return


def _drop_preview_module(name: str, module: object = None) -> None:
    """Drop the module object this view registered. A replacement under the same name stays."""

    if not name or module is None:
        return
    current = sys.modules.get(name)
    if current is not module:
        return
    filename = getattr(module, "__file__", "")
    if isinstance(filename, str) and filename.startswith("<"):
        sys.modules.pop(name, None)


def _drop_view(view: "_View") -> None:
    """Destroy the preview window.

    ``deleteLater`` does not run inside a nested event loop, so a lone loop
    deletes now. A loop already inside another (a dialog is open) waits.
    """

    _drop_preview_module(view.module_name, view.module)
    widget = view.widget
    try:
        widget.hide()
    except RuntimeError:
        return
    from app.qt.QtCore import QThread

    try:
        nested = QThread.currentThread().loopLevel() > 1
    except Exception:
        nested = False
    if nested:
        widget.deleteLater()
        return
    from app.qt.qt_compat import delete_now

    delete_now(widget)


class ChildSession:
    """Serves host frames on the GUI thread. A blocked ``drain`` misses pings."""

    def __init__(self, writer: FrameWriter, app: QApplication) -> None:
        self._writer = writer
        self._app = app
        self._queue: queue.Queue[Optional[str]] = queue.Queue()
        self._views: Dict[str, _View] = {}
        self._previous_root: Optional[str] = None
        self._sys_path: list[str] = []
        self._materializer = FormMaterializer()
        self._secrets: Dict[str, Optional[str]] = {}
        self._current_view: Optional[str] = None
        self._try_run: Dict[str, str] = {}
        self._stop_pin: Dict[str, Optional[str]] = {}
        self._exit_code = 0
        self._closed = False
        self._last_view_change = time.monotonic()
        font = app.font()
        size = font.pointSizeF()
        if size <= 0:
            size = float(font.pointSize() if font.pointSize() > 0 else 12)
        self._base_point_size = size
        self._base_font = QFont(font)
        self._style_name = app.style().objectName() if app.style() is not None else ""
        self._user_close = _UserClose(self)
        app.installEventFilter(self._user_close)
        self._filter_finalizer = weakref.finalize(self, _drop_app_filter, app, self._user_close)

    @property
    def exit_code(self) -> int:
        return self._exit_code

    @property
    def finished(self) -> bool:
        return self._closed

    @property
    def current_view(self) -> Optional[str]:
        return self._current_view

    def push_line(self, line: Optional[str]) -> None:
        self._queue.put(line)

    def log_stdout(self, text: str) -> None:
        if text:
            self._log(stream="stdout", level="info", text=text, view_id=self._current_view)

    def log_qt(self, level: str, text: str) -> None:
        if text:
            self._log(stream="qt", level=level, text=text, view_id=self._current_view)

    def drain(self) -> None:
        while True:
            try:
                line = self._queue.get_nowait()
            except queue.Empty:
                return
            if line is None:
                self._finish(0)
                return
            self._handle_line(line)

    def check_idle(self) -> None:
        if self._views or self._closed:
            return
        if time.monotonic() - self._last_view_change >= IDLE_EXIT_SECONDS:
            self._finish(0)

    def _handle_line(self, line: str) -> None:
        decoded = decode_line(line.rstrip("\r\n"))
        if isinstance(decoded, NoiseLine):
            return
        if isinstance(decoded, ProtocolViolation):
            self._log(stream="stderr", level="error", text=decoded.reason, view_id=None)
            return
        if isinstance(decoded, Response):
            return
        try:
            self._dispatch(decoded)
        except Exception as exc:
            request_id = getattr(decoded, "request_id", "")
            self._writer.send(
                Response(
                    request_id=request_id if isinstance(request_id, str) else "",
                    ok=False,
                    error="internal",
                    detail="%s\n%s" % (exc, traceback.format_exc()),
                )
            )

    def _dispatch(self, message: HostMessage) -> None:
        if isinstance(message, Hello):
            self._hello(message)
        elif isinstance(message, LoadForm):
            self._load(message)
        elif isinstance(message, UpdateForm):
            self._update(message)
        elif isinstance(message, SetAppearance):
            self._set_appearance(message)
        elif isinstance(message, TryStart):
            self._try_start(message)
        elif isinstance(message, TryStop):
            self._try_stop(message)
        elif isinstance(message, ProvideSecret):
            self._provide_secret(message)
        elif isinstance(message, Grab):
            self._grab(message)
        elif isinstance(message, CloseView):
            self._close(message)
        elif isinstance(message, Ping):
            self._writer.send(Response(request_id=message.request_id, ok=True, result="pong"))
        elif isinstance(message, Shutdown):
            self._shutdown(message)
        else:
            request_id = getattr(message, "request_id", "")
            self._writer.send(
                Response(
                    request_id=request_id if isinstance(request_id, str) else "",
                    ok=False,
                    error="bad_request",
                    detail="unsupported",
                )
            )

    def _hello(self, message: Hello) -> None:
        if message.version != PROTOCOL_VERSION or message.protocol != PROTOCOL_NAME:
            self._writer.send(
                Response(
                    request_id=message.request_id,
                    ok=False,
                    error="protocol_mismatch",
                    detail="child version %s" % PROTOCOL_VERSION,
                )
            )
            self._finish(3, hard=True)
            return
        self._writer.send(
            Response(
                request_id=message.request_id,
                ok=True,
                result={
                    "protocol": PROTOCOL_NAME,
                    "version": PROTOCOL_VERSION,
                    "session_token": message.session_token,
                },
            )
        )

    def _load(self, message: LoadForm, try_message: Optional[TryStart] = None) -> None:
        self._current_view = message.view_id
        saved: object = {}
        existing = self._views.get(message.view_id)
        if existing is not None and message.keep_values:
            if try_message is not None and try_message.show_form:
                from app.features.form_builder.qtside.preview.child.behavior import snapshot_form

                saved = snapshot_form(existing.widget)
            else:
                saved = snapshot_texts(existing.widget)
        try:
            purge_project_modules(self._previous_root)
            self._previous_root = message.project_root
            self._sys_path = replace_sys_path(self._sys_path, message.sys_path)
            from app.features.form_builder.qtside.preview.child.try_connections import (
                begin_try,
                end_try,
                remember_password,
                set_secret_asker,
            )

            set_secret_asker(self._ask_secret)
            if try_message is not None:
                for name, secret in self._secrets.items():
                    if secret:
                        remember_password(name, secret)
                begin_try(try_message)
            else:
                end_try(message.view_id)
            for resource in message.resource_modules:
                install_resource_module(resource.name, resource.source)
            classes: Dict[str, type] = {}
            extends: Dict[str, str] = {}
            import_failures: list[tuple[PromotedClass, BaseException]] = []
            for promoted in message.promoted:
                cls, error = install_promoted(promoted)
                classes[promoted.class_name] = cls
                extends[promoted.class_name] = promoted.extends
                if error is not None:
                    import_failures.append((promoted, error))
            def announce(name: str, view_id: str = message.view_id) -> None:
                self._writer.send(
                    Log(
                        view_id=view_id,
                        stream="try",
                        level="info",
                        text="",
                        ts_ms=int(time.time() * 1000),
                        kind="would_call",
                        method=name,
                    )
                )

            self._materializer.on_would_call = announce
            sink = None
            if try_message is not None and try_message.show_form:
                from app.features.form_builder.qtside.preview.child.behavior import TrySink, make_host_factory

                sink = TrySink(
                    self._writer,
                    message.view_id,
                    message.module_source or "",
                    dict(try_message.display_names),
                )
                self._materializer.host_factory = make_host_factory(sink, try_message)
            else:
                self._materializer.host_factory = None
            # Style and font first. The factory then paints chrome, and show()
            # happens after that, so the window does not open on the light fallback.
            self._apply_appearance(message.appearance)
            try:
                built = self._materializer.build(message, classes, extends)
            finally:
                self._materializer.host_factory = None
            if message.keep_values and saved:
                if try_message is not None and try_message.show_form and isinstance(saved, dict):
                    from app.features.form_builder.qtside.preview.child.behavior import restore_form

                    restore_form(built.widget, saved)
                elif isinstance(saved, dict):
                    restore_texts(built.widget, saved)  # type: ignore[arg-type]
            from app.features.form_builder.qtside.preview.shell_chrome import apply_shell_chrome

            apply_shell_chrome(built.widget, message.appearance, self._app)
            scale = float(message.appearance.scale)
            self._replace_view(
                message.view_id,
                built.widget,
                message.revision,
                scale,
                message.module_name or "",
                built.module,
                form_path=message.form_path,
                project_root=message.project_root,
                appearance=message.appearance,
            )
            self._dress(message.view_id, message.appearance, first=True)
        except Exception:
            from app.features.form_builder.qtside.preview.child.try_connections import end_try

            end_try(message.view_id)
            self._writer.send(
                Response(
                    request_id=message.request_id,
                    ok=False,
                    error="load_failed",
                    detail=traceback.format_exc(),
                )
            )
            return
        for promoted, error in import_failures:
            self._writer.send(self._widget_error(message.view_id, promoted.class_name, error))
        for class_name, error in built.failures:
            self._writer.send(self._widget_error(message.view_id, class_name, error))
        names, texts, bases, stubs = describe(built.widget)
        self._writer.send(
            Response(
                request_id=message.request_id,
                ok=True,
                result={
                    "view_id": message.view_id,
                    "revision": message.revision,
                    "object_names": list(names),
                    "texts": texts,
                    "bases": bases,
                    "stubs": list(stubs),
                    **self._look(message.view_id),
                },
            )
        )

    def _update(self, message: UpdateForm) -> None:
        view = self._views.get(message.view_id)
        if view is None:
            self._fail(message.request_id, "unknown_view", message.view_id)
            return
        if view.revision != message.base_revision:
            self._fail(message.request_id, "stale", "at revision %s" % view.revision)
            return
        root_resized = False
        touched_widgets: List[QWidget] = []
        touched_layouts: List[QLayout] = []
        for patch in message.patches:
            matches = view.lookup_widgets(patch.object_name)
            if len(matches) != 1:
                self._fail(
                    message.request_id,
                    "bad_request",
                    "object %s is not unique" % patch.object_name,
                )
                return
            target = matches[0]
            is_root = target is view.form_root
            if not _apply_patch(
                target,
                patch.name,
                patch.value,
                is_root=is_root,
                resolve_path=view.resolve_path,
            ):
                error_code = "unsupported_patch" if patch.value is None else "bad_request"
                self._fail(message.request_id, error_code, "cannot set %s" % patch.name)
                return
            touched_widgets.append(target)
            if is_root and patch.name == "geometry":
                root_resized = True
        for lpatch in message.layout_patches:
            lmatches = view.lookup_layouts(lpatch.object_name)
            if len(lmatches) != 1:
                self._fail(
                    message.request_id,
                    "bad_request",
                    "layout %s is not unique" % lpatch.object_name,
                )
                return
            qlayout = lmatches[0]
            if not _apply_layout_patch(qlayout, lpatch, resolve_path=view.resolve_path):
                self._fail(message.request_id, "unsupported_patch", "cannot patch layout %s.%s" % (lpatch.object_name, lpatch.name))
                return
            touched_layouts.append(qlayout)
        for qlayout in touched_layouts:
            qlayout.invalidate()
            qlayout.activate()
        if root_resized:
            if view.widget is view.form_root:
                view.natural = (view.form_root.width(), view.form_root.height())
                self._dress(message.view_id, view.appearance, first=True)
            else:
                view.form_root.updateGeometry()
                align = getattr(view.widget, "_align_form", None)
                if callable(align):
                    align()
        for target in touched_widgets:
            target.update()
        if touched_widgets or touched_layouts:
            view.widget.update()
        if message.raise_window:
            view.widget.raise_()
            view.widget.activateWindow()
        view.revision = message.revision
        self._writer.send(
            Response(
                request_id=message.request_id,
                ok=True,
                result={
                    "view_id": message.view_id,
                    "revision": message.revision,
                    "incremental": True,
                    "patched_properties": len(message.patches),
                    "patched_layouts": len(message.layout_patches),
                },
            )
        )

    def _set_appearance(self, message: SetAppearance) -> None:
        view = self._views.get(message.view_id)
        if view is None:
            self._fail(message.request_id, "unknown_view", message.view_id)
            return
        view.appearance = message.appearance
        self._apply_appearance(message.appearance)
        from app.features.form_builder.qtside.preview.shell_chrome import apply_shell_chrome

        apply_shell_chrome(view.widget, message.appearance, self._app)
        view.scale = float(message.appearance.scale)
        self._dress(message.view_id, message.appearance, first=False)
        result = {"view_id": message.view_id}
        result.update(self._look(message.view_id))
        self._writer.send(Response(request_id=message.request_id, ok=True, result=result))

    def _try_start(self, message: TryStart) -> None:
        """Run the module. Database plans are stored and not executed here.

        ``show_form`` is Preview with behavior: the same load as a form, on the
        stand-in, with the What ran pane. The window file is not imported.
        """
        self._try_run[message.view_id] = message.request_id
        if message.show_form:
            self._load(_load_from_try(message), message)
            return
        from app.features.form_builder.qtside.preview.child.try_connections import (
            begin_try,
            remember_password,
            set_secret_asker,
        )

        self._current_view = message.view_id
        set_secret_asker(self._ask_secret)
        for name, secret in self._secrets.items():
            if secret:
                remember_password(name, secret)
        begin_try(message)
        try:
            standin = _window_standin(message.window_class_name, message.base_class, message.window_values)
            module = types.ModuleType(message.module_name)
            module.__file__ = "<%s>" % message.module_name
            module.__dict__[message.window_class_name] = standin
            sys.modules[message.module_name] = module
            exec(compile(message.module_source, module.__file__, "exec"), module.__dict__)
        except Exception:
            detail = traceback.format_exc()
            from app.features.form_builder.qtside.preview.child.try_connections import end_try

            end_try(message.view_id)
            self._writer.send(
                ErrorReport(
                    view_id=message.view_id,
                    code="FB604",
                    message="Try mode hit an exception.",
                    traceback=detail,
                )
            )
            self._writer.send(
                Response(
                    request_id=message.request_id,
                    ok=False,
                    error="user_code_error",
                    detail=detail,
                )
            )
            return
        self._writer.send(
            Response(
                request_id=message.request_id,
                ok=True,
                result={"started": True, "connections": len(message.data.connections)},
            )
        )

    def _try_stop(self, message: TryStop) -> None:
        from app.features.form_builder.qtside.preview.child.try_connections import end_try

        pinned = self._stop_pin.pop(message.view_id, None)
        current = self._try_run.get(message.view_id)
        if pinned is not None and pinned != current:
            self._writer.send(
                Response(request_id=message.request_id, ok=True, result={"stopped": False})
            )
            return
        self._try_run.pop(message.view_id, None)
        end_try(message.view_id)
        self._writer.send(Response(request_id=message.request_id, ok=True, result={"stopped": True}))

    def _ask_secret(self, name: str) -> str:
        """Ask the host once. A secret already stored for this session is reused."""

        cached = self._secrets.get(name)
        if isinstance(cached, str) and cached:
            return cached
        self._writer.send(NeedSecret(view_id=self._current_view or "", connection=name))
        deadline = time.monotonic() + 120
        held: list[str] = []
        while time.monotonic() < deadline:
            self._app.processEvents()
            try:
                line = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if line is None:
                self._queue.put(None)
                break
            decoded = decode_line(line.rstrip("\r\n"))
            if isinstance(decoded, TryStop):
                self._stop_pin[decoded.view_id] = self._try_run.get(decoded.view_id)
                held.append(line)
                continue
            if isinstance(decoded, ProvideSecret) and decoded.connection == name:
                self._provide_secret(decoded)
                self._requeue(held)
                return decoded.secret or ""
            self._handle_line(line)
        self._requeue(held)
        from app.features.form_builder.qtside.preview.child.try_connections import CbcsConnectionError

        raise CbcsConnectionError("Try needs the password for %s." % name)

    def _requeue(self, held: list) -> None:
        for line in held:
            self._queue.put(line)

    def _provide_secret(self, message: ProvideSecret) -> None:
        # The secret stays in memory. It is not written to a log frame.
        self._secrets[message.connection] = message.secret
        if message.secret:
            from app.features.form_builder.qtside.preview.child.try_connections import remember_password

            remember_password(message.connection, message.secret)
        self._writer.send(
            Response(request_id=message.request_id, ok=True, result={"stored": message.secret is not None})
        )

    def _grab(self, message: Grab) -> None:
        view = self._views.get(message.view_id)
        if view is None:
            self._fail(message.request_id, "unknown_view", message.view_id)
            return
        pixmap = view.widget.grab()
        if view.scale not in (1, 1.0) and pixmap.width() > 0:
            width = max(1, int(pixmap.width() * view.scale))
            height = max(1, int(pixmap.height() * view.scale))
            pixmap = pixmap.scaled(width, height)
        encoded = _png_base64(pixmap)
        self._writer.send(Response(request_id=message.request_id, ok=True, result={"png_base64": encoded}))

    def _close(self, message: CloseView) -> None:
        from app.features.form_builder.qtside.preview.child.try_connections import end_try

        end_try(message.view_id)
        view = self._views.pop(message.view_id, None)
        if view is not None:
            _drop_view(view)
            self._writer.send(ViewClosed(view_id=message.view_id, reason="host"))
        if not self._views:
            self._last_view_change = time.monotonic()
        self._writer.send(Response(request_id=message.request_id, ok=True, result={"closed": view is not None}))

    def _shutdown(self, message: Shutdown) -> None:
        from app.features.form_builder.qtside.preview.child.try_connections import end_all

        end_all()
        for view_id in list(self._views):
            view = self._views.pop(view_id)
            _drop_view(view)
            self._writer.send(ViewClosed(view_id=view_id, reason="host"))
        self._writer.send(Response(request_id=message.request_id, ok=True, result={"bye": True}))
        self._finish(0)

    def _replace_view(
        self,
        view_id: str,
        widget: QWidget,
        revision: int,
        scale: float,
        module_name: str = "",
        module: object = None,
        *,
        form_path: str = "",
        project_root: Optional[str] = None,
        appearance: Optional[object] = None,
    ) -> None:
        previous = self._views.pop(view_id, None)
        if previous is not None:
            _drop_view(previous)
        self._views[view_id] = _View(
            widget,
            revision,
            scale,
            module_name,
            module,
            form_path=form_path,
            project_root=project_root,
            appearance=appearance,
        )
        self._last_view_change = time.monotonic()

    def _apply_appearance(self, appearance: object) -> None:
        """Style and font are the application's, so every open window follows (no restart)."""
        style_name = getattr(appearance, "style", "") or ""
        current_style = self._app.style().objectName() or self._style_name
        if style_name and current_style.lower() != style_name.lower():
            style = QStyleFactory.create(style_name)
            if style is not None:
                applied_name = style.objectName() or style_name
                self._app.setStyle(style)
                self._style_name = applied_name
        scale = float(getattr(appearance, "font_scale", 1.0) or 1.0)
        font = QFont(self._base_font)
        family = getattr(appearance, "font_family", None)
        if family:
            font.setFamily(str(family))
        size = getattr(appearance, "font_point_size", None)
        base = float(size) if size else self._base_point_size
        font.setPointSizeF(max(1.0, base * scale))
        self._app.setFont(font)

    def _dress(self, view_id: str, appearance: object, *, first: bool) -> None:
        """The window title, and its size clamped to the profile's screen (UX-PREV-001)."""
        view = self._views.get(view_id)
        if view is None:
            return
        title = getattr(appearance, "title", None)
        if title:
            view.widget.setWindowTitle(str(title))
        width = getattr(appearance, "screen_width", None)
        height = getattr(appearance, "screen_height", None)
        zoom = float(getattr(appearance, "scale", 1.0) or 1.0)
        screen = (int(width), int(height), zoom) if width and height else ()
        if screen == view.screen and not first:
            return
        view.screen = screen
        natural_width, natural_height = view.natural
        if screen:
            natural_width = min(natural_width, max(1, int(screen[0] / zoom)))
            natural_height = min(natural_height, max(1, int(screen[1] / zoom)))
        view.widget.resize(natural_width, natural_height)

    def _look(self, view_id: str) -> Dict[str, object]:
        """What the editor shows back: the styles this runtime has, and how the window came out."""
        view = self._views.get(view_id)
        look: Dict[str, object] = {
            "styles": list(QStyleFactory.keys()),
            "style": self._app.style().objectName() or self._style_name,
        }
        if view is not None:
            look["title"] = view.widget.windowTitle()
            look["size"] = [view.widget.width(), view.widget.height()]
            look["font"] = self._app.font().family()
        return look

    def close_window_of(self, widget: QWidget) -> bool:
        """Close the preview window that holds ``widget`` (Esc). False when it is not one of ours."""
        top = widget.window()
        for view in self._views.values():
            if view.widget is top:
                top.close()
                return True
        return False

    def window_closed(self, widget: QWidget) -> None:
        """A preview window was closed by the user: forget it and tell the editor."""
        for view_id, view in list(self._views.items()):
            if view.widget is widget:
                from app.features.form_builder.qtside.preview.child.try_connections import end_try

                end_try(view_id)
                self._views.pop(view_id)
                _drop_preview_module(view.module_name, view.module)
                widget.deleteLater()
                self._last_view_change = time.monotonic()
                self._writer.send(ViewClosed(view_id=view_id, reason="user"))
                return

    def _widget_error(self, view_id: str, class_name: str, error: BaseException) -> ErrorReport:
        return ErrorReport(
            view_id=view_id,
            code="FB602",
            message="Custom widget %s could not load. The base class was used." % class_name,
            traceback="%s: %s" % (type(error).__name__, error),
        )

    def _fail(self, request_id: str, error: str, detail: object) -> None:
        self._writer.send(Response(request_id=request_id, ok=False, error=error, detail=str(detail)))

    def _log(self, *, stream: str, level: str, text: str, view_id: Optional[str]) -> None:
        self._writer.send(
            Log(
                view_id=view_id,
                stream=stream,  # type: ignore[arg-type]
                level=level,  # type: ignore[arg-type]
                text=text,
                ts_ms=int(time.time() * 1000),
            )
        )

    def _finish(self, code: int, *, hard: bool = False) -> None:
        if self._closed and not hard:
            return
        self._closed = True
        self._exit_code = code
        finalizer = getattr(self, "_filter_finalizer", None)
        if finalizer is not None:
            finalizer()
        if hard:
            os._exit(code)
        self._app.quit()


def _load_from_try(message: TryStart) -> LoadForm:
    """The visible fields of a TryStart, as the load the child already knows."""
    return LoadForm(
        request_id=message.request_id,
        view_id=message.view_id,
        form_path=message.form_path or "form.ui",
        module_name=message.module_name,
        module_source=message.module_source,
        ui_xml=message.ui_xml,
        project_root=message.project_root,
        sys_path=message.sys_path,
        appearance=message.appearance or Appearance(),
        keep_values=message.keep_values,
        revision=message.revision,
        resource_modules=message.resource_modules,
        promoted=message.promoted,
        form_methods=message.form_methods,
        run_behavior=True,
    )


def _window_standin(class_name: str, base_name: str, values: tuple) -> type:
    base = resolve_qt_class(base_name)
    mapping = {key: value for key, value in values}

    def init(self: QWidget, parent: Optional[QWidget] = None) -> None:
        base.__init__(self, parent)

    namespace = {"__init__": init}
    for method_name in mapping:
        namespace[method_name] = _returning(mapping[method_name])
    return type(class_name, (base,), namespace)


def _returning(value: object):
    def method(self: object, *args: object, **kwargs: object) -> object:
        del self, args, kwargs
        return value

    return method


_PROTOTYPES: Dict[type, QWidget] = {}
_LAYOUT_MARGIN_DEFAULTS: Dict[Tuple[type, bool], Tuple[int, int, int, int]] = {}
_FAST_RESET_STRINGS = frozenset(
    {"toolTip", "statusTip", "whatsThis", "placeholderText", "styleSheet", "windowTitle", "prefix", "suffix"}
)
_LAYOUT_FIELD_SETTERS = {
    "stretch": ("setStretch", "count"),
    "rowstretch": ("setRowStretch", "rowCount"),
    "columnstretch": ("setColumnStretch", "columnCount"),
    "rowminimumheight": ("setRowMinimumHeight", "rowCount"),
    "columnminimumwidth": ("setColumnMinimumWidth", "columnCount"),
}


def _prototype_widget(cls: type) -> Optional[QWidget]:
    """One hidden prototype per standard PySide widget class for exact property reset."""
    if cls in _PROTOTYPES:
        return _PROTOTYPES[cls]
    mod = getattr(cls, "__module__", "") or ""
    if not mod.startswith("PySide"):
        return None
    try:
        proto = cls()
        proto.hide()
        _PROTOTYPES[cls] = proto
        return proto
    except Exception:
        return None


def _reset_layout_margins(layout: QLayout) -> None:
    if isinstance(layout.parent(), QLayout):
        layout.setContentsMargins(0, 0, 0, 0)
    else:
        # Qt treats -1 on each side as the active style's default widget-layout margins.
        layout.setContentsMargins(-1, -1, -1, -1)


def _reset_widget_property(widget: QWidget, name: str) -> bool:
    if name in _FAST_RESET_STRINGS:
        setter = getattr(widget, "set" + name[0].upper() + name[1:], None)
        if callable(setter):
            setter("")
            return True
    if name == "enabled":
        widget.setEnabled(True)
        return True
    if name == "font":
        widget.setFont(QFont())
        return True
    if name == "palette":
        widget.setPalette(QPalette())
        return True
    if name == "minimumSize":
        widget.setMinimumSize(QSize(0, 0))
        return True
    if name == "maximumSize":
        widget.setMaximumSize(QSize(16777215, 16777215))
        return True
    meta = widget.metaObject()
    idx = meta.indexOfProperty(name)
    if idx >= 0:
        prop = meta.property(idx)
        if prop.isResettable():
            try:
                if prop.reset(widget):
                    return True
            except Exception:
                pass
    proto = _prototype_widget(type(widget))
    if proto is not None:
        try:
            default_val = proto.property(name)
            if default_val is not None:
                setter = getattr(widget, "set" + name[0].upper() + name[1:], None)
                if callable(setter):
                    try:
                        setter(default_val)
                        return True
                    except (TypeError, ValueError, OverflowError):
                        pass
                if widget.setProperty(name, default_val):
                    return True
        except Exception:
            return False
    return False


def _apply_patch(
    widget: QWidget,
    name: str,
    value: object,
    *,
    is_root: bool = False,
    resolve_path: object = None,
) -> bool:
    if value is None:
        return _reset_widget_property(widget, name)
    if isinstance(value, dict) and "kind" in value:
        from app.features.form_builder.engine.ui4.spec import PropertyEntry
        from app.features.form_builder.engine.ui4.values import value_from_json
        from app.features.form_builder.qtside.realize.props import apply_entry

        try:
            ui_val = value_from_json(value)
        except Exception:
            return False
        problems: List[str] = []
        resolver = resolve_path if callable(resolve_path) else (lambda p: p)
        return bool(
            apply_entry(
                widget,
                PropertyEntry(kind="property", name=name, value=ui_val),
                is_root=is_root,
                resolve_path=resolver,  # type: ignore[arg-type]
                problems=problems,
            )
        )
    changed = widget.setProperty(name, value)
    if changed:
        return True
    if name == "text" and isinstance(value, str):
        setter = getattr(widget, "setText", None)
        if callable(setter):
            setter(value)
            return True
    return False


def _apply_layout_patch(layout: QLayout, patch: LayoutPatch, *, resolve_path: object = None) -> bool:
    if patch.kind == "property":
        if patch.name == "__reset_margins__":
            _reset_layout_margins(layout)
            return True
        if patch.value is None:
            if patch.name in ("spacing", "horizontalSpacing", "verticalSpacing"):
                setter = getattr(layout, "set" + patch.name[0].upper() + patch.name[1:], None)
                if callable(setter):
                    setter(-1)
                    return True
                return False
            if patch.name == "sizeConstraint":
                enum_owner = getattr(QLayout, "SizeConstraint", QLayout)
                layout.setSizeConstraint(getattr(enum_owner, "SetDefaultConstraint"))
                return True
            return False
        if isinstance(patch.value, dict) and "kind" in patch.value:
            from app.features.form_builder.engine.ui4.spec import PropertyEntry
            from app.features.form_builder.engine.ui4.values import value_from_json
            from app.features.form_builder.qtside.realize.props import apply_entry

            try:
                ui_val = value_from_json(patch.value)
            except Exception:
                return False
            problems: List[str] = []
            resolver = resolve_path if callable(resolve_path) else (lambda p: p)
            return bool(
                apply_entry(
                    layout,
                    PropertyEntry(kind="property", name=patch.name, value=ui_val),
                    is_root=False,
                    resolve_path=resolver,  # type: ignore[arg-type]
                    problems=problems,
                )
            )
        return bool(layout.setProperty(patch.name, patch.value))
    if patch.kind == "field":
        spec = _LAYOUT_FIELD_SETTERS.get(patch.name)
        if spec is None:
            return False
        setter_name, count_name = spec
        setter = getattr(layout, setter_name, None)
        counter = getattr(layout, count_name, None)
        if not callable(setter):
            return False
        count = int(counter()) if callable(counter) else 0
        for idx in range(count):
            try:
                setter(idx, 0)
            except Exception:
                break
        if isinstance(patch.value, str) and patch.value.strip():
            for idx, piece in enumerate(part.strip() for part in patch.value.split(",")):
                if not piece:
                    continue
                try:
                    setter(idx, int(piece))
                except ValueError:
                    continue
        return True
    return False


def _png_base64(pixmap: QPixmap) -> str:
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    if not pixmap.save(buffer, "PNG"):
        raise RuntimeError("preview grab could not encode PNG")
    return base64.b64encode(_qbytearray_bytes(buffer.data())).decode("ascii")


def _qbytearray_bytes(data: object) -> bytes:
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    reader = getattr(data, "data", None)
    if callable(reader):
        value = reader()
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
    return bytes(data)  # type: ignore[arg-type]
