"""V2.1 costs: ccusage wrapper, per-task attribution, workers, OTel install, panel KPIs."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import os
import sys
from pathlib import Path

import pytest

from agentic_dev import claude_setup, claude_worker, costs, panel

# shapes of `ccusage claude daily|session --json` (20.1.2), trimmed
DAILY = {"daily": [{"date": "2026-12-13", "totalCost": 12.5,
                    "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 12.0},
                                        {"modelName": "claude-haiku-5-5", "cost": 0.5}]}],
         "totals": {"totalCost": 12.5}}
SESSIONS = {"sessions": [{"sessionId": "s-task", "totalCost": 3.0, "modelsUsed": ["claude-opus-5-5"],
                          "lastActivity": "2026-12-13T10:00:00Z", "projectPath": "C--repo", "totalTokens": 10},
                         {"sessionId": "s-worker", "totalCost": 1.0, "modelsUsed": ["claude-opus-5-5"]},
                         {"sessionId": "s-other", "totalCost": 9.0, "modelsUsed": ["claude-opus-5-5"]}],
            "totals": {"totalCost": 13.0}}


def _fake_ccusage(tmp_path: Path, monkeypatch) -> Path:
    """A real subprocess standing in for `npx ccusage`: records argv + CLAUDE_CONFIG_DIR, prints canned JSON."""
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "fake_ccusage.py"
    script.write_text(
        "import sys, os, json\n"
        f"open({str(log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'dirs': os.environ.get('CLAUDE_CONFIG_DIR')}}) + '\\n')\n"
        f"print(json.dumps({DAILY!r} if 'daily' in sys.argv else {SESSIONS!r}))\n", encoding="utf-8")
    monkeypatch.setattr(costs, "_npx", lambda arg="": [sys.executable, str(script)])
    return log


def _profile(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    (d / "projects" / "C--repo").mkdir(parents=True)
    return d


def test_ccusage_runs_pinned_offline_over_all_profiles(tmp_path, monkeypatch):
    log = _fake_ccusage(tmp_path, monkeypatch)
    a, b = _profile(tmp_path, ".claude"), _profile(tmp_path, ".claude-otros")
    out = costs.ccusage("daily", since="2026-12-10", dirs=[a, b])
    assert out["totals"]["totalCost"] == 12.5
    call = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert call["argv"][:6] == ["-y", f"ccusage@{costs.CCUSAGE_PIN}", "claude", "daily", "--json", "--offline"]
    assert call["argv"][-2:] == ["--since", "20261210"] and call["dirs"] == f"{a},{b}"


def test_ccusage_errors_are_reported(tmp_path, monkeypatch):
    script = tmp_path / "bad.py"
    script.write_text("import sys; print('boom', file=sys.stderr); sys.exit(3)\n", encoding="utf-8")
    monkeypatch.setattr(costs, "_npx", lambda arg="": [sys.executable, str(script)])
    assert costs.ccusage("daily", dirs=[tmp_path])["error"] == "ccusage exit 3: boom"
    script.write_text("import sys, json; print(json.dumps({'daily': []})); sys.exit(1)\n", encoding="utf-8")
    assert "exit 1" in costs.ccusage("daily", dirs=[tmp_path])["error"]  # valid JSON but failed run: not trusted
    script.write_text("print('[]')\n", encoding="utf-8")
    assert "error" in costs.ccusage("daily", dirs=[tmp_path])  # not an object
    monkeypatch.setattr(costs, "_npx", lambda arg="": [])
    assert "npx" in costs.ccusage("daily", dirs=[tmp_path])["error"]
    assert "sin perfiles" in costs.ccusage("daily", dirs=[])["error"]


def test_profiles_discovered_from_home(tmp_path, monkeypatch):
    for var in ("CLAUDE_CONFIG_DIR", "AGENTIC_DEV_CLAUDE_CONFIG_DIR", "AGENTIC_DEV_COSTS_DIRS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(costs.Path, "home", lambda: tmp_path)
    a, b = _profile(tmp_path, ".claude"), _profile(tmp_path, ".claude-otros")
    (tmp_path / ".claude-empty").mkdir()  # no transcripts: not a profile
    assert costs.claude_config_dirs() == [a, b]
    # inside Claude Code every child inherits CLAUDE_CONFIG_DIR: it adds a profile, never narrows to it
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(b))
    workers = _profile(tmp_path / "elsewhere", "workers-profile")
    monkeypatch.setenv("AGENTIC_DEV_CLAUDE_CONFIG_DIR", str(workers))
    assert costs.claude_config_dirs() == sorted([a, b, workers])
    monkeypatch.setenv("AGENTIC_DEV_COSTS_DIRS", str(a))  # explicit, exclusive narrowing
    assert costs.claude_config_dirs() == [a]


def _workers(tmp_path: Path, monkeypatch) -> Path:
    log = tmp_path / "workers.jsonl"
    rows = [{"at": "2026-12-01T10:00:00-06:00", "task": "TASK-004", "label": "review", "cost_usd": 0.5, "session_id": "s-worker"},
            {"at": "2026-12-13T10:00:00-06:00", "task": "TASK-004", "label": "security", "cost_usd": 0.25},
            {"at": "2026-12-13T11:00:00-06:00", "task": "TASK-009", "label": "review", "cost_usd": 2.0},
            {"at": "2026-12-13T12:00:00-06:00", "label": "worker", "cost_usd": None}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    monkeypatch.setattr(costs, "STATE_DIR", tmp_path)
    return log


def test_worker_costs_by_task_label_and_window(tmp_path, monkeypatch):
    _workers(tmp_path, monkeypatch)
    w = costs.worker_costs("TASK-004")
    assert w == {"runs": 2, "cost_usd": 0.75, "by_label": {"review": 0.5, "security": 0.25}}
    assert costs.worker_costs(since="2026-12-13")["runs"] == 3
    assert costs.worker_costs()["cost_usd"] == 2.75


def _tool_use(cmd: str, cwd: str = "C:/x/home") -> str:
    return json.dumps({"type": "assistant", "cwd": cwd, "sessionId": "x", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}) + "\n"


def _tool_result(text: str) -> str:
    return json.dumps({"type": "user", "cwd": "C:/x/repo", "message": {"role": "user", "content": [
        {"type": "tool_result", "content": text}]}}) + "\n"


def test_task_report_attributes_sessions_by_tool_calls_without_double_counting_workers(tmp_path, monkeypatch):
    _workers(tmp_path, monkeypatch)
    log = _fake_ccusage(tmp_path, monkeypatch)
    prof = _profile(tmp_path, ".claude")
    tdir = tmp_path / "repo" / ".agent" / "artifacts" / "TASK-004-2026-12-13-calidad"
    tdir.mkdir(parents=True)
    repo = str(tmp_path / "repo")
    proj = prof / "projects" / "C--repo"
    (proj / "s-task.jsonl").write_text(_tool_use("agentic-dev task advance TASK-004", cwd=repo), encoding="utf-8")
    (proj / "s-worker.jsonl").write_text(_tool_use("agentic-dev task fail TASK-004", cwd=repo), encoding="utf-8")
    # only listed the folder (tool result), another repo, a repo name that merely contains ours, TASK-0040: none counts
    (proj / "s-listing.jsonl").write_text(_tool_use("ls .agent/artifacts", cwd=repo)
                                          + _tool_result("TASK-004-2026-12-13-calidad"), encoding="utf-8")
    (proj / "s-otherrepo.jsonl").write_text(_tool_use("agentic-dev task advance TASK-004", cwd=repo + "x"), encoding="utf-8")
    (proj / "s-substr.jsonl").write_text(_tool_use("cd C:/x/myrepo && agentic-dev task advance TASK-004"), encoding="utf-8")
    # the repo name as a bare word (a CLI named like the repo) run from another repo doesn't count either
    (proj / "s-word.jsonl").write_text(_tool_use("cd C:/x/other && repo task advance TASK-004\nrepo done"), encoding="utf-8")
    (proj / "s-0040.jsonl").write_text(_tool_use("agentic-dev task advance TASK-0040", cwd=repo), encoding="utf-8")
    sub = proj / "s-other" / "subagents"  # a subagent of s-other worked the task from home, naming the repo path
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(_tool_use("cd C:\\x\\repo && git diff # TASK-004"), encoding="utf-8")
    old = proj / "s-old.jsonl"
    old.write_text(_tool_use("agentic-dev task advance TASK-004", cwd=repo), encoding="utf-8")
    t0 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp()
    os.utime(old, (t0, t0))
    rep = costs.task_report("TASK-004", tdir, "2026-12-13T08:00:00-06:00", dirs=[prof])
    assert sorted(s["session"] for s in rep["sessions"]) == ["s-other", "s-task"]  # worker session only under workers
    assert rep["sessions_cost_usd"] == 12.0 and rep["workers"]["cost_usd"] == 0.75
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["argv"][-1] == "20261213"
    md = costs.task_markdown(rep)
    assert "$12.00" in md and "$0.75" in md and "cota superior" in md and "2026-12-13" in md


def test_summary_writes_cache_and_markdown(tmp_path, monkeypatch):
    _workers(tmp_path, monkeypatch)
    _fake_ccusage(tmp_path, monkeypatch)
    monkeypatch.setattr(costs, "CACHE", tmp_path / "costs-cache.json")
    s = costs.summary(days=3, dirs=[_profile(tmp_path, ".claude")])
    assert s["total_usd"] == 12.5 and s["daily"][0]["models"]["claude-haiku-5-5"] == 0.5
    assert [r["session"] for r in s["top_sessions"]] == ["s-other", "s-task", "s-worker"]
    assert s["top_sessions"][1]["last"] == "2026-12-13T10:00:00Z"
    assert json.loads((tmp_path / "costs-cache.json").read_text(encoding="utf-8"))["total_usd"] == 12.5
    md = costs.summary_markdown(s)
    assert "| 2026-12-13 | $12.50 |" in md and "de eso, **workers" in md


def test_worker_record_carries_task_id(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_worker, "build_command", lambda *a, **k: ["claude"])
    monkeypatch.setattr(claude_worker, "_run", lambda *a, **k: (0, json.dumps({"result": "ok", "total_cost_usd": 0.2}), ""))
    monkeypatch.setattr(claude_worker, "STATE_DIR", tmp_path)
    monkeypatch.setattr(claude_worker, "WORKERS_LOG", tmp_path / "w.jsonl")
    td = tmp_path / "TASK-012-2026-12-13-x"
    td.mkdir()
    claude_worker.run_worker("x", tmp_path, task_dir=td, label="review")
    claude_worker.run_worker("y", tmp_path)
    rows = [json.loads(line) for line in (tmp_path / "w.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["task"] for r in rows] == ["TASK-012", None]


# ------------------------------------------------------------------ OpenTelemetry (install-claude --otel)
def test_otel_merge_set_idempotent_and_off():
    settings: dict = {"env": {"FOO": "1"}}
    assert claude_setup.merge_otel(settings, "http://localhost:4318/") == ["OTel → http://localhost:4318"]
    env = settings["env"]
    assert env["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1" and env["OTEL_METRICS_EXPORTER"] == "otlp"
    assert env["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf" and env["FOO"] == "1"
    assert claude_setup.merge_otel(settings, "http://localhost:4318") == []
    assert claude_setup.merge_otel(settings, "off") == ["OTel desactivado"]
    assert settings["env"] == {"FOO": "1"}
    assert claude_setup.merge_otel(settings, "off") == []


def test_otel_refuses_plain_http_to_a_remote_collector():
    with pytest.raises(ValueError, match="sin TLS"):
        claude_setup.otel_env("http://collector.example.com:4318")
    with pytest.raises(ValueError, match="sin TLS"):
        claude_setup.otel_env("http://127.evil.com:4318")  # a hostname, not the loopback range
    for ok in ("http://localhost:4318", "http://127.0.0.1:4318", "http://127.1.2.3:4318", "http://[::1]:4318",
               "https://otel.example.com"):
        assert claude_setup.otel_env(ok)["OTEL_EXPORTER_OTLP_ENDPOINT"] == ok


def test_ccusage_gets_a_minimal_env_and_runs_outside_the_repo(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(costs, "_npx", lambda arg: ["npx"])
    monkeypatch.setattr(costs, "STATE_DIR", tmp_path / "state")
    monkeypatch.setenv("YOUTRACK_TOKEN", "secret")
    monkeypatch.setenv("NPM_CONFIG_REGISTRY", "https://registry.npmjs.org/")

    def run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 1, b"", (str(costs.Path.home()) + "/x: boom").encode())
    monkeypatch.setattr(costs.subprocess, "run", run)
    err = costs.ccusage("daily", dirs=[tmp_path])["error"]
    assert "YOUTRACK_TOKEN" not in seen["env"] and "NPM_CONFIG_REGISTRY" in seen["env"]
    assert seen["cwd"] == tmp_path / "state" and "~/x: boom" in err and str(costs.Path.home()) not in err
    home = str(costs.Path.home())
    for spelling in (home.replace("\\", "/"), home.upper(), home.replace("\\", "\\\\")):
        assert costs._home_rx().sub("~", f"at {spelling}/x") == "at ~/x"


def test_huge_transcript_lines_are_skipped_without_losing_the_next_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(costs, "_MAX_LINE", 1000)
    repo = tmp_path / "repo"
    repo.mkdir()
    f = tmp_path / "s.jsonl"
    f.write_text("x" * 5000 + "TASK-004\n" + _tool_use("agentic-dev task advance TASK-004", cwd=str(repo)),
                 encoding="utf-8")
    assert costs._mentions_task(f, b"TASK-004", repo)
    f.write_text(_tool_use("agentic-dev task advance TASK-004 " + "y" * 5000, cwd=str(repo)), encoding="utf-8")
    assert not costs._mentions_task(f, b"TASK-004", repo)  # documented false negative, never a memory spike


def test_otel_never_overrides_manual_telemetry_or_bad_endpoints():
    manual = {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_METRICS_EXPORTER": "console"}}
    with pytest.raises(ValueError, match="a mano"):
        claude_setup.merge_otel(manual, "http://localhost:4318")
    assert claude_setup.merge_otel(manual, "off") == [] and manual["env"]["OTEL_METRICS_EXPORTER"] == "console"
    endpoint_only = {"env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "https://mine:4318"}}  # no enable flag, still manual
    with pytest.raises(ValueError, match="a mano"):
        claude_setup.merge_otel(endpoint_only, "http://localhost:4318")
    same = {"env": dict(claude_setup.otel_env("http://localhost:4318"))}  # identical, but typed by hand
    assert claude_setup.merge_otel(same, "http://localhost:4318") == [] and claude_setup.OTEL_MARK not in same["env"]
    assert claude_setup.merge_otel(same, "off") == [] and same["env"]["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1"
    partial = {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1"}}  # user's flag kept on `off`, only ours removed
    claude_setup.merge_otel(partial, "http://[::1]:4318")
    assert claude_setup.merge_otel(partial, "off") == ["OTel desactivado"]
    assert partial["env"] == {"CLAUDE_CODE_ENABLE_TELEMETRY": "1"}
    for bad in ("collector:4318", "http://x/;rm", "file:///etc/passwd", "http://x y", "http://x\n"):
        with pytest.raises(ValueError, match="inválido"):
            claude_setup.otel_env(bad)


def test_install_claude_otel_writes_user_settings(tmp_path, monkeypatch):
    prof = tmp_path / ".claude"
    prof.mkdir()
    (prof / "settings.json").write_text(json.dumps({"env": {"A": "b"}}), encoding="utf-8")
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "merge_settings", lambda s, p: [])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    monkeypatch.setattr(claude_setup, "FILES", {})
    lines = claude_setup.install(otel="https://otel.example.com/v1")
    env = json.loads((prof / "settings.json").read_text(encoding="utf-8"))["env"]
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "https://otel.example.com/v1" and env["A"] == "b"
    assert any("OTel" in line for line in lines)


def test_install_still_installs_hooks_when_otel_is_refused(tmp_path, monkeypatch):
    prof = tmp_path / ".claude"
    prof.mkdir()
    (prof / "settings.json").write_text(json.dumps({"env": {"OTEL_METRICS_EXPORTER": "console"}}), encoding="utf-8")
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "merge_settings", lambda s, p: (s.setdefault("hooks", {"Stop": []}), ["hook Stop"])[1])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    monkeypatch.setattr(claude_setup, "FILES", {})
    lines = claude_setup.install(otel="http://localhost:4318")
    saved = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    assert "hooks" in saved and saved["env"] == {"OTEL_METRICS_EXPORTER": "console"}
    assert any("OTel no aplicado" in line for line in lines)


# ------------------------------------------------------------------ artifact build (CA4)
def _cli_task(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    td = root / ".agent" / "artifacts" / "TASK-001-2026-12-13-x"
    td.mkdir(parents=True)
    (td / "state.json").write_text(json.dumps({"id": "TASK-001", "created": "2026-12-13T08:00:00-06:00",
                                               "state": "ARTIFACT", "title": "x", "history": []}), encoding="utf-8")
    return root, td


def test_artifact_build_writes_costs_md(tmp_path, monkeypatch):
    from agentic_dev import cli
    root, td = _cli_task(tmp_path)
    seen = {}
    monkeypatch.setattr(costs, "task_report", lambda tid, d, created, timeout=300: seen.update(timeout=timeout) or {
        "generated": "g", "task": tid, "since": "2026-12-13", "sessions": [], "sessions_cost_usd": 0.0,
        "workers": {"runs": 1, "cost_usd": 0.5, "by_label": {"review": 0.5}}})
    cli._task_costs(root, "TASK-001")
    assert "$0.50" in (td / "costs.md").read_text(encoding="utf-8") and seen["timeout"] == 60


def test_artifact_build_costs_never_block_and_can_be_disabled(tmp_path, monkeypatch, capsys):
    from agentic_dev import cli
    root, td = _cli_task(tmp_path)
    monkeypatch.setattr(costs, "task_report", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("npx roto")))
    cli._task_costs(root, "TASK-001")  # no exception
    assert "npx roto" in capsys.readouterr().out and not (td / "costs.md").exists()
    (root / ".agent" / "config.json").write_text(json.dumps({"costs": {"auto": False}}), encoding="utf-8")
    monkeypatch.setattr(costs, "task_report", lambda *a, **k: pytest.fail("costs.auto=false must not run ccusage"))
    cli._task_costs(root, "TASK-001")


# ------------------------------------------------------------------ panel
def test_panel_shows_total_worker_cost_and_cached_claude_cost(tmp_path, monkeypatch):
    log = tmp_path / "workers.jsonl"
    log.write_text("\n".join(json.dumps({"cost_usd": 1.0, "label": "w"}) for _ in range(50)) + "\n", encoding="utf-8")
    monkeypatch.setattr(panel, "STATE_DIR", tmp_path)
    monkeypatch.setattr(costs, "CACHE", tmp_path / "costs-cache.json")
    data = {"tasks": [], "workers": [], "workers_total": costs.worker_costs(workers_log=log), "audit": [],
            "improvements": [], "generated": "x", "claude_costs": {"days": 7, "total_usd": 42.0, "generated": "2026-12-13T10:00"}}
    html = panel.render_main(data)
    assert "$50.00" in html  # every run, not only the last 40 listed
    assert "Claude Code 7d (al 2026-12-13)" in html and "$42.00" in html
