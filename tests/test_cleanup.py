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


@pytest.mark.parametrize("bad", ["repo", "parent", "home", "state", "gitrepo", "relative", "dotgit", "DOTGIT",
                                 "repo_src", "nested_repo", "foreign_worktree", "system", "unc", "extended", "outside"])
def test_dangerous_dirs_are_refused(repo, tmp_path, bad):
    tid = _task(repo)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    deep = tmp_path / "box" / "a" / "b"
    (deep / ".git").mkdir(parents=True)
    wt = tmp_path / "fwt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: C:/elsewhere/.git/worktrees/x\n")
    ref = {"repo": str(repo), "parent": str(repo.parent), "home": str(Path.home()), "state": str(cleanup.STATE_DIR),
           "gitrepo": str(other), "relative": "scratch", "dotgit": str(repo / ".git"), "DOTGIT": str(repo / ".GIT"),
           "repo_src": str(repo / "src"), "nested_repo": str(tmp_path / "box"), "foreign_worktree": str(wt),
           "system": os.environ.get("SystemRoot", "/usr"), "unc": "\\\\localhost\\c$\\Windows",
           "extended": "\\\\?\\" + str(tmp_path / "scratch"), "outside": str(Path.home() / "Desktop")}[bad]
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "dir", ref)


def test_repo_agent_tmp_is_allowed(repo):
    tid = _task(repo)
    d = repo / ".agent" / "tmp" / "fixtures"
    d.mkdir(parents=True)
    cleanup.add(repo, tid, "dir", str(d))
    assert cleanup.clean_task(repo, tid)[0].startswith("✓") and not d.exists()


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


class FakeDocker:
    def __init__(self):
        self.ids = {"container:pg-t008": "c1", "compose:t008": "a1 /w/t008\nb1 /w/t008", "network:net-t008": "n1"}
        self.calls = []

    def __call__(self, args, timeout=300):
        self.calls.append(args)
        if args[1] == "ps":
            v = self.ids.get("compose:" + next(x for x in args if x.startswith("label=")).rsplit("=", 1)[1])
            return (0, v or "")
        if args[2:3] == ["inspect"]:
            v = self.ids.get(f"{args[1]}:{args[-1]}")
            return (0, v) if v else (1, f"Error: No such object: {args[-1]}")
        return 0, ""


def test_docker_env_uses_the_right_command(repo, monkeypatch):
    tid = _task(repo)
    fake = FakeDocker()
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    monkeypatch.setattr(cleanup, "_run", fake)
    monkeypatch.setattr(cleanup, "_stdout", fake)
    cleanup.add(repo, tid, "container", "pg-t008")
    cleanup.add(repo, tid, "compose", "t008")
    assert all(x.startswith("✓") for x in cleanup.clean_task(repo, tid))
    assert ["docker", "rm", "-f", "pg-t008"] in fake.calls
    assert ["docker", "compose", "-p", "t008", "down", "--remove-orphans"] in fake.calls
    assert not any("-v" in c or c[1:3] == ["volume", "rm"] for c in fake.calls)  # volumes: never deleted
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "volume", "pgdata")
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "container", "no-existe")  # registered right after creating it, never before


def test_docker_env_that_changed_is_not_touched(repo, monkeypatch):
    tid = _task(repo)
    fake = FakeDocker()
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    monkeypatch.setattr(cleanup, "_run", fake)
    monkeypatch.setattr(cleanup, "_stdout", fake)
    cleanup.add(repo, tid, "container", "pg-t008")
    cleanup.add(repo, tid, "compose", "t008")
    cleanup.add(repo, tid, "network", "net-t008")
    fake.ids.update({"container:pg-t008": "c2", "compose:t008": "z9 /otro/proyecto"})  # same names, other resources
    del fake.ids["network:net-t008"]  # gone: counts as removed
    lines = cleanup.clean_task(repo, tid)
    assert [x[0] for x in lines] == ["✗", "✗", "✓"]
    assert not any(c[1] in ("rm", "compose") for c in fake.calls)


def test_entry_without_identity_is_refused(repo, monkeypatch):
    """A hand-edited state.json entry skips `add`: teardown validates it again and never acts blind."""
    tid = _task(repo)
    st = taskstate.load(repo, tid)
    st["temp_envs"] = [{"kind": "process", "ref": "-1"}, {"kind": "container", "ref": "pg-t008"},
                       {"kind": "bogus", "ref": "x"}, {"kind": "dir", "ref": "C:\\x\x00bad"}]
    taskstate.save(repo, st)
    fake = FakeDocker()
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    monkeypatch.setattr(cleanup, "_run", fake)
    monkeypatch.setattr(cleanup, "_stdout", fake)
    monkeypatch.setattr(cleanup.os, "kill", lambda *a: pytest.fail("killed"))
    assert all(x.startswith("✗") for x in cleanup.clean_task(repo, tid))
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "container", "--all")  # not an option smuggled as a name


def test_process_env_refuses_self_and_init(repo):
    tid = _task(repo)
    for pid in ("0", "1", str(os.getpid()), str(os.getppid()), "abc", "-1"):
        with pytest.raises(cleanup.CleanupError):
            cleanup.add(repo, tid, "process", pid)


def test_process_env_kills_only_the_same_process(repo, monkeypatch):
    import sys
    tid = _task(repo)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        cleanup.add(repo, tid, "process", str(p.pid))
        assert taskstate.load(repo, tid)["temp_envs"][0]["identity"]
        assert cleanup.clean_task(repo, tid)[0].startswith("✓")
        assert p.wait(timeout=10) is not None
    finally:
        p.kill()
    # a recycled PID: same number, another start time
    tid2 = _task(repo)
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        cleanup.add(repo, tid2, "process", str(q.pid))
        with monkeypatch.context() as m:  # undone before q.kill(), which uses os.kill itself on POSIX
            m.setattr(cleanup, "_proc_start", lambda pid: "otro-arranque")
            m.setattr(cleanup.os, "kill", lambda *a: pytest.fail("killed a recycled PID"))
            m.setattr(cleanup.os, "killpg", lambda *a: pytest.fail("killed a recycled PID"), raising=False)
            m.setattr(cleanup, "_run", lambda *a, **k: pytest.fail("taskkill on a recycled PID"))
            assert cleanup.clean_task(repo, tid2)[0].startswith("✗")
    finally:
        q.kill()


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
    (cleanup.STATE_DIR / "policy.json").write_text(json.dumps({"quarantine_days": 0}))  # floored to 1 day
    t = time.time() - 10
    os.utime(new, (t, t))
    assert cleanup.prune_quarantine() == 0 and new.exists()
    t = time.time() - 2 * 86400
    os.utime(new, (t, t))
    assert cleanup.prune_quarantine() == 1


def test_old_worker_images_never_the_current_one(monkeypatch):
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    old, new = "2026-01-01 10:00:00 -0600 CST", time.strftime("%Y-%m-%d %H:%M:%S") + " -0600 CST"
    out = (f"agentic-dev-worker:1\t{old}\nagentic-dev-worker:2-aaaa\t{old}\nagentic-dev-worker:2-bbbb\t{old}\n"
           f"agentic-dev-worker:3-fresh\t{new}\nother:1\t{old}")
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


def test_merge_never_deletes_a_branch_outside_agentic_task(repo, monkeypatch):
    _g(repo, "switch", "-qc", "feature/x")
    (repo / "a.txt").write_text("v4\n")
    _g(repo, "commit", "-qam", "task")
    monkeypatch.setattr(cli.taskstate, "save", lambda root, st: None)
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    st = {"id": "TASK-003", "title": "x", "branch": "feature/x", "branch_base": "main"}
    assert cli._task_merge(repo, st, push=False) == 0
    assert "feature/x" in _g(repo, "branch", "--list")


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
    rx = dict(g.RULES)["cleanup"]
    for cmd in ("agentic-dev clean --yes", "agentic-dev clean --y", "python -m agentic_dev clean --yes",
                "agentic-dev.exe clean --yes", '"agentic-dev" clean --yes', "uv run agentic-dev env clean TASK-1",
                "python -m agentic_dev env clean T", "python -m agentic_dev.cli clean --yes",
                "agentic-dev 'clean' --yes", "agentic-dev \\\n clean --yes", "AGENTIC_DEV_ALLOW=cleanup agentic-dev x"):
        assert rx.search(cmd), cmd
    assert not rx.search("agentic-dev clean") and not rx.search("agentic-dev env list")


def test_cli_refuses_cleanup_in_guarded_mode_without_a_human(repo, monkeypatch, capsys):
    monkeypatch.setattr(cli, "find_root", lambda: repo)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.delenv("AGENTIC_DEV_ALLOW", raising=False)

    class A:
        yes = True
    assert cli.cmd_clean(A()) == 1 and "guarded" in capsys.readouterr().out
    monkeypatch.setenv("AGENTIC_DEV_ALLOW", "cleanup")
    monkeypatch.setattr(cleanup, "sweep", lambda root, apply: [])
    assert cli.cmd_clean(A()) == 0


def test_sweep_isolation_orphans(tmp_path, monkeypatch):
    state = tmp_path / "state"
    iso = state / "isolation"
    old, live = iso / "run-old", iso / "run-live"
    old.mkdir(parents=True)
    live.mkdir()
    (live / ".deadline").write_text(str(time.time() + 3600))
    t = time.time() - 2 * 86400
    os.utime(old, (t, t))
    monkeypatch.setattr(cleanup, "STATE_DIR", state)
    monkeypatch.setattr(cleanup.tempfile, "gettempdir", lambda: str(tmp_path / "sysTemp"))
    (tmp_path / "sysTemp").mkdir()
    monkeypatch.setattr(cleanup, "old_worker_images", lambda current=None, min_age_days=0: [])
    assert any("run-old" in x for x in cleanup.sweep(None, apply=False))
    cleanup.sweep(None, apply=True)
    assert not old.exists() and live.exists()


def test_stray_tmp_dirs_need_a_git_repo(tmp_path):
    (tmp_path / "tmpab12cd34").mkdir()
    assert cleanup.stray_tmp_dirs(tmp_path) == []


def test_merge_keeps_branches_when_the_base_push_fails(repo, monkeypatch, capsys):
    _g(repo, "switch", "-qc", "agentic/TASK-004")
    (repo / "a.txt").write_text("v5\n")
    _g(repo, "commit", "-qam", "task")
    monkeypatch.setattr(cli.taskstate, "save", lambda root, st: None)
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    st = {"id": "TASK-004", "title": "x", "branch": "agentic/TASK-004", "branch_base": "main"}
    assert cli._task_merge(repo, st, push=True) == 0  # no origin: the push fails
    out = capsys.readouterr().out
    assert "agentic/TASK-004" in _g(repo, "branch", "--list") and "conservada" in out


def test_env_list_survives_a_corrupt_state(repo, monkeypatch, capsys):
    tid = _task(repo)
    bad = taskstate.artifacts_dir(repo) / "TASK-999-x"
    bad.mkdir()
    (bad / "state.json").write_text("{nope")
    monkeypatch.setattr(cli, "find_root", lambda: repo)

    class A:
        action, task = "list", None
    assert cli.cmd_env(A()) == 0 and "ilegible" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="taskkill /T on Windows; killpg covered by POSIX semantics")
def test_process_tree_is_killed(repo):
    import sys
    tid = _task(repo)
    code = ("import subprocess,sys,time;"
            "c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
            "print(c.pid,flush=True);time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    try:
        cleanup.add(repo, tid, "process", str(p.pid))
        assert cleanup.clean_task(repo, tid)[0].startswith("✓")
        p.wait(timeout=10)
        deadline = time.time() + 10
        while cleanup._proc_start(child) and time.time() < deadline:
            time.sleep(0.2)
        assert cleanup._proc_start(child) is None
    finally:
        p.kill()
        subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True)


def test_compose_recreated_needs_registering_again(repo, monkeypatch):
    tid = _task(repo)
    fake = FakeDocker()
    monkeypatch.setattr(cleanup, "which", lambda n: n)
    monkeypatch.setattr(cleanup, "_run", fake)
    monkeypatch.setattr(cleanup, "_stdout", fake)
    cleanup.add(repo, tid, "compose", "t008")
    fake.ids["compose:t008"] = "x7 /w/t008\ny8 /w/t008"  # `up` recreated every container, same working dir
    assert cleanup.clean_task(repo, tid)[0].startswith("✗")  # could be the user's own `up` there: not touched
    assert not any(c[1] == "compose" for c in fake.calls)
    cleanup.add(repo, tid, "compose", "t008")  # the agent registers again after its `up`: identity refreshed
    assert cleanup.clean_task(repo, tid)[0].startswith("✓")
    assert ["docker", "compose", "-p", "t008", "down", "--remove-orphans"] in fake.calls


def test_docker_identity_ignores_stderr_warnings(monkeypatch):
    monkeypatch.setattr(cleanup, "which", lambda n: n)

    class R:
        returncode, stdout, stderr = 0, "sha256:abc\n", "WARNING: something"
    monkeypatch.setattr(cleanup.subprocess, "run", lambda *a, **k: R())
    assert cleanup._docker_identity("container", "x") == "sha256:abc"


def test_dir_recreated_at_the_same_path_is_not_removed(repo, tmp_path):
    tid = _task(repo)
    d = tmp_path / "again"
    d.mkdir()
    (tmp_path / "holder").mkdir()  # keeps the old file id from being reused at once
    cleanup.add(repo, tid, "dir", str(d))
    st = taskstate.load(repo, tid)
    st["temp_envs"][0]["identity"] = "0:12345"  # what a different dir at this path would look like
    taskstate.save(repo, st)
    lines = cleanup.clean_task(repo, tid)
    assert lines[0].startswith("✗") and d.exists()


def test_bare_repo_and_temp_override_are_refused(repo, tmp_path, monkeypatch):
    tid = _task(repo)
    bare = tmp_path / "bare.git-copy"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, tid, "dir", str(bare))
    target = Path.home() / ".agentic-dev-test-not-temp"
    monkeypatch.setenv("TEMP", str(Path.home()))
    monkeypatch.setenv("TMP", str(Path.home()))
    monkeypatch.setenv("TMPDIR", str(Path.home()))
    cleanup.tempfile.tempdir = None
    try:
        assert str(Path.home()) not in [str(x) for x in cleanup._system_temp_roots()]
        assert cleanup._unsafe_dir(target, repo)
    finally:
        cleanup.tempfile.tempdir = None


@pytest.mark.parametrize("pid", ["²", "99999999999", "4294967296"])
def test_odd_pids_are_refused(repo, pid):
    with pytest.raises(cleanup.CleanupError):
        cleanup.add(repo, _task(repo), "process", pid)
    assert cleanup._proc_start(2 ** 40) is None


def test_interactive_needs_a_real_console(monkeypatch):
    monkeypatch.setattr(cli.sys, "stdin", None)
    assert cli._interactive() is False


def test_isolation_orphan_needs_a_day_even_past_its_deadline(tmp_path):
    from agentic_dev import isolation
    d = tmp_path / "run"
    d.mkdir()
    (d / ".deadline").write_text(str(time.time() - 60))
    assert isolation.stale_entries(tmp_path) == [d]
    assert isolation.stale_entries(tmp_path, 24 * 3600, at_least=True) == []
    (d / ".keep").write_text("sandbox-tree")
    t = time.time() - 2 * 86400
    os.utime(d, (t, t))
    assert isolation.stale_entries(tmp_path) == []  # a rescued sandbox copy lives as long as a quarantine entry


def test_session_ancestors_are_refused_and_children_born_later_die(repo):
    import sys
    tid = _task(repo)
    for pid in cleanup._ancestors(os.getpid()) - {os.getpid()}:
        with pytest.raises(cleanup.CleanupError):
            cleanup.add(repo, tid, "process", str(pid))
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        start = cleanup._proc_start(p.pid)
        kids = [k for k, _ in cleanup._descendants(os.getpid(), cleanup._proc_start(os.getpid()))]
        assert p.pid in kids
        if start.isdigit():  # numeric start times (Windows, Linux): one born "before" its parent is a stranger
            assert p.pid not in [k for k, _ in cleanup._descendants(os.getpid(), str(int(start) + 10 ** 12))]
        assert cleanup._terminate(p.pid, "otro-arranque") is None and p.poll() is None  # another process: untouched
    finally:
        p.kill()


def test_gone_resource_without_identity_counts_as_removed(repo, tmp_path):
    tid = _task(repo)
    st = taskstate.load(repo, tid)
    st["temp_envs"] = [{"kind": "dir", "ref": str(tmp_path / "never-existed")}]
    taskstate.save(repo, st)
    assert cleanup.clean_task(repo, tid)[0].startswith("✓")


@pytest.mark.skipif(os.name != "nt", reason="8.3 short names are a Windows feature")
def test_short_name_is_stored_long_and_removed(repo, tmp_path):
    import ctypes
    tid = _task(repo)
    d = tmp_path / "a-rather-long-directory-name"
    d.mkdir()
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(d), buf, len(buf))
    if not n or buf.value == str(d):
        pytest.skip("8.3 names disabled on this volume")
    cleanup.add(repo, tid, "dir", buf.value)
    assert taskstate.load(repo, tid)["temp_envs"][0]["ref"].lower() == str(d).lower()
    assert cleanup.clean_task(repo, tid)[0].startswith("✓") and not d.exists()


def test_windows_temp_root_is_the_users_own(monkeypatch):
    monkeypatch.setenv("USERPROFILE", "C:\\Somewhere\\Else")
    monkeypatch.setenv("HOME", "/somewhere/else")
    roots = [str(x).lower() for x in cleanup._system_temp_roots()]
    assert not any("windows" in r for r in roots) and not any("somewhere" in r for r in roots)


def test_unreadable_last_or_top_dir_refuses(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()

    def walk(top, followlinks=False, onerror=None):
        onerror(PermissionError(13, "denied", str(top)))
        return iter(())
    monkeypatch.setattr(cleanup.os, "walk", walk)
    assert "no se pueden leer" in cleanup._has_git(d)


def test_malformed_entries_never_stop_the_save(repo, monkeypatch):
    tid = _task(repo)
    st = taskstate.load(repo, tid)
    st["temp_envs"] = [{"ref": "x"}, {"kind": "process", "ref": 12}, {"kind": "dir", "ref": "C:/nope-gone"}]
    taskstate.save(repo, st)
    lines = cleanup.clean_task(repo, tid)
    assert len(lines) == 3 and lines[0].startswith("✗")
    assert taskstate.load(repo, tid)["temp_envs"][0]["error"]
