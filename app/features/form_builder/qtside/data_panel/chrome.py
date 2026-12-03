"""Theme stylesheet for the Data tab and its sheets. Colours come from tokens."""

from __future__ import annotations

from app.features.form_builder.qtside.checkbox_qss import checkbox_indicators


def chrome_qss(tokens: object, root_name: str) -> str:
    name = root_name.replace(".", "\\.")
    root = "QWidget#%s" % name
    panel_bg = getattr(tokens, "panel_bg", "#FFFFFF")
    text_primary = getattr(tokens, "text_primary", "#1E1E1E")
    text_muted = getattr(tokens, "text_muted", "#666666")
    border = getattr(tokens, "border", "#C8C8C8")
    input_bg = getattr(tokens, "input_bg", "") or getattr(tokens, "editor_bg", panel_bg)
    hover_bg = getattr(tokens, "tree_hover_bg", "") or getattr(tokens, "line_highlight", input_bg)
    accent = getattr(tokens, "accent", "#0066CC")
    warn = getattr(tokens, "diag_warning_color", "#B45309")
    err = getattr(tokens, "diag_error_color", "#B91C1C")
    sheet = (
        "%s { background: %s; color: %s; }"
        "%s QScrollArea, %s QWidget#formBuilder\\.dataPanel\\.content { background: %s; border: none; }"
        "%s QLabel[fbFaint=\"true\"] { color: %s; }"
        "%s QLabel[fbProblem=\"warning\"] { color: %s; }"
        "%s QLabel[fbProblem=\"error\"] { color: %s; }"
        "%s QLabel[fbLink=\"true\"] { color: %s; }"
        "%s QPushButton { background: %s; color: %s; border: 1px solid %s; border-radius: 4px; padding: 3px 10px; }"
        "%s QPushButton:hover { background: %s; border-color: %s; }"
        "%s QPushButton:focus { border: 1px solid %s; }"
        "%s QPushButton:disabled { color: %s; }"
        "%s QLineEdit, %s QComboBox, %s QSpinBox, %s QListWidget { background: %s; color: %s; border: 1px solid %s; border-radius: 4px; }"
    ) % (
        root, panel_bg, text_primary,
        root, root, panel_bg,
        root, text_muted,
        root, warn,
        root, err,
        root, accent,
        root, input_bg, text_primary, border,
        root, hover_bg, accent,
        root, accent,
        root, text_muted,
        root, root, root, root, input_bg, text_primary, border,
    )
    return sheet + checkbox_indicators(tokens)


def apply_chrome(widget: object, tokens: object) -> None:
    if tokens is None:
        return
    name = str(getattr(widget, "objectName", lambda: "")() or "formBuilder.dataChrome")
    widget.setStyleSheet(chrome_qss(tokens, name))  # type: ignore[attr-defined]
