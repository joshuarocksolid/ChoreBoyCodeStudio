"""Shared control styling for shell widgets."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from app.shell.theme_tokens import ShellThemeTokens

_SVG_FILE_CACHE: dict[tuple[str, str, str], str] = {}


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


def _write_cached_svg(kind: str, primary: str, secondary: str, svg: str) -> str:
    key = (kind, primary, secondary)
    cached = _SVG_FILE_CACHE.get(key)
    if cached is not None and os.path.isfile(cached):
        return cached
    digest = hashlib.sha256(svg.encode("utf-8")).hexdigest()[:12]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    svg_dir = Path(tempfile.gettempdir()) / f"cbcs_svg_{uid}"
    path = svg_dir / f"cbcs_{kind}_{digest}.svg"
    if not path.is_file():
        try:
            svg_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(svg, encoding="utf-8")
        except OSError:
            return ""
    posix = path.as_posix()
    _SVG_FILE_CACHE[key] = posix
    return posix


def ensure_checkbox_checked_svg(accent: str, stroke: str | None = None) -> str:
    """Return a filesystem path to a cached checkmark SVG usable in Qt QSS url()."""
    ink = stroke or _contrasting_ink(accent)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 14 14">'
        f'<path d="M3.2 7.3 L5.8 9.9 L10.8 4.4" stroke="{ink}" stroke-width="2.0"'
        ' fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    return _write_cached_svg("check", accent, ink, svg)


def ensure_dropdown_chevron_svg(color: str) -> str:
    """Return a filesystem path to a cached down-chevron SVG usable in Qt QSS url()."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
        f'<path d="M2.2 3.6 L5.0 6.6 L7.8 3.6" stroke="{color}" stroke-width="1.5"'
        ' fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    return _write_cached_svg("chevron", color, "", svg)


def shell_section_checkbox_indicators(tokens: ShellThemeTokens) -> str:
    """Return shell-wide QCheckBox indicator styling."""
    border_width = tokens.focus_border_width
    checked_image = ensure_checkbox_checked_svg(tokens.accent)
    disabled_image = ensure_checkbox_checked_svg(tokens.panel_bg, stroke=tokens.text_muted)
    checked_rule = f'    image: url("{checked_image}");' if checked_image else ""
    disabled_rule = f'    image: url("{disabled_image}");' if disabled_image else "    image: none;"
    return f"""/* -- Check boxes (indicator) ------------------------------------------- */
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: {border_width}px solid {tokens.border};
    border-radius: 3px;
    background: {tokens.input_bg};
}}
QCheckBox::indicator:hover {{
    border-color: {tokens.accent};
}}
QCheckBox::indicator:checked {{
    border: {border_width}px solid {tokens.accent};
    background: {tokens.accent};
{checked_rule}
}}
QCheckBox::indicator:disabled {{
    background: {tokens.panel_bg};
    border-color: {tokens.border};
}}
QCheckBox::indicator:checked:disabled {{
    background: {tokens.panel_bg};
    border-color: {tokens.border};
{disabled_rule}
}}
"""
