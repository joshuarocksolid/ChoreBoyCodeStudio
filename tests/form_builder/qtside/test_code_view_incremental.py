"""Incremental CodeViewPanel patching, CodeIndex reuse, and TreeSitter queue tests."""

from __future__ import annotations

import pytest

from app.features.form_builder.engine.codegen.literals import py_string
from app.features.form_builder.engine.codegen.names import check_cpp_name, python_attr, python_class_stem
from app.features.form_builder.qtside.code_view.lines import CodeIndex
from app.features.form_builder.qtside.code_view.panel import CodeViewPanel
from app.qt import QtWidgets

QPlainTextEdit = getattr(QtWidgets, "QPlainTextEdit")
QWidget = getattr(QtWidgets, "QWidget")


def _sample_module(lines: int = 80, label_text: str = "Hello") -> str:
    body = [
        "# -*- coding: utf-8 -*-",
        "# cbcs-body-sha256: aaaa1111",
        "from PySide6.QtCore import QCoreApplication",
        "from PySide6.QtWidgets import QLabel, QWidget",
        "",
        "class Ui_Form(object):",
        "    def setupUi(self, Form):",
        '        Form.setObjectName(u"Form")',
    ]
    for idx in range(lines):
        body.append(f"        self.field{idx:03d} = QLabel(Form)")
        body.append(f'        self.field{idx:03d}.setObjectName(u"field{idx:03d}")')
    body.extend(
        [
            "        self.retranslateUi(Form)",
            "",
            "    def retranslateUi(self, Form):",
            f'        self.field000.setText(QCoreApplication.translate(u"Form", u"{label_text}", None))',
            "",
        ]
    )
    return "\n".join(body)


def test_code_view_panel_incremental_patch_preserves_exact_text_and_scroll(qapp) -> None:  # type: ignore[no-untyped-def]
    parent = QWidget()
    editor = QPlainTextEdit(parent)
    panel = CodeViewPanel(parent, editor)
    panel.resize(600, 300)
    panel.show()
    qapp.processEvents()
    try:
        base = _sample_module(lines=80, label_text="Initial")
        panel.show_code(base)
        assert panel.text() == base

        # Same line count edit: updates SHA comment + one retranslate line.
        edited = base.replace("aaaa1111", "bbbb2222").replace('u"Initial"', 'u"Updated"')
        panel.show_code(edited)
        assert panel.text() == edited
        assert editor.document().blockCount() == len(edited.split("\n"))

        # Insert lines in the middle (adds a widget).
        marker = "        self.field010 = QLabel(Form)\n"
        inserted = edited.replace(
            marker,
            marker + '        self.field010.setToolTip(u"tip")\n        self.field010.setEnabled(False)\n',
        ).replace("bbbb2222", "cccc3333")
        panel.show_code(inserted)
        assert panel.text() == inserted
        assert editor.document().blockCount() == len(inserted.split("\n"))

        # Delete lines from the middle.
        panel.show_code(edited)
        assert panel.text() == edited

        # Append lines at the end (no trailing newline change).
        appended = edited + "# trailing comment\n"
        panel.show_code(appended)
        assert panel.text() == appended

        # Delete the appended tail lines.
        panel.show_code(edited)
        assert panel.text() == edited

        # Error transition and recovery.
        panel.show_error("Cannot generate.")
        assert panel.error_text() == "Cannot generate."
        assert panel.text() == ""
        panel.show_code(edited)
        assert panel.error_text() == ""
        assert panel.text() == edited
    finally:
        panel.close()
        parent.close()
        qapp.processEvents()


def test_code_index_incremental_reuse_and_structural_rebuild() -> None:
    base = _sample_module(lines=20, label_text="One")
    idx1 = CodeIndex(base)
    assert idx1.first_line("field000") == 8
    assert idx1.name_on(7) == "Form"
    assert idx1.name_on(8) == "field000"

    # Non-structural edit reuses the existing index instance and preserves line mappings.
    edited = base.replace("aaaa1111", "dddd4444").replace('u"One"', 'u"Two"')
    idx2 = CodeIndex.updated(idx1, edited)
    assert idx2 is idx1
    assert idx2.lines_of("field000") == CodeIndex(edited).lines_of("field000")
    assert idx2.name_on(idx2.lines_of("field000")[-1]) == "field000"

    # Structural rename forces a fresh index with updated mappings.
    renamed = edited.replace("self.field005", "self.totalField")
    idx3 = CodeIndex.updated(idx2, renamed)
    assert idx3 is not idx2
    assert idx3.first_line("totalField") == CodeIndex(renamed).first_line("totalField")
    assert idx3.lines_of("field005") == ()


def test_codegen_fast_literal_and_name_helpers_match_contract() -> None:
    assert py_string("") == 'u""'
    assert py_string("Order Total 123") == 'u"Order Total 123"'
    assert py_string('a"b\\c\nd\re\tf\x00\x1f\x7f\ud800') == 'u"a\\"b\\\\c\\nd\\re\\tf\\x00\\x1f\\x7f\\ud800"'
    assert py_string("café") == 'u"café"'

    assert check_cpp_name("QPushButton") is True
    assert check_cpp_name("Gui::InputField") is True
    assert check_cpp_name("Qt::None") is False
    assert check_cpp_name("class") is False
    assert check_cpp_name("bad name") is False
    assert check_cpp_name("QWidget()") is False

    assert python_attr("field_1") == "field_1"
    assert python_attr("Gui::InputField") == "Gui__InputField"
    assert python_attr("ﬁx") == "fix"
    assert python_class_stem("Gui::InputField") == "Gui_InputField"
    assert python_class_stem("ﬁx::Box") == "fix_Box"


def test_highlighter_chunked_unsignaled_edit_span_matches_exact_diff() -> None:
    from app.treesitter.highlighter_core import TreeSitterHighlighter

    class _Dummy:
        def __init__(self) -> None:
            self._pending_edits = []

        _char_to_byte_offset = staticmethod(TreeSitterHighlighter._char_to_byte_offset)
        _char_to_point = staticmethod(TreeSitterHighlighter._char_to_point)

    prefix_block = ("x = 1234567890\n" * 600)
    suffix_block = ("y = 9876543210\n" * 600)
    old_src = prefix_block + "target = 'alpha'\n" + suffix_block
    new_src = prefix_block + "target = 'beta_longer'\n" + suffix_block
    dummy = _Dummy()
    TreeSitterHighlighter._record_unsignaled_edit(dummy, old_src, new_src)  # type: ignore[arg-type]
    edit = dummy._pending_edits[0]
    expected_start = len(prefix_block) + len("target = '")
    assert edit.start_byte == expected_start
    assert edit.old_end_byte == expected_start + len("alpha")
    assert edit.new_end_byte == expected_start + len("beta_longer")
    assert edit.start_point[0] == 600
    assert edit.new_end_point[0] == 600
