"""`task merge` must not be blocked by foreign dirty files the task branch doesn't touch."""
import subprocess
from pathlib import Path

from agentic_dev import cli


def _g(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _g(root, "init", "-q", "-b", "develop")
    _g(root, "config", "user.email", "t@t")
    _g(root, "config", "user.name", "t")
    (root / "app.txt").write_text("v1\n")
    (root / "foreign.env.local").write_text("a\n")
    _g(root, "add", "app.txt", "foreign.env.local")
    _g(root, "commit", "-qm", "base")
    _g(root, "switch", "-qc", "agentic/TASK-001")
    (root / "app.txt").write_text("v2\n")
    _g(root, "commit", "-qam", "task")
    return root


def test_foreign_dirty_file_does_not_block(tmp_path):
    root = _repo(tmp_path)
    (root / "foreign.env.local").write_text("changed by another process\n")
    assert cli.merge_blocking_dirty(root, "agentic/TASK-001", "develop") == []


def test_dirty_file_touched_by_branch_blocks(tmp_path):
    root = _repo(tmp_path)
    (root / "app.txt").write_text("uncommitted task work\n")
    assert cli.merge_blocking_dirty(root, "agentic/TASK-001", "develop") == ["app.txt"]


def test_staged_changes_block(tmp_path):
    root = _repo(tmp_path)
    (root / "foreign.env.local").write_text("staged\n")
    _g(root, "add", "foreign.env.local")
    assert cli.merge_blocking_dirty(root, "agentic/TASK-001", "develop") == ["foreign.env.local"]


def test_task_merge_records_ledger_in_message_and_note(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    base = subprocess.run(["git", "rev-parse", "--short", "develop"], cwd=root, capture_output=True, text=True).stdout.strip()
    monkeypatch.setattr(cli.taskstate, "save", lambda root, st: None)
    st = {"id": "TASK-001", "title": "x", "branch": "agentic/TASK-001", "branch_base": "develop",
          "artifact_url": "https://claude.ai/artifact/abc"}
    assert cli._task_merge(root, st, push=False) == 0
    body = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=root, capture_output=True, text=True).stdout
    assert f"@ {head}" in body and f"antes del merge: {base}" in body and "git revert -m 1" in body
    assert "artifact: https://claude.ai/artifact/abc" in body
    note = subprocess.run(["git", "notes", "--ref", "agentic-ledger", "show", "HEAD"], cwd=root, capture_output=True, text=True).stdout
    assert f"git revert -m 1 {st['merge_commit']}" in note and st["merge_rollback"] == base
