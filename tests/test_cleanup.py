"""TASK-008: temporary environments are torn down when no longer used, and agentic-dev leaves no garbage."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from agentic_dev import cleanup, cli, security, taskstate


def _g(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _g(root, "init", "-q", "-b", "main")
    _g(root, "config", "user.email", "t@t")
    _g(root, "config", "user.name", "t")
    (root / "a.txt").write_text("v1\n")
    (root / ".gitignore").write_text(".agent/\n")
    _g(root, "add", "a.txt", ".gitignore")
    _g(root, "commit", "-qm", "base")
    (root / ".agent").mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(cleanup, "STATE_DIR", state)
    return root


def _task(root: Path) -> str:
    return taskstate.new_task(root, "t", "t")["id"]


def test_scanner_scratch_dir_is_removed(repo, tmp_path, monkeypatch):
    seen = []

    def scanner(root, out):
        seen.append(out)
        (out / "raw.json").write_text("{}")
        return {"tool": "x", "status": "ran", "findings": []}
    monkeypatch.setattr(security, "SCANNERS", {"x": scanner})
    security.run_security(repo)
    assert seen and not seen[0].exists()


def test_scanner_scratch_dir_removed_even_if_a_scanner_raises_baseexception(repo, monkeypatch):
    seen = []

    def boom(root, out):
        seen.append(out)
        raise KeyboardInterrupt
    monkeypatch.setattr(security, "SCANNERS", {"x": boom})
    with pytest.raises(KeyboardInterrupt):
        security.run_security(repo)
    assert not seen[0].exists()


def test_dir_env_is_removed_on_done_and_kept_ones_stay(repo, tmp_path):
    tid = _task(repo)
    scratch, shared = tmp_path / "scratch", tmp_path / "shared"
    scratch.mkdir()
    shared.mkdir()
    (scratch / "f").write_text("x")
    cleanup.add(repo, tid, "dir", str(scratch))
    cleanup.add(repo, tid, "dir", str(shared), keep=True)
    lines = cleanup.clean_task(repo, tid)
    assert not scratch.exists() and shared.exists() and any(str(scratch) in x for x in lines)
    envs = taskstate.load(repo, tid)["temp_envs"]
    assert envs[0]["cleaned_at"] and not envs[1].get("cleaned_at")
    assert cleanup.clean_task(repo, tid) == []  # already done: nothing twice


@pytest.mark.parametrize("bad", ["repo", "parent", "home", "state", "gitrepo", "relative"])
def test_dangerous_dirs_are_refused(repo, tmp_path, bad):
    tid = _task(repo)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    ref = {"repo": str(repo), "parent": str(repo.parent), "home": str(Path.home()), "state": str(cleanup.STATE_DIR),
           "gitrepo": str(other), "relative": "scratch"}[bad]
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "dir", ref)


def test_dir_turned_dangerous_after_registration_is_not_removed(repo, tmp_path):
    tid = _task(repo)
    d = tmp_path / "later"
    d.mkdir()
    cleanup.add(repo, tid, "dir", str(d))
    (d / ".git").mkdir()  # became a repository: never removed by guesswork
    lines = cleanup.clean_task(repo, tid)
    assert d.exists() and lines and lines[0].startswith("✗")


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_junction_env_is_refused(repo, tmp_path):
    tid = _task(repo)
    target, j = tmp_path / "target", tmp_path / "junction"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(j), str(target)], check=True, capture_output=True)
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "dir", str(j))


def test_worktree_env(repo, tmp_path):
    tid = _task(repo)
    wt = tmp_path / "wt"
    _g(repo, "worktree", "add", "-q", str(wt), "-b", "wt-branch")
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "worktree", str(repo))  # the main working tree is never an environment
    cleanup.add(repo, tid, "worktree", str(wt))
    assert cleanup.clean_task(repo, tid)[0].startswith("✓")
    assert not wt.exists() and str(wt) not in _g(repo, "worktree", "list")


def test_docker_env_uses_the_right_command(repo, monkeypatch):
    tid = _task(repo)
    calls = []
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    monkeypatch.setattr(cleanup, "_run", lambda args, timeout=300: (calls.append(args), (1, "Error: No such container: x"))[1])
    cleanup.add(repo, tid, "container", "pg-t008")
    cleanup.add(repo, tid, "compose", "t008")
    assert all(x.startswith("✓") for x in cleanup.clean_task(repo, tid))  # already gone counts as removed
    assert ["docker", "rm", "-f", "pg-t008"] in calls
    assert ["docker", "compose", "-p", "t008", "down", "--remove-orphans"] in calls
    assert not any("-v" in c or c[1:3] == ["volume", "rm"] for c in calls)  # volumes: never deleted
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "volume", "pgdata")
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "container", "--all")  # not an option smuggled as a name


def test_process_env_refuses_self_and_init(repo):
    tid = _task(repo)
    for pid in ("0", "1", str(os.getpid()), "abc"):
        with pytest.raises(cleanup.CleanupError):
            cleanup.add(repo, tid, "process", pid)


def test_advance_to_done_tears_down(repo, tmp_path, monkeypatch, capsys):
    tid = _task(repo)
    d = tmp_path / "db-data"
    d.mkdir()
    cleanup.add(repo, tid, "dir", str(d))
    st = taskstate.load(repo, tid)
    st["state"] = "ARTIFACT"
    taskstate.save(repo, st)
    (taskstate.task_dir(repo, tid) / "report.md").write_text("r")
    monkeypatch.setattr(cli, "find_root", lambda: repo)
    monkeypatch.setattr(cli, "_panel_refresh", lambda root: None)
    monkeypatch.setattr(cli, "_yt_events", lambda *a: None)

    class A:
        action, task, note = "advance", tid, ""
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "guarded")
    st["state"] = "ARTIFACT"
    taskstate.save(repo, st)
    assert cli.cmd_task(A()) == 0
    assert d.exists() and f"env clean {tid}" in capsys.readouterr().out  # guarded: only listed
    st["state"] = "ARTIFACT"
    taskstate.save(repo, st)
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    assert cli.cmd_task(A()) == 0
    assert not d.exists() and "borrado" in capsys.readouterr().out


def test_blocked_task_keeps_envs(repo, tmp_path):
    tid = _task(repo)
    d = tmp_path / "keep-while-blocked"
    d.mkdir()
    cleanup.add(repo, tid, "dir", str(d))
    taskstate.block(repo, tid, "cuota")
    assert cleanup.pending_task_envs(repo) == [] and d.exists()  # only DONE tasks are swept


def test_quarantine_retention(repo, monkeypatch):
    q = cleanup.STATE_DIR / "quarantine"
    old, new = q / "old", q / "new"
    old.mkdir(parents=True)
    new.mkdir()
    t = time.time() - 15 * 86400
    os.utime(old, (t, t))
    assert cleanup.prune_quarantine() == 1 and not old.exists() and new.exists()
    (cleanup.STATE_DIR / "policy.json").write_text(json.dumps({"quarantine_days": 0}))
    t = time.time() - 10
    os.utime(new, (t, t))
    assert cleanup.prune_quarantine() == 1


def test_old_worker_images_never_the_current_one(monkeypatch):
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    out = "agentic-dev-worker:1\nagentic-dev-worker:2-aaaa\nagentic-dev-worker:2-bbbb\nother:1"
    removed = []

    def run(args, timeout=300):
        if args[1:3] == ["image", "ls"]:
            return 0, out
        removed.append(args[-1])
        return (1, "conflict: image is being used") if args[-1] == "agentic-dev-worker:1" else (0, "")
    monkeypatch.setattr(cleanup, "_run", run)
    assert cleanup.prune_worker_images("agentic-dev-worker:2-bbbb") == ["agentic-dev-worker:2-aaaa"]
    assert "agentic-dev-worker:2-bbbb" not in removed


def test_merge_deletes_the_task_branch(repo, monkeypatch):
    _g(repo, "switch", "-qc", "agentic/TASK-001")
    (repo / "a.txt").write_text("v2\n")
    _g(repo, "commit", "-qam", "task")
    head = _g(repo, "rev-parse", "--short", "HEAD").strip()
    monkeypatch.setattr(cli.taskstate, "save", lambda root, st: None)
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    st = {"id": "TASK-001", "title": "x", "branch": "agentic/TASK-001", "branch_base": "main"}
    assert cli._task_merge(repo, st, push=False) == 0
    assert "agentic/TASK-001" not in _g(repo, "branch", "--list")
    assert f"@ {head}" in _g(repo, "log", "-1", "--format=%B")  # recreatable from the ledger


def test_sweep_lists_then_removes_stray_tmp_dirs_only(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "old_worker_images", lambda current=None: [])
    monkeypatch.setattr(cleanup.tempfile, "gettempdir", lambda: str(tmp_path / "sysTemp"))
    (tmp_path / "sysTemp").mkdir()
    stray, tracked, ignored, named = (repo / "tmpab12cd34", repo / "tmpzz99yy88", repo / "tmpig_ored", repo / "tmpdir")
    for d in (stray, tracked, ignored, named):
        d.mkdir()
        (d / "f").write_text("x")
    _g(repo, "add", "tmpzz99yy88/f")
    _g(repo, "commit", "-qm", "tracked tmp-looking dir")
    with (repo / ".gitignore").open("a") as f:
        f.write("tmpig_ored/\n")
    listed = cleanup.sweep(repo, apply=False)
    assert any("tmpab12cd34" in x for x in listed) and stray.exists()
    assert not any(n in "".join(listed) for n in ("tmpzz99yy88", "tmpig_ored", "tmpdir"))
    cleanup.sweep(repo, apply=True)
    assert not stray.exists() and tracked.exists() and ignored.exists() and named.exists()


def test_sweep_old_scanner_dirs(tmp_path, monkeypatch):
    sys_tmp = tmp_path / "sysTemp"
    old, fresh = sys_tmp / "agentic-sec-old1", sys_tmp / "agentic-sec-new1"
    old.mkdir(parents=True)
    fresh.mkdir()
    t = time.time() - 7200
    os.utime(old, (t, t))
    monkeypatch.setattr(cleanup.tempfile, "gettempdir", lambda: str(sys_tmp))
    monkeypatch.setattr(cleanup, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(cleanup, "old_worker_images", lambda current=None: [])
    cleanup.sweep(None, apply=True)
    assert not old.exists() and fresh.exists()  # a scan still running is never touched


def test_merge_keeps_the_branch_in_guarded_mode(repo, monkeypatch, capsys):
    _g(repo, "switch", "-qc", "agentic/TASK-002")
    (repo / "a.txt").write_text("v3\n")
    _g(repo, "commit", "-qam", "task")
    monkeypatch.setattr(cli.taskstate, "save", lambda root, st: None)
    st = {"id": "TASK-002", "title": "x", "branch": "agentic/TASK-002", "branch_base": "main"}
    assert cli._task_merge(repo, st, push=False) == 0
    assert "agentic/TASK-002" in _g(repo, "branch", "--list") and "conservada" in capsys.readouterr().out


def test_guard_asks_before_cleanup_commands():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "g", Path(__file__).parent.parent / "hermes" / "plugins" / "agentic-dev" / "guard.py")
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    cats = {c for c, rx in g.RULES if rx.search("agentic-dev clean --yes")}
    assert "cleanup" in cats and not any(rx.search("agentic-dev clean") for c, rx in g.RULES if c == "cleanup")
    assert any(rx.search("agentic-dev env clean TASK-1") for c, rx in g.RULES if c == "cleanup")
