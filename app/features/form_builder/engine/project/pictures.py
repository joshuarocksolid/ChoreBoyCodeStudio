"""Read-only picture index for the ``.qrc`` files a form includes.

Qt-free. A bad resource file becomes a sentence. The parse is cached per
absolute path and mtime, so opening a picker does not read the file again.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.features.form_builder.engine.codegen.resources import read_qrc

IMAGE_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".xpm",
        ".xbm",
        ".pbm",
        ".pgm",
        ".ppm",
        ".svg",
        ".svgz",
        ".ico",
        ".webp",
        ".tif",
        ".tiff",
        ".icns",
    }
)

def is_image_name(name: str) -> bool:
    """True when the file name ends in a picture type Qt reads."""
    return os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS


def dialog_filter() -> str:
    """The file dialog filter for "Add picture..." (the same list the picker accepts)."""
    patterns = " ".join("*" + ext for ext in sorted(IMAGE_EXTENSIONS))
    return "Pictures (%s)" % patterns


# (absolute qrc path, mtime_ns) -> parsed document or a problem sentence.
_CACHE: Dict[Tuple[str, int], object] = {}

# (absolute qrc path, mtime_ns, project root) -> {disk path: stays inside the project}.
# ``inside_project`` resolves symlinks (a ``realpath`` per picture), so a warm open reuses
# the answers while the ``.qrc`` is unchanged.
_INSIDE: Dict[Tuple[str, int, str], Dict[str, bool]] = {}


@dataclass(frozen=True)
class QrcPicture:
    """One image listed by a resource file."""

    qrc_path: str
    qrc_name: str
    prefix: str
    file_name: str
    resource_path: str
    disk_path: str


@dataclass(frozen=True)
class QrcIssue:
    """Why one ``.qrc`` could not be read. ``sentence`` is shown to the user."""

    qrc_path: str
    sentence: str


@dataclass(frozen=True)
class PictureIndex:
    pictures: Tuple[QrcPicture, ...]
    issues: Tuple[QrcIssue, ...]
    by_path: Dict[str, QrcPicture]


_EMPTY_PICTURE_INDEX = PictureIndex((), (), {})
_INDEX_CACHE: Dict[Tuple[Tuple[str, ...], str, str, Tuple[Tuple[str, int], ...]], PictureIndex] = {}


def clear_picture_cache() -> None:
    _CACHE.clear()
    _INSIDE.clear()
    _INDEX_CACHE.clear()


def resource_locations(document: object) -> Tuple[str, ...]:
    """``<resources><include location=...>`` values, in file order."""
    ui = getattr(document, "ui", None)
    if ui is None:
        return ()
    found: List[str] = []
    for node in ui.children("resources"):
        location = getattr(node, "location", "")
        if isinstance(location, str) and location.strip():
            found.append(location.strip())
    return tuple(found)


def index_for_document(document: object, base_dir: str) -> PictureIndex:
    locations = resource_locations(document)
    if not locations:
        return _EMPTY_PICTURE_INDEX
    return load_pictures(locations, base_dir)


def load_pictures(locations: Sequence[str], base_dir: str, project_root: str = "") -> PictureIndex:
    """Images in each ``.qrc``, plus a sentence for each file that will not parse.

    Listing does not stat every image. Callers ask ``is_missing`` for the ones
    they show. With ``project_root``, an entry whose file would be outside the
    project (``../../home/x.png``, or a symlink that leaves it) is not listed,
    so nothing outside the project is read for a thumbnail.
    """
    if not locations:
        return _EMPTY_PICTURE_INDEX
    loc_tuple = tuple(locations)
    stamps: List[Tuple[str, int]] = []
    for location in loc_tuple:
        if not os.path.isabs(location) and not base_dir:
            stamps.append((location, -1))
            continue
        qrc_path = location if os.path.isabs(location) else os.path.normpath(os.path.join(base_dir, location))
        try:
            stamps.append((qrc_path, os.stat(qrc_path).st_mtime_ns))
        except OSError:
            stamps.append((qrc_path, -1))
    cache_key = (loc_tuple, base_dir, project_root, tuple(stamps))
    cached = _INDEX_CACHE.get(cache_key)
    if cached is not None:
        return cached
    pictures: List[QrcPicture] = []
    issues: List[QrcIssue] = []
    by_path: Dict[str, QrcPicture] = {}
    for location in loc_tuple:
        if not os.path.isabs(location) and not base_dir:
            issues.append(QrcIssue(location, "Code Studio can't find %s." % os.path.basename(location)))
            continue
        qrc_path = location if os.path.isabs(location) else os.path.normpath(os.path.join(base_dir, location))
        parsed = _cached_document(qrc_path)
        if isinstance(parsed, QrcIssue):
            issues.append(parsed)
            continue
        folder = os.path.dirname(qrc_path)
        name = os.path.basename(qrc_path)
        inside = _inside_memo(qrc_path, project_root) if project_root else None
        for entry in parsed.files:
            relative = (entry.path or "").replace("\\", "/").strip()
            if not relative:
                continue
            disk = os.path.normpath(os.path.join(folder, relative))
            if inside is not None:
                allowed = inside.get(disk)
                if allowed is None:
                    allowed = inside[disk] = _inside(disk, project_root)
                if not allowed:
                    continue
            if not _is_image(relative, disk):
                continue
            alias = entry.alias.strip() if isinstance(entry.alias, str) and entry.alias.strip() else ""
            prefix = (entry.prefix or "").replace("\\", "/").strip().strip("/")
            resource = resource_path(prefix, alias, relative)
            shown = os.path.basename(alias or relative) or relative
            picture = QrcPicture(qrc_path, name, prefix, shown, resource, disk)
            pictures.append(picture)
            by_path.setdefault(resource, picture)
    pictures.sort(key=lambda item: (item.qrc_name.lower(), item.prefix.lower(), item.file_name.lower(), item.resource_path))
    built = PictureIndex(tuple(pictures), tuple(issues), by_path)
    if len(_INDEX_CACHE) >= 32:
        _INDEX_CACHE.clear()
    _INDEX_CACHE[cache_key] = built
    return built


def resource_path(prefix: str, alias: str, relative: str) -> str:
    """The ``:/`` path Qt publishes for one ``<file>``."""
    head = [part for part in prefix.replace("\\", "/").strip("/").split("/") if part]
    tail_source = alias if alias else relative
    tail = [part for part in tail_source.replace("\\", "/").strip("/").split("/") if part]
    parts = head + tail
    if not parts:
        return ":/"
    return ":/" + "/".join(parts)


def canon_resource(stored: str) -> str:
    if not stored.startswith(":/"):
        return stored
    parts = [part for part in stored[2:].split("/") if part]
    if not parts:
        return ":/"
    return ":/" + "/".join(parts)


def is_missing(picture: QrcPicture) -> bool:
    return not os.path.isfile(picture.disk_path)


def lookup_stored(stored: str, base_dir: str, index: PictureIndex) -> Tuple[str, bool]:
    """``(disk path, missing)`` for a pixmap path stored in a ``.ui``.

    A ``:/`` path that is not in the index is missing. A relative path is
    joined to the form directory. An empty path is not a picture.
    """
    if not stored:
        return "", False
    if stored.startswith(":/"):
        found = index.by_path.get(canon_resource(stored))
        if found is None or is_missing(found):
            return "", True
        return found.disk_path, False
    if not os.path.isabs(stored) and not base_dir:
        return "", True
    disk = stored if os.path.isabs(stored) else os.path.join(base_dir, stored)
    return disk, not os.path.isfile(disk)


def stored_for_file(absolute: str, form_dir: str, index: PictureIndex) -> str:
    """A resource path when the file is in a ``.qrc``, else a form-relative path.

    An unsaved form (no folder) stores the absolute path, as Designer does.
    """
    target = os.path.normcase(os.path.abspath(absolute))
    for picture in index.pictures:
        if os.path.normcase(os.path.abspath(picture.disk_path)) == target and not is_missing(picture):
            return picture.resource_path
    if not form_dir:
        return os.path.abspath(absolute).replace(os.sep, "/")
    relative = os.path.relpath(os.path.abspath(absolute), form_dir)
    return relative.replace(os.sep, "/")


def label_text_hides_picture(node: object) -> bool:
    """True when the running app shows a QLabel's text instead of its pixmap.

    ``QLabel.setText`` and ``setPixmap`` each clear the other, so the one set
    last wins. Generated code sets properties in file order, except
    translatable strings, which ``retranslateUi`` sets at the end. An empty
    text never clears a pixmap (QLabel ignores setting the text it already has).
    """
    from app.features.form_builder.engine.ui4.values import ResourcePixmap, StringValue

    prop = getattr(node, "prop", None)
    if prop is None or getattr(node, "class_name", "") != "QLabel":
        return False
    text = prop("text")
    pixmap = prop("pixmap")
    if text is None or pixmap is None:
        return False
    if not isinstance(text.value, StringValue) or not text.value.text:
        return False
    if not isinstance(pixmap.value, ResourcePixmap) or not pixmap.value.path:
        return False
    if text.value.notr is not True:
        return True
    names = [entry.name for entry in node.properties()]  # type: ignore[attr-defined]
    return names.index("text") > names.index("pixmap")


def file_name_of(stored: str) -> str:
    text = stored.replace("\\", "/")
    if text.startswith(":/"):
        text = text[2:]
    name = text.rsplit("/", 1)[-1]
    return name or stored


def _cached_document(path: str) -> object:
    if not os.path.isfile(path):
        return QrcIssue(path, "Code Studio can't find %s." % os.path.basename(path))
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return QrcIssue(path, "Code Studio can't read %s." % os.path.basename(path))
    key = (os.path.abspath(path), mtime)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        document = read_qrc(text)
    except (OSError, ValueError):
        issue = QrcIssue(path, "%s is not a valid resource file." % os.path.basename(path))
        _CACHE[key] = issue
        return issue
    _CACHE[key] = document
    return document


def _inside_memo(qrc_path: str, project_root: str) -> Dict[str, bool]:
    try:
        mtime = os.stat(qrc_path).st_mtime_ns
    except OSError:
        return {}
    key = (os.path.abspath(qrc_path), mtime, os.path.abspath(project_root))
    memo = _INSIDE.get(key)
    if memo is None:
        for stale in [k for k in _INSIDE if k[0] == key[0]]:
            del _INSIDE[stale]
        memo = _INSIDE[key] = {}
    return memo


def _inside(path: str, project_root: str) -> bool:
    from app.features.form_builder.engine.project.fs import inside_project

    return inside_project(path, project_root)


def _is_image(relative: str, disk_path: str) -> bool:
    if os.path.splitext(relative)[1].lower() in IMAGE_EXTENSIONS:
        return True
    if not os.path.isfile(disk_path):
        return False
    return _header_is_image(disk_path)


def _header_is_image(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(256)
    except OSError:
        return False
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith((b"GIF87a", b"GIF89a")):
        return True
    if head.startswith(b"BM"):
        return True
    if head.startswith(b"\x00\x00\x01\x00"):
        return True
    if len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return True
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return True
    if head.startswith((b"/* XPM */", b"! XPM2")):
        return True
    folded = head.lstrip().lower()
    return folded.startswith(b"<svg") or b"<svg" in folded


_GENERATED_FOLDERS = frozenset({"cbcs", "build", "dist"})


@dataclass(frozen=True)
class ProjectPictures:
    """The picker's two sections (UX-RES-001).

    ``mine`` holds the pictures of the ``.qrc`` files the form includes;
    ``others`` the pictures of every other ``.qrc`` under the project root.
    ``qrc_files`` lists every ``.qrc`` as a project-relative path.
    """

    mine: PictureIndex
    others: PictureIndex
    qrc_files: Tuple[str, ...]

    def find(self, stored: str) -> Optional[QrcPicture]:
        key = canon_resource(stored)
        return self.mine.by_path.get(key) or self.others.by_path.get(key)


def project_qrc_files(project_root: str, files: object = None) -> Tuple[str, ...]:
    """Project-relative ``.qrc`` paths, without ``cbcs/`` and generated folders."""
    from app.features.form_builder.engine.project.project_files import ProjectFileIndex

    index = files if files is not None else ProjectFileIndex(project_root)
    found = index.files(".qrc")  # type: ignore[attr-defined]
    return tuple(rel for rel in found if rel.split("/", 1)[0] not in _GENERATED_FOLDERS)


def project_pictures(
    locations: Sequence[str],
    base_dir: str,
    project_root: str,
    files: object = None,
) -> ProjectPictures:
    """This form's pictures, then every other picture in the project."""
    mine = load_pictures(locations, base_dir, project_root)
    if not project_root:
        return ProjectPictures(mine, PictureIndex((), (), {}), ())
    qrcs = project_qrc_files(project_root, files)
    included = {
        os.path.normcase(os.path.normpath(loc if os.path.isabs(loc) else os.path.join(base_dir, loc)))
        for loc in locations
    }
    others = [
        os.path.join(os.path.abspath(project_root), *rel.split("/"))
        for rel in qrcs
        if os.path.normcase(os.path.normpath(os.path.join(os.path.abspath(project_root), *rel.split("/")))) not in included
    ]
    return ProjectPictures(mine, load_pictures(others, base_dir, project_root), qrcs)


@dataclass(frozen=True)
class PictureUse:
    """One pixmap, icon state or icon text a widget holds, with the path it stores."""

    node_id: object
    object_name: str
    property_name: str
    #: ``""`` for a plain pixmap, else the icon state (``normaloff`` ...) or ``text``.
    state: str
    path: str


#: A picture or icon that holds a file path instead of a ``:/`` resource path.
RawPicture = PictureUse


def picture_uses(document: object) -> Tuple[PictureUse, ...]:
    """Every pixmap and icon state of ``document`` with a path, resource or file.

    Kept until the structure moves, when the document can say so.
    """
    memo = getattr(document, "structure_memo", None)
    if callable(memo):
        return memo("picture_uses", lambda: _picture_uses(document))  # type: ignore[no-any-return]
    return _picture_uses(document)


def _picture_uses(document: object) -> Tuple[PictureUse, ...]:
    from app.features.form_builder.engine.ui4.values import ICON_STATES, IconSetValue, ResourcePixmap

    found: List[PictureUse] = []
    for node in document.iter_preorder():  # type: ignore[attr-defined]
        for entry in node.properties():
            value = entry.value
            name = getattr(node, "object_name", "") or ""
            if isinstance(value, ResourcePixmap):
                if value.path:
                    found.append(PictureUse(node.id, name, entry.name, "", value.path))
            elif isinstance(value, IconSetValue):
                seen = set()
                for state in ICON_STATES:
                    pixmap = getattr(value, state)
                    if isinstance(pixmap, ResourcePixmap) and pixmap.path and pixmap.path not in seen:
                        seen.add(pixmap.path)
                        found.append(PictureUse(node.id, name, entry.name, state, pixmap.path))
                if value.text and value.text not in seen:
                    found.append(PictureUse(node.id, name, entry.name, "text", value.text))
    return tuple(found)


def raw_pictures(document: object) -> Tuple[PictureUse, ...]:
    """The uses that store a file path."""
    return tuple(use for use in picture_uses(document) if _is_raw(use.path))


def _is_raw(path: str) -> bool:
    return bool(path) and not path.startswith(":/")


def missing_listed(qrc_path: str) -> Tuple[str, ...]:
    """The entries of one ``.qrc`` whose file is not on disk, as written in the file."""
    parsed = _cached_document(qrc_path)
    if isinstance(parsed, QrcIssue):
        return ()
    folder = os.path.dirname(qrc_path)
    gone: List[str] = []
    for entry in parsed.files:
        relative = (entry.path or "").replace("\\", "/").strip()
        if relative and not os.path.isfile(os.path.join(folder, relative)) and relative not in gone:
            gone.append(relative)
    return tuple(gone)


__all__ = [
    "IMAGE_EXTENSIONS",
    "PictureIndex",
    "PictureUse",
    "ProjectPictures",
    "QrcIssue",
    "QrcPicture",
    "RawPicture",
    "canon_resource",
    "clear_picture_cache",
    "dialog_filter",
    "file_name_of",
    "index_for_document",
    "is_image_name",
    "is_missing",
    "label_text_hides_picture",
    "load_pictures",
    "lookup_stored",
    "missing_listed",
    "picture_uses",
    "project_pictures",
    "project_qrc_files",
    "raw_pictures",
    "resource_locations",
    "resource_path",
    "stored_for_file",
]
