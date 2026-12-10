"""`security --task` blocks only on findings the task introduces, not on pre-existing repo debt."""
import subprocess
from pathlib import Path

from agentic_dev import security


def _g(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _g(root, "init", "-q", "-b", "main")
    _g(root, "config", "user.email", "t@t")
    _g(root, "config", "user.name", "t")
    (root / "old.js").write_text("legacy\n")
    (root / "app.js").write_text("v1\n")
    _g(root, "add", ".")
    _g(root, "commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    (root / "app.js").write_text("v2\n")
    (root / "new.js").write_text("n\n")
    _g(root, "add", ".")
    _g(root, "commit", "-qm", "task")
    return root, base


def _f(file, rule="r1", sev="high", tool="semgrep"):
    return {"tool": tool, "category": "sast", "severity": sev, "id": rule, "title": "t", "file": file, "line": 1}


def test_only_new_findings_in_changed_files_count(tmp_path, monkeypatch):
    root, base = _repo(tmp_path)
    # base versions of the changed files: app.js already had r1 once
    monkeypatch.setattr(security, "run_security",
                        lambda r, only=None, fail_on="high", baseline=None: {"scanners": {"sast": {"findings": [_f("app.js")]}}})
    res = {"scanners": {"sast": {"findings": [
        _f("old.js"),            # untouched file: pre-existing debt, never "new"
        _f("app.js"),            # same rule as base (line may have moved): not new
        _f("app.js", "r2"),      # new rule in a changed file: new
        _f("new.js"),            # brand-new file: new
    ]}}}
    new, changed = security.new_since(root, base, res, None, "high")
    assert sorted(changed) == ["app.js", "new.js"]
    assert sorted((f["file"], f["id"]) for f in new) == [("app.js", "r2"), ("new.js", "r1")]


def test_uncommitted_foreign_files_are_not_materialized(tmp_path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "old.js").write_text("dirty, foreign, uncommitted\n")
    seen = {}

    def fake(r, only=None, fail_on="high", baseline=None):
        seen["files"] = sorted(p.relative_to(r).as_posix() for p in Path(r).rglob("*") if p.is_file())
        return {"scanners": {}}

    monkeypatch.setattr(security, "run_security", fake)
    security.new_since(root, base, {"scanners": {}}, None, "high")
    assert seen["files"] == ["app.js"]  # base blob of the changed file only; new.js has no base; old.js untouched


def test_same_named_lockfiles_are_materialized_at_base(tmp_path, monkeypatch):
    """Dependency findings use the lockfile basename: an unchanged functions/package-lock.json must be in
    the base scan too, or its old advisories count as new when only the root lockfile changed."""
    root = tmp_path / "repo"
    root.mkdir()
    _g(root, "init", "-q", "-b", "main")
    _g(root, "config", "user.email", "t@t")
    _g(root, "config", "user.name", "t")
    (root / "functions").mkdir()
    (root / "package-lock.json").write_text('{"version":"1.0.0"}\n')
    (root / "functions" / "package-lock.json").write_text('{"name":"fn"}\n')
    _g(root, "add", ".")
    _g(root, "commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    (root / "package-lock.json").write_text('{"version":"1.0.1"}\n')
    _g(root, "commit", "-qam", "bump")
    seen = {}

    def fake(r, only=None, fail_on="high", baseline=None):
        seen["files"] = sorted(p.relative_to(r).as_posix() for p in Path(r).rglob("*") if p.is_file())
        dep = lambda: {"tool": "osv", "category": "deps", "severity": "high", "id": "GHSA-x", "title": "t", "file": "package-lock.json", "line": 0}
        return {"scanners": {"deps": {"findings": [dep()]}}}  # base: the advisory already lived in functions/

    monkeypatch.setattr(security, "run_security", fake)
    res = {"scanners": {"deps": {"findings": [
        {"tool": "osv", "category": "deps", "severity": "high", "id": "GHSA-x", "title": "t", "file": "package-lock.json", "line": 0},
    ]}}}
    new, changed = security.new_since(root, base, res, None, "high")
    assert seen["files"] == ["functions/package-lock.json", "package-lock.json"]
    assert changed == ["package-lock.json"]
    assert new == []
