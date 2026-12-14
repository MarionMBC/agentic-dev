"""Isolated workers (`agentic-dev claude --isolation docker|wsl`): command plans, credentials, cleanup."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from agentic_dev import claude_worker, cli, isolation


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(claude_worker, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(isolation, "which", lambda name: name)
    return tmp_path / "state"


def _profile(tmp_path: Path, creds: bool = True) -> Path:
    prof = tmp_path / "profile"
    prof.mkdir()
    if creds:
        (prof / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "x"}}', encoding="utf-8")
    return prof


# ------------------------------------------------------------------ mode
def test_resolve_mode_flag_env_config_default():
    assert isolation.resolve_mode(None, {}, {}) == "none"
    assert isolation.resolve_mode(None, {"isolation": "docker"}, {}) == "docker"
    assert isolation.resolve_mode(None, {"isolation": "docker"}, {"AGENTIC_DEV_WORKER_ISOLATION": "wsl"}) == "wsl"
    assert isolation.resolve_mode("none", {"isolation": "docker"}, {}) == "none"
    with pytest.raises(isolation.IsolationError):
        isolation.resolve_mode("vm", {}, {})


# ------------------------------------------------------------------ docker
def test_docker_plan_mounts_only_repo_creds_copy_and_framework(tmp_path, state):
    prof, repo = _profile(tmp_path), tmp_path / "repo"
    repo.mkdir()
    pl = isolation.docker_plan(["-p", "--model", "m"], repo, prof, 300, environ={"PATH": "x", "GH_TOKEN": "secret"})
    argv = pl.argv
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert mounts[0] == f"{repo}:/work" and mounts[2].endswith(":/opt/agentic-dev:ro") and len(mounts) == 3
    cfg = Path(mounts[1].rsplit(":", 1)[0])
    assert cfg.parent == state / "isolation" and (cfg / ".credentials.json").is_file()
    settings = json.loads((cfg / "worker-settings.json").read_text(encoding="utf-8"))
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert hook == "PYTHONPATH='/opt/agentic-dev' python3 -m agentic_dev claude-hook"
    for flag in ("--cap-drop", "--security-opt", "--pids-limit", "--memory", "--init", "--tmpfs"):
        assert flag in argv
    tail = argv[argv.index(isolation.WORKER_IMAGE):]
    assert tail[:6] == [isolation.WORKER_IMAGE, "timeout", "-k", "30", "300", "claude"]
    assert tail[-3:] == ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']  # no account connectors
    assert "secret" not in " ".join(argv) and "GH_TOKEN" not in " ".join(argv)
    pl.cleanup()
    assert not cfg.exists()


def test_docker_plan_passes_tokens_by_name_and_skips_the_creds_copy(tmp_path, state):
    prof, repo = _profile(tmp_path, creds=False), tmp_path / "repo"
    repo.mkdir()
    env = {"CLAUDE_CODE_OAUTH_TOKEN": "tok-value", "PATH": "x"}
    pl = isolation.docker_plan(["-p"], repo, prof, 60, environ=env)
    assert "CLAUDE_CODE_OAUTH_TOKEN" in pl.argv and "tok-value" not in " ".join(pl.argv)
    assert pl.env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok-value"
    cfg = Path([pl.argv[i + 1] for i, a in enumerate(pl.argv) if a == "-v"][1].rsplit(":", 1)[0])
    assert not (cfg / ".credentials.json").exists()
    pl.cleanup()


def test_docker_plan_without_credentials_fails_clearly(tmp_path, state):
    with pytest.raises(isolation.IsolationError, match="sin credenciales"):
        isolation.docker_plan(["-p"], tmp_path, _profile(tmp_path, creds=False), 60, environ={})


def test_docker_timeout_kills_the_container(tmp_path, state, monkeypatch):
    calls = []
    monkeypatch.setattr(isolation.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    pl = isolation.docker_plan(["-p"], tmp_path, _profile(tmp_path), 60, environ={})
    pl.on_timeout()
    name = pl.argv[pl.argv.index("--name") + 1]
    assert calls == [["docker", "kill", name]]
    pl.cleanup()


def test_stale_config_dirs_are_pruned(tmp_path, state):
    old = state / "isolation" / "old"
    old.mkdir(parents=True)
    (old / ".credentials.json").write_text("x", encoding="utf-8")
    t = time.time() - 7 * 3600
    os.utime(old, (t, t))
    fresh = state / "isolation" / "fresh"
    fresh.mkdir()
    pl = isolation.docker_plan(["-p"], tmp_path, _profile(tmp_path), 60, environ={})
    assert not old.exists() and fresh.exists()
    pl.cleanup()


def test_ensure_image_builds_once(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[1])
        return subprocess.CompletedProcess(cmd, 1 if cmd[1] == "image" else 0, "", "")
    monkeypatch.setattr(isolation, "which", lambda name: "docker")
    monkeypatch.setattr(isolation.subprocess, "run", run)
    isolation.ensure_image()
    assert calls == ["image", "build"]


# ------------------------------------------------------------------ wsl
def test_wsl_path():
    assert isolation.wsl_path(Path("C:\\Users\\Mario\\repo")) == "/mnt/c/Users/Mario/repo"
    assert isolation.wsl_path(Path("D:/x y/z")) == "/mnt/d/x y/z"
    with pytest.raises(isolation.IsolationError):
        isolation.wsl_path(Path("/home/x"))


def test_wsl_plan_validates_the_distro(tmp_path, state, monkeypatch):
    monkeypatch.setattr(isolation, "wsl_distros", lambda: ["docker-desktop", "Ubuntu-24.04"])
    with pytest.raises(isolation.IsolationError, match="falta la distro"):
        isolation.wsl_plan(["-p"], tmp_path, 60, None, environ={})
    with pytest.raises(isolation.IsolationError, match="Docker Desktop"):
        isolation.wsl_plan(["-p"], tmp_path, 60, "docker-desktop", environ={})
    with pytest.raises(isolation.IsolationError, match="no instalada"):
        isolation.wsl_plan(["-p"], tmp_path, 60, "Debian", environ={})


@pytest.mark.skipif(os.name != "nt", reason="rutas Windows → /mnt")
def test_wsl_plan_runs_claude_in_the_distro_with_forwarded_tokens(tmp_path, state, monkeypatch):
    monkeypatch.setattr(isolation, "wsl_distros", lambda: ["Ubuntu-24.04"])
    env = {"ANTHROPIC_API_KEY": "k", "CLAUDE_CONFIG_DIR": "C:/x", "WSLENV": "FOO"}
    pl = isolation.wsl_plan(["-p", "--model", "m"], tmp_path, 120, "Ubuntu-24.04", environ=env)
    assert pl.argv[1:7] == ["-d", "Ubuntu-24.04", "--cd", str(tmp_path), "--exec", "env"]
    assert pl.argv[pl.argv.index("timeout"):pl.argv.index("timeout") + 5] == ["timeout", "-k", "30", "120", "claude"]
    assert pl.argv[-2] == "--settings" and pl.argv[-1].startswith("/mnt/")
    assert pl.env["WSLENV"] == "FOO:ANTHROPIC_API_KEY" and "CLAUDE_CONFIG_DIR" not in pl.env
    assert "k" not in pl.argv


# ------------------------------------------------------------------ worker / CLI
def test_run_worker_isolated_uses_the_plan_and_always_cleans_up(tmp_path, state, monkeypatch):
    seen = {}

    def fake_plan(mode, args, cwd, profile, timeout, distro):
        seen.update(mode=mode, args=args, timeout=timeout, distro=distro)
        return isolation.Plan(["sandbox", *args], {"E": "1"}, cwd, cleanup=lambda: seen.update(cleaned=True),
                              on_timeout=lambda: None)

    def fake_run(cmd, cwd, env, prompt, timeout, on_timeout=None):
        seen.update(cmd=cmd, host_timeout=timeout, on_timeout=on_timeout, prompt=prompt)
        return 0, json.dumps({"result": "ok", "total_cost_usd": 0.01, "num_turns": 2}), ""
    monkeypatch.setattr(isolation, "plan", fake_plan)
    monkeypatch.setattr(claude_worker, "_run", fake_run)
    monkeypatch.setattr(claude_worker, "WORKERS_LOG", state / "workers.jsonl")
    rec = claude_worker.run_worker("haz X", tmp_path, model="haiku", timeout=100, isolation="docker", wsl_distro="U")
    assert seen["mode"] == "docker" and seen["cleaned"] and seen["host_timeout"] == 190 and seen["prompt"] == "haz X"
    assert seen["cmd"][0] == "sandbox" and "--settings" not in seen["args"] and "haz X" not in seen["cmd"]
    assert rec["isolation"] == "docker" and rec["result"] == "ok"


def test_run_worker_isolation_error_is_a_worker_error(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise isolation.IsolationError("docker no está en el PATH")
    monkeypatch.setattr(isolation, "plan", boom)
    with pytest.raises(claude_worker.WorkerError, match="docker"):
        claude_worker.run_worker("x", tmp_path, isolation="docker")


def test_host_timeout_stops_the_sandbox_before_the_client(monkeypatch):
    order = []

    class P:
        pid = 1

        def communicate(self, input=None, timeout=None):
            if input is not None:
                raise subprocess.TimeoutExpired("x", timeout)
            return "", ""
    monkeypatch.setattr(claude_worker.subprocess, "Popen", lambda *a, **k: P())
    monkeypatch.setattr(claude_worker, "kill_tree", lambda pid: order.append("kill_tree"))
    code, _, err = claude_worker._run(["x"], Path("."), {}, "p", 1, on_timeout=lambda: order.append("sandbox"))
    assert code == 124 and order == ["sandbox", "kill_tree"]


def test_cli_isolation_flag_reaches_the_worker(tmp_path, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli, "find_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_panel_refresh", lambda root=None: None)

    def fake(prompt, cwd, **kw):
        seen.update(kw)
        return {"result": "ok", "label": "w", "model": "m", "exit_code": 0, "seconds": 1, "turns": 1,
                "is_error": False, "isolation": kw["isolation"]}
    monkeypatch.setattr(claude_worker, "run_worker", fake)
    assert cli.main(["claude", "hola", "--isolation", "docker"]) == 0
    assert seen["isolation"] == "docker" and "aislado en docker" in capsys.readouterr().out
    monkeypatch.setenv("AGENTIC_DEV_WORKER_ISOLATION", "bogus")
    assert cli.main(["claude", "hola"]) == 1


# ------------------------------------------------------------------ guard: the credentials copy is a secret
@pytest.mark.parametrize("inp", [
    {"tool_name": "Read", "tool_input": {"file_path": "/home/node/.claude/.credentials.json"}},
    {"tool_name": "Read", "tool_input": {"file_path": "C:\\Users\\x\\.claude-otros\\.credentials.json"}},
    {"tool_name": "Bash", "tool_input": {"command": "cat ~/.claude/.credentials.json"}},
    {"tool_name": "Bash", "tool_input": {"command": "head -c 50 /home/node/.claude/.credentials.json"}},
])
def test_worker_hook_blocks_reading_claude_credentials(inp, capsys):
    assert claude_worker.hook_main(json.dumps(inp)) == 2


def test_worker_hook_still_allows_ordinary_json(capsys):
    for path in ("/work/package.json", "/work/my-credentials.json.example", "/work/docs/credentials.md"):
        assert claude_worker.hook_main(json.dumps({"tool_name": "Read", "tool_input": {"file_path": path}})) == 0
