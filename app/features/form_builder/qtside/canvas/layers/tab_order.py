"""The Tab order overlay (UX-OVL-002 .. 005, UX-MODE-002).

One 16 px ``ov.tab`` badge per stop. It sits inside the widget's right edge,
vertically centred, 4 px in from that edge. A widget under 48 px wide, one
whose text would run under the badge, or a check box or radio button, carries
the badge outside the right edge, still vertically centred. A 1.5 px dashed flow line joins the badge
centres in order, under the badges and fainter than them. While the user numbers widgets, the stops already numbered are solid
and the others hollow. A hover chip says "Click to make it 4".
The state is ``TabOrderState``; the host (``integration/overlays.py``) switches
this layer on with ``canvas.show_layer("tab_order", state)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Hashable, List, Optional, Tuple

from app.features.form_builder.engine.ids import NodeId
from app.features.form_builder.engine.ui4.document import UiDocument
from app.features.form_builder.engine.ui4.nodes import WidgetNode
from app.features.form_builder.qtside.canvas.core.chips import (
    ChipRequest,
    Obstacle,
    place_chips,
)
from app.features.form_builder.qtside.canvas.core.frame import Chip
from app.features.form_builder.qtside.canvas.core.overlay import LayerItem, LayerOutput
from app.features.form_builder.qtside.canvas.core.space import CanvasRect, CanvasSize
from app.features.form_builder.qtside.canvas.core.structure import ancestors
from app.features.form_builder.qtside.canvas.layers import CanvasLayer
from app.features.form_builder.qtside.theme.overlay import CanvasPalette
from app.qt.QtCore import QPointF, QRectF, Qt
from app.qt.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

NAME = "tab_order"
_CROSSINGS: Optional[Tuple[FrozenSet[Tuple[int, int]], Dict[Tuple[int, int, int, int], bool]]] = None
_SEAT_CACHE: Optional[Tuple[Tuple[int, int, int, int], Dict[NodeId, CanvasRect]]] = None
BADGE = 16
#: Gap between the badge and the widget's right edge.
INSET = 4
HINT_HEIGHT = 18
HINT_PAD = 12
_HINT_CORNERS = ("below_left", "above_left", "below_right", "above_right")


@dataclass(frozen=True)
class TabOrderState:
    """``order``: the stops, first to last. ``assigned``: how many were numbered in this session (0 draws all solid)."""

    order: Tuple[str, ...]
    assigned: int = 0
    #: The stop under the pointer, for the "Click to make it N" chip. Empty for none.
    hover: str = ""


def register(registry: object) -> None:
    getattr(registry, "add")(CanvasLayer(NAME, build, paint, order=70))


def hint_text(number: int) -> str:
    return "Click to make it %d" % number


def build(static: object, inputs: object, state: Hashable) -> LayerOutput:
    if not isinstance(state, TabOrderState) or not state.order:
        return LayerOutput()
    document = getattr(inputs, "document")
    placed: Dict[NodeId, CanvasRect] = {item.node: item.rect for item in getattr(static, "placed")}
    view = getattr(static, "view")
    page: CanvasRect = view.page_rect()
    viewport = getattr(inputs, "viewport", None) or page.grown(400)
    measure = getattr(inputs, "measure")
    content: Tuple[Obstacle, ...] = getattr(static, "content")
    ids: Dict[str, NodeId] = {}
    for name in state.order:
        found = document.by_name(name)
        if found and found[0] in placed:
            ids[name] = found[0]
    global _SEAT_CACHE
    seat_key: Optional[Tuple[int, int, int, int]] = None
    seat_memo: Optional[Dict[NodeId, CanvasRect]] = None
    if isinstance(document, UiDocument) and callable(measure):
        seat_key = (id(document), document.structure_revision, document.face_revision, int(getattr(static, "epoch", 0)))
        if _SEAT_CACHE is not None and _SEAT_CACHE[0] == seat_key:
            seat_memo = _SEAT_CACHE[1]
        else:
            seat_memo = {}
            _SEAT_CACHE = (seat_key, seat_memo)
    chrome = tuple(getattr(inputs, "chrome", ()))
    badges: List[LayerItem] = []
    centres: List[Tuple[int, int]] = []
    for number, name in enumerate(state.order, 1):
        if name not in ids:
            continue
        node_id = ids[name]
        rect = seat_memo.get(node_id) if seat_memo is not None else None
        if rect is None:
            text_right = 0
            if isinstance(document, UiDocument) and callable(measure):
                text_right = _text_right(document, node_id, placed[node_id], measure)
            rect = seat(placed[node_id], text_right)
            if seat_memo is not None:
                seat_memo[node_id] = rect
        solid = state.assigned == 0 or number <= state.assigned
        line = ()
        badges.append(LayerItem(rect=rect, role="tab", layer=NAME, data=("badge", number, solid, line)))
        centres.append((rect.x + rect.width // 2, rect.y + rect.height // 2))
    items: List[object] = []
    if len(centres) > 1:
        left = min(x for x, _y in centres)
        top = min(y for _x, y in centres)
        right = max(x for x, _y in centres)
        bottom = max(y for _x, y in centres)
        items.append(
            LayerItem(
                rect=CanvasRect(left, top, max(1, right - left), max(1, bottom - top)),
                role="tab",
                layer=NAME,
                data=("flow", flow_segments(tuple(centres))),
            )
        )
    items.extend(badges)
    if state.hover and state.hover in ids:
        text = hint_text(state.assigned + 1)
        size = CanvasSize(int(measure(text)) + HINT_PAD, HINT_HEIGHT)
        node = ids[state.hover]
        hint = ChipRequest("\0hint", placed[node], size, _HINT_CORNERS, ancestors(document, node))
        taken = chrome + tuple(badge.rect for badge in badges)
        for chip in place_chips([hint], content, taken, page, viewport, None):
            items.append(Chip(chip.rect, text, "tab", None))
    return LayerOutput(tuple(items))  # type: ignore[arg-type]


def flow_segments(centres: Tuple[Tuple[int, int], ...]) -> Tuple[Tuple[float, float, float, float, float, float], ...]:
    """``(x1, y1, cx, cy, x2, y2)`` per step: a straight line, or a bow when the straight
    line would run through another badge (stacked rows), so 1 -> 2 never reads as 1 -> 3 -> 2.

    Upward steps bow left and downward steps right, so a step back up never lies on a step down.
    """
    global _CROSSINGS
    points = frozenset(centres)
    if _CROSSINGS is None or _CROSSINGS[0] != points:
        _CROSSINGS = (points, {})
    # Renumbering keeps the badges where they are, so most steps were already checked.
    known = _CROSSINGS[1]
    found = []
    for index in range(len(centres) - 1):
        (x1, y1), (x2, y2) = centres[index], centres[index + 1]
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = (dx * dx + dy * dy) ** 0.5 or 1.0
        mid_x, mid_y = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        step = (x1, y1, x2, y2)
        crossed = known.get(step)
        if crossed is None:
            crossed = _crosses(points, x1, y1, x2, y2, dx, dy, length)
            known[step] = crossed
        if not crossed:
            found.append((float(x1), float(y1), mid_x, mid_y, float(x2), float(y2)))
            continue
        bow = min(2.0 * BADGE, 0.35 * length)
        # (dy, -dx) turned to unit length: left of an upward step, right of a downward one.
        found.append((float(x1), float(y1), mid_x + dy / length * bow, mid_y - dx / length * bow, float(x2), float(y2)))
    return tuple(found)


def _crosses(
    points: FrozenSet[Tuple[int, int]], x1: int, y1: int, x2: int, y2: int, dx: float, dy: float, length: float
) -> bool:
    """Whether the straight step passes within a badge of another badge's centre."""
    for ox, oy in points:
        if (ox, oy) == (x1, y1) or (ox, oy) == (x2, y2):
            continue
        t = ((ox - x1) * dx + (oy - y1) * dy) / (length * length)
        if 0.0 < t < 1.0 and abs((ox - x1) * dy - (oy - y1) * dx) / length < BADGE:
            return True
    return False


def seat(target: CanvasRect, text_right: int = 0) -> CanvasRect:
    y = target.y + (target.height - BADGE) // 2
    inside = target.x + target.width - INSET - BADGE
    if target.width < 48 or (text_right and text_right > inside):
        x = target.x + target.width + INSET
    else:
        x = inside
    return CanvasRect(x, y, BADGE, BADGE)


def _text_right(
    document: UiDocument, node_id: NodeId, target: CanvasRect, measure: Callable[[str], int]
) -> int:
    node = document.get(node_id)
    if not isinstance(node, WidgetNode):
        return 0
    value = node.value("text")
    text = getattr(value, "text", "") if value is not None else ""
    if not text:
        return 0
    # A check box's indicator already uses the left of a short label. The badge
    # always sits outside so it cannot cover "Discount" and its kin.
    if node.class_name in ("QCheckBox", "QRadioButton"):
        return target.x + target.width + 1
    lead = 6
    return target.x + lead + int(measure(text)) + 8


_COLOR_CACHE: Dict[Tuple[str, float], QColor] = {}
_FONT_NORMAL: Optional[QFont] = None
_FONT_SMALL: Optional[QFont] = None
_NO_PEN = getattr(getattr(Qt, "PenStyle", Qt), "NoPen")
_DASH_LINE = getattr(getattr(Qt, "PenStyle", Qt), "DashLine")
_NO_BRUSH = getattr(getattr(Qt, "BrushStyle", Qt), "NoBrush")
_ALIGN_CENTER = int(getattr(getattr(Qt, "AlignmentFlag", Qt), "AlignCenter"))


def _color(raw: str, alpha: float = 1.0) -> QColor:
    key = (raw, alpha)
    cached = _COLOR_CACHE.get(key)
    if cached is not None:
        return cached
    text = raw.lstrip("#")
    color = QColor(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    stored = int(text[6:8], 16) if len(text) >= 8 else 255
    color.setAlpha(max(0, min(255, int(round(stored * alpha)))))
    if len(_COLOR_CACHE) >= 64:
        _COLOR_CACHE.clear()
    _COLOR_CACHE[key] = color
    return color


def _badge_font(number: int) -> QFont:
    global _FONT_NORMAL, _FONT_SMALL
    if number < 100:
        if _FONT_NORMAL is None:
            font = QFont()
            font.setPixelSize(10)
            font.setBold(True)
            _FONT_NORMAL = font
        return _FONT_NORMAL
    if _FONT_SMALL is None:
        font = QFont()
        font.setPixelSize(8)
        font.setBold(True)
        _FONT_SMALL = font
    return _FONT_SMALL


def paint(painter: QPainter, item: LayerItem, palette: CanvasPalette) -> None:
    data = item.data
    if not isinstance(data, tuple) or not data:
        return
    over = palette.overlay
    if data[0] == "flow":
        pen = QPen(_color(over.tab, 0.55), max(1.5, over.min_stroke))
        pen.setStyle(_DASH_LINE)
        painter.setPen(pen)
        painter.setBrush(_NO_BRUSH)
        clip = painter.clipBoundingRect() if painter.hasClipping() else QRectF()
        has_clip = not clip.isEmpty()
        c_left = clip.left() - 6.0 if has_clip else 0.0
        c_top = clip.top() - 6.0 if has_clip else 0.0
        c_right = clip.right() + 6.0 if has_clip else 0.0
        c_bottom = clip.bottom() + 6.0 if has_clip else 0.0
        path = QPainterPath()
        for x1, y1, cx, cy, x2, y2 in data[1]:
            if has_clip:
                if (x1 > c_right and cx > c_right and x2 > c_right) or (x1 < c_left and cx < c_left and x2 < c_left):
                    continue
                if (y1 > c_bottom and cy > c_bottom and y2 > c_bottom) or (y1 < c_top and cy < c_top and y2 < c_top):
                    continue
            path.moveTo(x1, y1)
            path.quadTo(cx, cy, x2, y2)
        if not path.isEmpty():
            painter.drawPath(path)
        return
    if data[0] != "badge":
        return
    _kind, number, solid, line = data
    box = QRectF(item.rect.x, item.rect.y, item.rect.width, item.rect.height)
    if line:
        painter.setPen(QPen(_color(over.tab), max(1.0, over.min_stroke)))
        painter.drawLine(QPointF(line[0], line[1]), QPointF(line[2], line[3]))
    if solid:
        painter.setPen(_NO_PEN)
        painter.setBrush(_color(over.tab))
        painter.drawEllipse(box)
        painter.setPen(_color(over.chip_text))
    else:
        painter.setPen(QPen(_color(over.tab), max(1.5, over.min_stroke)))
        painter.setBrush(_color(over.chip_text))
        painter.drawEllipse(box.adjusted(0.75, 0.75, -0.75, -0.75))
        painter.setPen(_color(over.tab))
    painter.setFont(_badge_font(number))
    painter.drawText(box, _ALIGN_CENTER, str(number))
