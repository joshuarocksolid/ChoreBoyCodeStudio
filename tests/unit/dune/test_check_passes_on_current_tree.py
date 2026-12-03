import subprocess
from pathlib import Path

import pytest

from tools.dune.check import run

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_check_passes_on_current_tree(capsys: pytest.CaptureFixture[str]) -> None:
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("requires a git checkout (not an installed product tree)")
    try:
        subprocess.run(["git", "--version"], check=True, capture_output=True)
    except (FileNotFoundError, PermissionError) as exc:
        pytest.skip(f"git executable unavailable in this environment: {exc}")

    exit_code = run(REPO_ROOT)

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "dune check ok\n"
    assert captured.err == ""
