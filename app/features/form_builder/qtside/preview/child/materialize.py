"""Build the preview widget for one LoadForm.

``module_source`` is the generated ``ui_<name>.py`` text and wins when it is
set. ``ui_xml`` goes through QUiLoader with plugin paths cleared and a
``createWidget`` override for promoted classes. External forms stay on that
path. Codegen is not in this tree yet, so a host that only has the ``.ui``
text sends ``ui_xml`` until it can send ``module_source``.
"""

from __future__ import annotations

import re
import sys
import types
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.features.form_builder.engine.ipc.protocol import LoadForm
from app.qt.QtCore import QBuffer, QIODevice
from app.qt.QtWidgets import QDialog, QMainWindow, QWidget

from app.features.form_builder.qtside.preview.child.modules import make_stub

_WIDGET_TAG = re.compile(r"<widget\b([^>]*)/?>")
_ATTR = re.compile(r'([\w:-]+)="([^"]*)"')


@dataclass(frozen=True)
class Materialized:
    widget: QWidget
    failures: Tuple[Tuple[str, BaseException], ...]
    module: Optional[object] = None


class FormMaterializer:
    """The seam codegen replaces by filling ``LoadForm.module_source``.

    ``on_would_call`` is set by the preview child. A stand-in method sends the
    method name and never imports the window file.

    ``host_factory`` replaces that stand-in when Try mode is showing the form.
    It receives the ``Ui_`` class and the module source and returns the window.
    """

    def __init__(self) -> None:
        self.on_would_call = None  # type: Optional[object]
        self.host_factory = None  # type: Optional[object]

    def build(
        self,
        request: LoadForm,
        classes: Dict[str, type],
        extends: Dict[str, str],
    ) -> Materialized:
        methods = tuple(getattr(request, "form_methods", ()) or ())
        if request.module_source:
            widget, module = self._from_module(request.module_source, request.module_name, methods)
            return Materialized(widget, (), module)
        if request.ui_xml:
            return self._from_xml(request.ui_xml, classes, extends)
        raise RuntimeError("load_form needs module_source or ui_xml")

    def _from_module(
        self, source: str, module_name: str, methods: Tuple[Tuple[str, int], ...] = ()
    ) -> Tuple[QWidget, types.ModuleType]:
        module = types.ModuleType(module_name)
        module.__file__ = "<%s>" % module_name
        sys.modules[module_name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
        ui_cls = _ui_class(module)
        if ui_cls is not None:
            factory = self.host_factory
            if callable(factory):
                host = factory(ui_cls, source)
            else:
                host = _host_for(ui_cls, source, methods, self.on_would_call)
                from app.features.form_builder.qtside.theme.runtime import pin_runtime_look

                pin_runtime_look(host)
            _ensure_size(host)
            host.show()
            return host, module
        build = module.__dict__.get("build_preview")
        if callable(build):
            widget = build()
            if isinstance(widget, QWidget):
                _ensure_size(widget)
                widget.show()
                return widget, module
        raise RuntimeError("generated module %s has no Ui_ class" % module_name)

    def _from_xml(
        self,
        xml: str,
        classes: Dict[str, type],
        extends: Dict[str, str],
    ) -> Materialized:
        failures: List[Tuple[str, BaseException]] = []
        loader = _make_promoted_loader(classes, extends, failures)
        buffer = QBuffer()
        buffer.setData(xml.encode("utf-8"))
        buffer.open(QIODevice.ReadOnly)
        widget = None
        load_error: Optional[BaseException] = None
        try:
            widget = loader.load(buffer)
        except Exception as exc:
            load_error = exc
            widget = None
        if widget is None:
            widget = _fallback_form(
                xml,
                classes,
                extends,
                failures,
                load_error or _loader_error(loader),
                record_failures=not failures,
            )
        _ensure_size(widget)
        from app.features.form_builder.qtside.theme.runtime import pin_runtime_look

        pin_runtime_look(widget)
        widget.show()
        return Materialized(widget, tuple(failures))


_PROMOTED_LOADER_CLS: Optional[type] = None


def _make_promoted_loader(
    classes: Dict[str, type],
    extends: Dict[str, str],
    failures: List[Tuple[str, BaseException]],
) -> object:
    """Lazy-import QUiLoader so project forms using module_source skip loading QtUiTools."""
    global _PROMOTED_LOADER_CLS
    if _PROMOTED_LOADER_CLS is None:
        from app.qt.QtUiTools import QUiLoader

        class _PromotedLoader(QUiLoader):
            def __init__(
                self,
                cls_map: Dict[str, type],
                ext_map: Dict[str, str],
                fail_list: List[Tuple[str, BaseException]],
            ) -> None:
                super().__init__()
                self._classes = cls_map
                self._extends = ext_map
                self._failures = fail_list
                clear = getattr(self, "clearPluginPaths", None)
                if callable(clear):
                    clear()

            def createWidget(  # noqa: N802
                self, class_name: str, parent: Optional[QWidget] = None, name: str = ""
            ) -> QWidget:
                cls = self._classes.get(class_name)
                if cls is None:
                    created = super().createWidget(class_name, parent, name)
                    if created is None:
                        raise RuntimeError("QUiLoader could not create %s" % class_name)
                    return created
                try:
                    widget = cls(parent)
                except Exception as exc:
                    self._failures.append((class_name, exc))
                    widget = make_stub(class_name, self._extends.get(class_name, "QWidget"))(parent)
                if name:
                    widget.setObjectName(name)
                return widget

        _PROMOTED_LOADER_CLS = _PromotedLoader
    return _PROMOTED_LOADER_CLS(classes, extends, failures)


def _stand_in(kind: type, methods: Tuple[Tuple[str, int], ...], on_call: object) -> type:
    """A subclass with one method per name, installed before ``setupUi`` connects them."""
    if not methods:
        return kind
    namespace = {}
    for name, _count in methods:
        def stand_in(self: QWidget, *args: object, _name: str = name) -> None:
            del self, args
            if callable(on_call):
                on_call(_name)

        stand_in.__name__ = name
        namespace[name] = stand_in
    return type(kind.__name__, (kind,), namespace)


def host_kinds(source: str) -> Tuple[type, ...]:
    """Which Qt base ``setupUi`` is likely to need, most likely first.

    The generated class does not name its root. A main window calls ``setCentralWidget``.
    A dialog connects ``accept`` and ``reject``. The others are tried when the first fails.
    """
    if "setCentralWidget(" in source or ".setMenuBar(" in source or ".setStatusBar(" in source:
        return (QMainWindow, QDialog, QWidget)
    if ".accept)" in source or ".reject)" in source or ".setSizeGripEnabled(" in source or ".setModal(" in source:
        return (QDialog, QWidget, QMainWindow)
    return (QWidget, QDialog, QMainWindow)


def _host_for(
    ui_cls: type,
    source: str,
    methods: Tuple[Tuple[str, int], ...] = (),
    on_call: object = None,
) -> QWidget:
    """The window ``setupUi`` fills."""
    order = host_kinds(source)
    error: Optional[AttributeError] = None
    for kind in order:
        host = _stand_in(kind, methods, on_call)()
        try:
            ui_cls().setupUi(host)
            return host
        except AttributeError as exc:
            error = exc
            from app.qt.qt_compat import delete_now

            delete_now(host)
    assert error is not None
    raise error


def _ui_class(module: types.ModuleType) -> Optional[type]:
    for value in module.__dict__.values():
        if isinstance(value, type) and value.__name__.startswith("Ui_") and hasattr(value, "setupUi"):
            return value
    return None


def _ensure_size(widget: QWidget) -> None:
    if widget.width() <= 0 or widget.height() <= 0:
        widget.resize(320, 240)


def _loader_error(loader: object) -> BaseException:
    text = ""
    reader = getattr(loader, "errorString", None)
    if callable(reader):
        text = str(reader() or "")
    return RuntimeError(text or "QUiLoader returned nothing")


def _fallback_form(
    xml: str,
    classes: Dict[str, type],
    extends: Dict[str, str],
    failures: List[Tuple[str, BaseException]],
    load_error: BaseException,
    *,
    record_failures: bool,
) -> QWidget:
    """A QWidget shell so a broken custom widget does not fail the whole load."""
    host = QWidget()
    host.setObjectName("Form")
    placed = False
    for class_name, object_name in _widget_tags(xml):
        if class_name not in classes and class_name not in extends:
            continue
        if record_failures:
            failures.append((class_name, load_error))
        stub = make_stub(class_name, extends.get(class_name, "QWidget"))(host)
        stub.setObjectName(object_name)
        placed = True
    if not placed and classes:
        raise load_error
    if not placed and not classes:
        raise load_error
    return host


def _widget_tags(xml: str) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for match in _WIDGET_TAG.finditer(xml):
        attrs = dict(_ATTR.findall(match.group(1)))
        class_name = attrs.get("class")
        object_name = attrs.get("name")
        if class_name and object_name:
            found.append((class_name, object_name))
    return found
