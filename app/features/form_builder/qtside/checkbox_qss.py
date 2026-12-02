"""Check-box indicators for form-builder surfaces. Same drawing as the shell section."""

from __future__ import annotations

from pathlib import Path

_THEME_DIR = Path(__file__).resolve().parent / "theme"


def _is_light_accent(hex_color: str) -> bool:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            r = int(cleaned[0:2], 16)
            g = int(cleaned[2:4], 16)
            b = int(cleaned[4:6], 16)
            return (0.299 * r + 0.587 * g + 0.114 * b) > 175
        except ValueError:
            pass
    return False


def _checked_svg_path(accent: str) -> str:
    name = "check-dark.svg" if _is_light_accent(accent) else "check-light.svg"
    path = _THEME_DIR / name
    return path.as_posix() if path.is_file() else ""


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
