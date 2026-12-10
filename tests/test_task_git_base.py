"""git_base de una tarea nueva: si el develop local está detrás de origin, la base es origin (TASK-033 de un repo web)."""
import subprocess
from pathlib import Path

from agentic_dev import cli


def _g(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _clone_behind(tmp_path: Path) -> tuple[Path, str, str]:
    origin = tmp_path / "origin"
    origin.mkdir()
    _g(origin, "init", "-q", "-b", "develop")
    _g(origin, "config", "user.email", "t@t")
    _g(origin, "config", "user.name", "t")
    (origin / "a.txt").write_text("1\n")
    _g(origin, "add", "a.txt")
    _g(origin, "commit", "-qm", "base")
    old = _g(origin, "rev-parse", "--short", "HEAD")
    work = tmp_path / "work"
    _g(tmp_path, "clone", "-q", str(origin), str(work))
    (origin / "a.txt").write_text("2\n")
    _g(origin, "commit", "-qam", "ajeno")
    new = _g(origin, "rev-parse", "--short", "HEAD")
    _g(work, "fetch", "-q", "origin")
    return work, old, new


def test_local_behind_uses_origin(tmp_path):
    work, old, new = _clone_behind(tmp_path)
    assert _g(work, "rev-parse", "--short", "HEAD") == old
    assert cli._task_git_base(work) == new


def test_local_ahead_keeps_head(tmp_path):
    work, _old, _new = _clone_behind(tmp_path)
    _g(work, "config", "user.email", "t@t")
    _g(work, "config", "user.name", "t")
    _g(work, "merge", "-q", "--ff-only", "origin/develop")
    (work / "b.txt").write_text("x\n")
    _g(work, "add", "b.txt")
    _g(work, "commit", "-qm", "propio")
    head = _g(work, "rev-parse", "--short", "HEAD")
    assert cli._task_git_base(work) == head


def test_no_remote_keeps_head(tmp_path):
    root = tmp_path / "solo"
    root.mkdir()
    _g(root, "init", "-q", "-b", "develop")
    _g(root, "config", "user.email", "t@t")
    _g(root, "config", "user.name", "t")
    (root / "a.txt").write_text("1\n")
    _g(root, "add", "a.txt")
    _g(root, "commit", "-qm", "base")
    assert cli._task_git_base(root) == _g(root, "rev-parse", "--short", "HEAD")
