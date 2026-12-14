"""V2.1 costs: ccusage wrapper, per-task attribution, workers, OTel install, panel KPIs."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import pytest

from agentic_dev import claude_setup, claude_worker, costs, panel

DAILY = {"daily": [{"period": "2026-12-13", "totalCost": 12.5,
                    "modelBreakdowns": [{"modelName": "claude-opus-5-5", "cost": 12.0},
                                        {"modelName": "claude-haiku-5-5", "cost": 0.5}]}],
         "totals": {"totalCost": 12.5}}
SESSIONS = {"session": [{"period": "s-task", "totalCost": 3.0, "modelsUsed": ["claude-opus-5-5"],
                         "metadata": {"lastActivity": "2026-12-13T10:00:00Z"}, "totalTokens": 10},
                        {"period": "s-worker", "totalCost": 1.0, "modelsUsed": ["claude-opus-5-5"]},
                        {"period": "s-other", "totalCost": 9.0, "modelsUsed": ["claude-opus-5-5"]}],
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
    assert call["argv"][:5] == ["-y", f"ccusage@{costs.CCUSAGE_PIN}", "daily", "--json", "--offline"]
    assert call["argv"][-2:] == ["--since", "20261210"] and call["dirs"] == f"{a},{b}"


def test_ccusage_errors_are_reported(tmp_path, monkeypatch):
    script = tmp_path / "bad.py"
    script.write_text("import sys; print('boom', file=sys.stderr); sys.exit(3)\n", encoding="utf-8")
    monkeypatch.setattr(costs, "_npx", lambda arg="": [sys.executable, str(script)])
    assert costs.ccusage("daily", dirs=[tmp_path])["error"] == "ccusage exit 3: boom"
    monkeypatch.setattr(costs, "_npx", lambda arg="": [])
    assert "npx" in costs.ccusage("daily", dirs=[tmp_path])["error"]
    assert "sin perfiles" in costs.ccusage("daily", dirs=[])["error"]


def test_profiles_discovered_from_home(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(costs.Path, "home", lambda: tmp_path)
    a, b = _profile(tmp_path, ".claude"), _profile(tmp_path, ".claude-otros")
    (tmp_path / ".claude-empty").mkdir()  # no transcripts: not a profile
    assert costs.claude_config_dirs() == [a, b]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", f"{a}, {b}")
    assert costs.claude_config_dirs() == [a, b]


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


def test_task_report_attributes_sessions_by_task_folder_without_double_counting_workers(tmp_path, monkeypatch):
    _workers(tmp_path, monkeypatch)
    _fake_ccusage(tmp_path, monkeypatch)
    prof = _profile(tmp_path, ".claude")
    tdir = tmp_path / "repo" / ".agent" / "artifacts" / "TASK-004-2026-12-13-calidad"
    tdir.mkdir(parents=True)
    proj = prof / "projects" / "C--repo"
    (proj / "s-task.jsonl").write_text('{"x": "editando .agent/artifacts/TASK-004-2026-12-13-calidad/spec.md"}\n', encoding="utf-8")
    (proj / "s-worker.jsonl").write_text('{"x": "TASK-004-2026-12-13-calidad"}\n', encoding="utf-8")
    (proj / "s-other.jsonl").write_text('{"x": "TASK-004-otra-tarea"}\n', encoding="utf-8")
    old = proj / "s-old.jsonl"
    old.write_text('{"x": "TASK-004-2026-12-13-calidad"}\n', encoding="utf-8")
    t0 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp()
    os.utime(old, (t0, t0))
    rep = costs.task_report("TASK-004", tdir, "2026-12-13T08:00:00-06:00", dirs=[prof])
    assert [s["session"] for s in rep["sessions"]] == ["s-task"]  # worker session counted once, under workers
    assert rep["sessions_cost_usd"] == 3.0 and rep["workers"]["cost_usd"] == 0.75
    md = costs.task_markdown(rep)
    assert "$3.00" in md and "$0.75" in md and "cota superior" in md


def test_summary_writes_cache_and_markdown(tmp_path, monkeypatch):
    _workers(tmp_path, monkeypatch)
    _fake_ccusage(tmp_path, monkeypatch)
    monkeypatch.setattr(costs, "CACHE", tmp_path / "costs-cache.json")
    s = costs.summary(days=3, dirs=[_profile(tmp_path, ".claude")])
    assert s["total_usd"] == 12.5 and s["daily"][0]["models"]["claude-haiku-5-5"] == 0.5
    assert [r["session"] for r in s["top_sessions"]] == ["s-other", "s-task", "s-worker"]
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


def test_otel_never_overrides_manual_telemetry_or_bad_endpoints():
    manual = {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_METRICS_EXPORTER": "console"}}
    with pytest.raises(ValueError, match="a mano"):
        claude_setup.merge_otel(manual, "http://collector:4318")
    assert claude_setup.merge_otel(manual, "off") == [] and manual["env"]["OTEL_METRICS_EXPORTER"] == "console"
    for bad in ("collector:4318", "http://x/;rm", "file:///etc/passwd", "http://x y"):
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


# ------------------------------------------------------------------ panel
def test_panel_shows_total_worker_cost_and_cached_claude_cost(tmp_path, monkeypatch):
    log = tmp_path / "workers.jsonl"
    log.write_text("\n".join(json.dumps({"cost_usd": 1.0, "label": "w"}) for _ in range(50)) + "\n", encoding="utf-8")
    monkeypatch.setattr(panel, "STATE_DIR", tmp_path)
    monkeypatch.setattr(costs, "CACHE", tmp_path / "costs-cache.json")
    data = {"tasks": [], "workers": [], "workers_total": costs.worker_costs(workers_log=log), "audit": [],
            "improvements": [], "generated": "x", "claude_costs": {"days": 7, "total_usd": 42.0}}
    html = panel.render_main(data)
    assert "$50.00" in html  # every run, not only the last 40 listed
    assert "Claude Code 7d" in html and "$42.00" in html
