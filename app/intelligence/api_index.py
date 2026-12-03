"""Trusted runtime API index used to improve static editor completions."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from app.intelligence.completion_models import CompletionItem, CompletionKind

DEFAULT_RUNTIME_API_INDEX_PATH = Path(__file__).with_name("runtime_api_index.json")
DEFAULT_STDLIB_API_INDEX_PATH = Path(__file__).with_name("stdlib_api_index.json")

# Lazy-loaded JSON index caches keyed by resolved path string.
_JSON_INDEX_CACHE: dict[str, dict[str, tuple[ApiMember, ...]]] = {}
_SHIPPED_JSON_INDEX_PATHS: tuple[Path, ...] = (
    DEFAULT_RUNTIME_API_INDEX_PATH,
    DEFAULT_STDLIB_API_INDEX_PATH,
)


@dataclass(frozen=True)
class ApiMember:
    """A documented member from a trusted runtime module."""

    name: str
    kind: CompletionKind
    detail: str = ""
    documentation: str = ""
    signature: str = ""


_CURATED_API_INDEX: dict[str, tuple[ApiMember, ...]] = {
    "FreeCAD": (
        ApiMember("ActiveDocument", CompletionKind.ATTRIBUTE, "FreeCAD active document"),
        ApiMember("Console", CompletionKind.ATTRIBUTE, "FreeCAD console"),
        ApiMember("GuiUp", CompletionKind.ATTRIBUTE, "FreeCAD GUI availability flag"),
        ApiMember("Version", CompletionKind.FUNCTION, "FreeCAD version information", signature="Version()"),
        ApiMember("addImportType", CompletionKind.FUNCTION, "Register an import type"),
        ApiMember("addExportType", CompletionKind.FUNCTION, "Register an export type"),
        ApiMember("closeDocument", CompletionKind.FUNCTION, "Close a FreeCAD document"),
        ApiMember("getDocument", CompletionKind.FUNCTION, "Return a document by name"),
        ApiMember("listDocuments", CompletionKind.FUNCTION, "Return open documents"),
        ApiMember("newDocument", CompletionKind.FUNCTION, "Create a new document", signature="newDocument(name='')"),
        ApiMember("openDocument", CompletionKind.FUNCTION, "Open a FreeCAD document"),
        ApiMember("setActiveDocument", CompletionKind.FUNCTION, "Set the active document"),
    ),
    "FreeCAD.ActiveDocument": (
        ApiMember("Objects", CompletionKind.ATTRIBUTE, "Objects in the active document"),
        ApiMember("Name", CompletionKind.ATTRIBUTE, "Document name"),
        ApiMember("Label", CompletionKind.ATTRIBUTE, "Document label"),
        ApiMember("addObject", CompletionKind.METHOD, "Add an object to the document"),
        ApiMember("getObject", CompletionKind.METHOD, "Return an object by name"),
        ApiMember("recompute", CompletionKind.METHOD, "Recompute document dependencies"),
        ApiMember("removeObject", CompletionKind.METHOD, "Remove an object by name"),
        ApiMember("save", CompletionKind.METHOD, "Save the document"),
        ApiMember("saveAs", CompletionKind.METHOD, "Save the document as a path"),
    ),
    "PySide2": (
        ApiMember("QtCore", CompletionKind.MODULE, "QtCore module"),
        ApiMember("QtGui", CompletionKind.MODULE, "QtGui module"),
        ApiMember("QtWidgets", CompletionKind.MODULE, "QtWidgets module"),
        ApiMember("QtPrintSupport", CompletionKind.MODULE, "Qt print support module"),
        ApiMember("QtUiTools", CompletionKind.MODULE, "Qt Designer UI loader module"),
    ),
    "QtWidgets": (
        ApiMember("QApplication", CompletionKind.CLASS, "Qt application object"),
        ApiMember("QDialog", CompletionKind.CLASS, "Dialog window"),
        ApiMember("QLabel", CompletionKind.CLASS, "Text/display label"),
        ApiMember("QLineEdit", CompletionKind.CLASS, "Single-line text input"),
        ApiMember("QListWidget", CompletionKind.CLASS, "List widget"),
        ApiMember("QMainWindow", CompletionKind.CLASS, "Main window shell"),
        ApiMember("QMessageBox", CompletionKind.CLASS, "Message dialog"),
        ApiMember("QPushButton", CompletionKind.CLASS, "Push button"),
        ApiMember("QTableWidget", CompletionKind.CLASS, "Table widget"),
        ApiMember("QTextEdit", CompletionKind.CLASS, "Rich/plain text editor widget"),
        ApiMember("QVBoxLayout", CompletionKind.CLASS, "Vertical box layout"),
        ApiMember("QWidget", CompletionKind.CLASS, "Base QWidget"),
    ),
    "PySide2.QtWidgets": (
        ApiMember("QApplication", CompletionKind.CLASS, "Qt application object"),
        ApiMember("QDialog", CompletionKind.CLASS, "Dialog window"),
        ApiMember("QLabel", CompletionKind.CLASS, "Text/display label"),
        ApiMember("QLineEdit", CompletionKind.CLASS, "Single-line text input"),
        ApiMember("QListWidget", CompletionKind.CLASS, "List widget"),
        ApiMember("QMainWindow", CompletionKind.CLASS, "Main window shell"),
        ApiMember("QMessageBox", CompletionKind.CLASS, "Message dialog"),
        ApiMember("QPushButton", CompletionKind.CLASS, "Push button"),
        ApiMember("QTableWidget", CompletionKind.CLASS, "Table widget"),
        ApiMember("QTextEdit", CompletionKind.CLASS, "Rich/plain text editor widget"),
        ApiMember("QVBoxLayout", CompletionKind.CLASS, "Vertical box layout"),
        ApiMember("QWidget", CompletionKind.CLASS, "Base QWidget"),
    ),
    "QtCore": (
        ApiMember("QDate", CompletionKind.CLASS, "Date value"),
        ApiMember("QDateTime", CompletionKind.CLASS, "Date/time value"),
        ApiMember("QObject", CompletionKind.CLASS, "Base QObject"),
        ApiMember("QPoint", CompletionKind.CLASS, "2D point"),
        ApiMember("QRect", CompletionKind.CLASS, "Rectangle"),
        ApiMember("QSize", CompletionKind.CLASS, "Size value"),
        ApiMember("QTimer", CompletionKind.CLASS, "Timer"),
        ApiMember("Qt", CompletionKind.CLASS, "Qt enum namespace"),
        ApiMember("Signal", CompletionKind.CLASS, "PySide signal descriptor"),
        ApiMember("Slot", CompletionKind.FUNCTION, "PySide slot decorator"),
    ),
    "PySide2.QtCore": (
        ApiMember("QDate", CompletionKind.CLASS, "Date value"),
        ApiMember("QDateTime", CompletionKind.CLASS, "Date/time value"),
        ApiMember("QObject", CompletionKind.CLASS, "Base QObject"),
        ApiMember("QPoint", CompletionKind.CLASS, "2D point"),
        ApiMember("QRect", CompletionKind.CLASS, "Rectangle"),
        ApiMember("QSize", CompletionKind.CLASS, "Size value"),
        ApiMember("QTimer", CompletionKind.CLASS, "Timer"),
        ApiMember("Qt", CompletionKind.CLASS, "Qt enum namespace"),
        ApiMember("Signal", CompletionKind.CLASS, "PySide signal descriptor"),
        ApiMember("Slot", CompletionKind.FUNCTION, "PySide slot decorator"),
    ),
    "QtGui": (
        ApiMember("QBrush", CompletionKind.CLASS, "Brush"),
        ApiMember("QColor", CompletionKind.CLASS, "Color"),
        ApiMember("QFont", CompletionKind.CLASS, "Font"),
        ApiMember("QIcon", CompletionKind.CLASS, "Icon"),
        ApiMember("QKeyEvent", CompletionKind.CLASS, "Key event"),
        ApiMember("QPainter", CompletionKind.CLASS, "Painter"),
        ApiMember("QPalette", CompletionKind.CLASS, "Palette"),
        ApiMember("QPixmap", CompletionKind.CLASS, "Pixmap"),
        ApiMember("QTextCursor", CompletionKind.CLASS, "Text cursor"),
    ),
    "PySide2.QtGui": (
        ApiMember("QBrush", CompletionKind.CLASS, "Brush"),
        ApiMember("QColor", CompletionKind.CLASS, "Color"),
        ApiMember("QFont", CompletionKind.CLASS, "Font"),
        ApiMember("QIcon", CompletionKind.CLASS, "Icon"),
        ApiMember("QKeyEvent", CompletionKind.CLASS, "Key event"),
        ApiMember("QPainter", CompletionKind.CLASS, "Painter"),
        ApiMember("QPalette", CompletionKind.CLASS, "Palette"),
        ApiMember("QPixmap", CompletionKind.CLASS, "Pixmap"),
        ApiMember("QTextCursor", CompletionKind.CLASS, "Text cursor"),
    ),
}

# QAction, QActionGroup, and QShortcut live on QtGui for the PySide shim and for
# PySide6. PySide.QtWidgets does not provide them. The shim also has no QtPrintSupport.
_QT_GUI_ACTION_MEMBERS = (
    ApiMember("QAction", CompletionKind.CLASS, "Action"),
    ApiMember("QActionGroup", CompletionKind.CLASS, "Action group"),
    ApiMember("QShortcut", CompletionKind.CLASS, "Keyboard shortcut"),
)
_CURATED_API_INDEX["PySide"] = tuple(
    member for member in _CURATED_API_INDEX["PySide2"] if member.name != "QtPrintSupport"
)
_CURATED_API_INDEX["PySide6"] = _CURATED_API_INDEX["PySide2"]
for _qt_module in ("QtCore", "QtWidgets"):
    _CURATED_API_INDEX["PySide." + _qt_module] = _CURATED_API_INDEX["PySide2." + _qt_module]
    _CURATED_API_INDEX["PySide6." + _qt_module] = _CURATED_API_INDEX["PySide2." + _qt_module]
_CURATED_API_INDEX["PySide.QtGui"] = _CURATED_API_INDEX["PySide2.QtGui"] + _QT_GUI_ACTION_MEMBERS
_CURATED_API_INDEX["PySide6.QtGui"] = _CURATED_API_INDEX["PySide2.QtGui"] + _QT_GUI_ACTION_MEMBERS


def provide_api_index_member_items(
    *,
    module_name: str,
    member_prefix: str,
    limit: int,
    index_path: str | None = None,
) -> list[CompletionItem]:
    """Return trusted runtime API completion items for a module/member context."""

    members = list(_CURATED_API_INDEX.get(module_name, ()))
    for shipped_path in _SHIPPED_JSON_INDEX_PATHS:
        members.extend(_cached_index_members(shipped_path, module_name))
    if index_path:
        custom_path = Path(index_path).expanduser().resolve()
        if custom_path not in {path.resolve() for path in _SHIPPED_JSON_INDEX_PATHS}:
            members.extend(_cached_index_members(custom_path, module_name))
    deduped_members = {member.name: member for member in members}
    filtered = [
        member
        for member in deduped_members.values()
        if not member_prefix or member.name.lower().startswith(member_prefix.lower())
    ]
    return [
        CompletionItem(
            label=member.name,
            insert_text=member.name,
            kind=member.kind,
            detail=member.detail or f"{module_name} API",
            documentation=member.documentation,
            signature=member.signature,
            engine="api_index",
            source="static_api_index",
            confidence="static",
        )
        for member in sorted(
            filtered,
            key=lambda item: (item.name.isupper() and len(item.name) > 1, item.name.lower()),
        )[: max(1, int(limit))]
    ]


def _cached_index_members(index_path: Path, module_name: str) -> list[ApiMember]:
    """Return members for one module from a lazily loaded JSON index file."""

    resolved_path = index_path.expanduser().resolve()
    cache_key = str(resolved_path)
    if cache_key not in _JSON_INDEX_CACHE:
        _JSON_INDEX_CACHE[cache_key] = _parse_index_file(resolved_path)
    module_members = _JSON_INDEX_CACHE[cache_key].get(module_name)
    if module_members is None:
        return []
    return list(module_members)


def clear_api_index_cache() -> None:
    """Drop lazily loaded JSON index caches (used by tests)."""

    _JSON_INDEX_CACHE.clear()


def _parse_index_file(path: Path) -> dict[str, tuple[ApiMember, ...]]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    modules_payload: object | None = None
    if isinstance(payload, dict):
        modules_payload = payload.get("modules", payload)
    if not isinstance(modules_payload, dict):
        return {}
    parsed: dict[str, tuple[ApiMember, ...]] = {}
    for module_name, module_payload in modules_payload.items():
        if module_name == "metadata" or not isinstance(module_name, str):
            continue
        if not isinstance(module_payload, list):
            continue
        members: list[ApiMember] = []
        for entry in module_payload:
            if not isinstance(entry, dict):
                continue
            member = _member_from_payload(entry)
            if member is not None:
                members.append(member)
        if members:
            parsed[module_name] = tuple(members)
    return parsed


def _member_from_payload(payload: dict[str, Any]) -> ApiMember | None:
    name = payload.get("name")
    if not isinstance(name, str) or not name.isidentifier():
        return None
    kind_value = payload.get("kind", CompletionKind.ATTRIBUTE.value)
    try:
        kind = CompletionKind(str(kind_value))
    except ValueError:
        kind = CompletionKind.ATTRIBUTE
    return ApiMember(
        name=name,
        kind=kind,
        detail=str(payload.get("detail") or ""),
        documentation=str(payload.get("documentation") or ""),
        signature=str(payload.get("signature") or ""),
    )
