"""Check-box indicators for form-builder surfaces. Same drawing as the shell section."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Dict

_SVG_CACHE: Dict[str, str] = {}


def _contrasting_ink(hex_color: str) -> str:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            r = int(cleaned[0:2], 16)
            g = int(cleaned[2:4], 16)
            b = int(cleaned[4:6], 16)
            if (0.299 * r + 0.587 * g + 0.114 * b) > 175:
                return "#000000"
        except ValueError:
            pass
    return "#FFFFFF"


def _checked_svg_path(accent: str) -> str:
    ink = _contrasting_ink(accent)
    cached = _SVG_CACHE.get(ink)
    if cached is not None and os.path.isfile(cached):
        return cached
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 14 14">'
        '<path d="M3.2 7.3 L5.8 9.9 L10.8 4.4" stroke="%s" stroke-width="2.0"'
        ' fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    ) % ink
    digest = hashlib.sha256(svg.encode("utf-8")).hexdigest()[:12]
    path = Path(tempfile.gettempdir()) / ("cbcs_fb_check_%s.svg" % digest)
    if not path.is_file():
        try:
            path.write_text(svg, encoding="utf-8")
        except OSError:
            return ""
    posix = path.as_posix()
    _SVG_CACHE[ink] = posix
    return posix


def checkbox_indicators(tokens: object) -> str:
    border_width = int(getattr(tokens, "focus_border_width", 1) or 1)
    accent = str(getattr(tokens, "accent", "") or "")
    border = str(getattr(tokens, "border", "") or "")
    input_bg = str(getattr(tokens, "input_bg", "") or "")
    panel_bg = str(getattr(tokens, "panel_bg", "") or "")
    image = _checked_svg_path(accent)
    image_rule = ' image: url("%s");' % image if image else ""
    return (
        "QCheckBox::indicator { width: 14px; height: 14px; border: %dpx solid %s; border-radius: 3px; background: %s; }"
        "QCheckBox::indicator:hover { border-color: %s; }"
        "QCheckBox::indicator:checked { border: %dpx solid %s; background: %s;%s }"
        "QCheckBox::indicator:disabled { background: %s; border-color: %s; }"
        "QCheckBox::indicator:checked:disabled { border: %dpx solid %s; background: %s;%s }"
    ) % (
        border_width, border, input_bg,
        accent,
        border_width, accent, accent, image_rule,
        panel_bg, border,
        border_width, accent, accent, image_rule,
    )
