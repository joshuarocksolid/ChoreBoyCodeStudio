"""Unit tests for find-in-files helper logic."""

from pathlib import Path
import threading
import time

import pytest

from app.editors.search_panel import SearchMatch, SearchOptions, SearchWorker, find_in_files, replace_in_files

pytestmark = pytest.mark.unit


def test_find_in_files_returns_matches_with_line_numbers(tmp_path: Path) -> None:
    """Search should return file/line snippets for matching text."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "alpha.py").write_text("hello\nneedle here\n", encoding="utf-8")
    (project_root / "beta.py").write_text("needle again\n", encoding="utf-8")

    matches = find_in_files(project_root, "needle")

    assert len(matches) == 2
    assert matches[0].relative_path == "alpha.py"
    assert matches[0].line_number == 2
    assert matches[1].relative_path == "beta.py"
    assert matches[1].line_number == 1


def test_find_in_files_ignores_cbcs_metadata_directory(tmp_path: Path) -> None:
    """Search should skip cbcs metadata files."""
    project_root = tmp_path / "project"
    (project_root / "cbcs").mkdir(parents=True)
    (project_root / "cbcs" / "secret.txt").write_text("needle", encoding="utf-8")

    assert find_in_files(project_root, "needle") == []


def test_search_worker_emits_results_and_done_callbacks(tmp_path: Path) -> None:
    """Background worker should call on_results and on_done."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "alpha.py").write_text("needle\n", encoding="utf-8")

    seen: list[str] = []
    done = threading.Event()

    worker = SearchWorker(
        project_root=project_root,
        query="needle",
        on_results=lambda matches, _query, _gen: seen.append(matches[0].relative_path if matches else "none"),
        on_done=done.set,
    )
    worker.start()

    assert done.wait(timeout=2.0)
    assert seen == ["alpha.py"]


def test_search_worker_cancel_prevents_results_callback(tmp_path: Path) -> None:
    """Cancelled worker should not emit on_results callback."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    for index in range(200):
        (project_root / f"f{index}.py").write_text("needle\n", encoding="utf-8")

    seen: list[str] = []
    done = threading.Event()
    worker = SearchWorker(
        project_root=project_root,
        query="needle",
        on_results=lambda matches, _query, _gen: seen.append(str(len(matches))),
        on_done=done.set,
    )
    worker.cancel()
    worker.start()
    assert done.wait(timeout=2.0)
    time.sleep(0.05)
    assert seen == []


def test_find_in_files_respects_pre_set_cancel_event(tmp_path: Path) -> None:
    """Search should short-circuit immediately when cancellation is already requested."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "alpha.py").write_text("needle\n", encoding="utf-8")
    cancel_event = threading.Event()
    cancel_event.set()

    assert find_in_files(project_root, "needle", cancel_event=cancel_event) == []


def test_find_in_files_case_sensitive(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("Hello\nhello\nHELLO\n", encoding="utf-8")

    opts_sensitive = SearchOptions(case_sensitive=True)
    matches = find_in_files(project_root, "Hello", options=opts_sensitive)
    assert len(matches) == 1
    assert matches[0].line_number == 1

    opts_insensitive = SearchOptions(case_sensitive=False)
    matches = find_in_files(project_root, "Hello", options=opts_insensitive)
    assert len(matches) == 3


def test_find_in_files_whole_word(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("cat\ncatalog\nthe cat sat\n", encoding="utf-8")

    opts = SearchOptions(whole_word=True)
    matches = find_in_files(project_root, "cat", options=opts)
    assert len(matches) == 2
    lines = {m.line_number for m in matches}
    assert lines == {1, 3}


def test_find_in_files_regex(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("foo123\nbar456\nfoo789\n", encoding="utf-8")

    opts = SearchOptions(regex=True)
    matches = find_in_files(project_root, r"foo\d+", options=opts)
    assert len(matches) == 2


def test_find_in_files_rejects_overlong_regex_query(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("needle\n", encoding="utf-8")

    opts = SearchOptions(regex=True)
    matches = find_in_files(project_root, "a" * 513, options=opts)

    assert matches == []


def test_find_in_files_include_globs(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("needle\n", encoding="utf-8")
    (project_root / "b.txt").write_text("needle\n", encoding="utf-8")

    opts = SearchOptions(include_globs=["*.py"])
    matches = find_in_files(project_root, "needle", options=opts)
    assert len(matches) == 1
    assert matches[0].relative_path == "a.py"


def test_find_in_files_exclude_globs(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("needle\n", encoding="utf-8")
    (project_root / "b.py").write_text("needle\n", encoding="utf-8")

    opts = SearchOptions(exclude_globs=["b.py"])
    matches = find_in_files(project_root, "needle", options=opts)
    assert len(matches) == 1
    assert matches[0].relative_path == "a.py"


def test_find_in_files_exclude_patterns_skip_directory_tree(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    generated = project_root / "generated"
    generated.mkdir()
    (generated / "hidden.py").write_text("needle\n", encoding="utf-8")
    (project_root / "visible.py").write_text("needle\n", encoding="utf-8")

    matches = find_in_files(project_root, "needle", exclude_patterns=["generated"])

    assert len(matches) == 1
    assert matches[0].relative_path == "visible.py"


def test_find_in_files_returns_column_and_length(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("   needle here\n", encoding="utf-8")

    matches = find_in_files(project_root, "needle")
    assert len(matches) == 1
    assert matches[0].column == 3
    assert matches[0].match_length == 6


def test_replace_in_files_basic(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    file_a = project_root / "a.py"
    file_a.write_text("hello world\nhello again\n", encoding="utf-8")

    matches = find_in_files(project_root, "hello")
    count = replace_in_files(matches, "goodbye", "hello")
    assert count == 2
    assert file_a.read_text() == "goodbye world\ngoodbye again\n"


def test_replace_in_files_with_regex(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    file_a = project_root / "a.py"
    file_a.write_text("foo123\nbar456\nfoo789\n", encoding="utf-8")

    opts = SearchOptions(regex=True)
    matches = find_in_files(project_root, r"foo\d+", options=opts)
    count = replace_in_files(matches, "replaced", r"foo\d+", options=opts)
    assert count == 2
    assert "replaced" in file_a.read_text()


def test_search_worker_with_options(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.py").write_text("Hello\nhello\n", encoding="utf-8")

    seen: list[int] = []
    done = threading.Event()
    opts = SearchOptions(case_sensitive=True)

    worker = SearchWorker(
        project_root=project_root,
        query="Hello",
        options=opts,
        on_results=lambda matches, _q, _gen: seen.append(len(matches)),
        on_done=done.set,
    )
    worker.start()
    assert done.wait(timeout=2.0)
    assert seen == [1]


def test_search_worker_on_results_exception_still_calls_done(tmp_path: Path) -> None:
    """Worker should still execute on_done when on_results raises."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "alpha.py").write_text("needle\n", encoding="utf-8")

    done = threading.Event()

    def _raise_on_results(_matches: list[SearchMatch], _query: str, _gen: int) -> None:
        raise RuntimeError("boom")

    worker = SearchWorker(
        project_root=project_root,
        query="needle",
        on_results=_raise_on_results,
        on_done=done.set,
    )
    worker.start()

    assert done.wait(timeout=2.0)


def test_search_worker_on_done_exception_does_not_leave_thread_running(tmp_path: Path) -> None:
    """Worker should finish even if on_done callback raises."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "alpha.py").write_text("needle\n", encoding="utf-8")
    seen: list[int] = []

    def _raise_on_done() -> None:
        raise RuntimeError("done failure")

    worker = SearchWorker(
        project_root=project_root,
        query="needle",
        on_results=lambda matches, _query, _gen: seen.append(len(matches)),
        on_done=_raise_on_done,
    )
    worker.start()

    deadline = time.time() + 2.0
    while worker.is_running() and time.time() < deadline:
        time.sleep(0.01)

    assert worker.is_running() is False
    assert seen == [1]


def test_find_in_files_line_numbers_ignore_form_feed_in_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A form feed or U+2028 is not a line break for line numbers or replace."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.txt").write_text("one\x0ctwo\u2028x\nneedle\n", encoding="utf-8")

    fast = find_in_files(project_root, "needle")
    monkeypatch.setattr("app.editors.search_panel._FAST_PREFILTER_MAX_BYTES", 0)
    slow = find_in_files(project_root, "needle")

    assert [m.line_number for m in fast] == [2]
    assert [m.line_number for m in slow] == [2]
    assert replace_in_files(fast, "pin", "needle") == 1
    assert (project_root / "a.txt").read_text(encoding="utf-8") == "one\x0ctwo\u2028x\npin\n"
