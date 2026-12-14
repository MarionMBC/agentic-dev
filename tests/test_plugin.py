"""Claude Code plugin packaging (claude/), plugin-aware install-claude, --mcp, `where` and the autonomy hook."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_dev import __version__, cc_hooks, claude_setup, cli

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "claude"


# ------------------------------------------------------------------ manifest / marketplace
def test_manifest_and_marketplace_point_at_the_plugin():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == claude_setup.PLUGIN_NAME and manifest["version"] == __version__
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    entry = next(p for p in market["plugins"] if p["name"] == claude_setup.PLUGIN_NAME)
    assert (ROOT / entry["source"]).resolve() == PLUGIN.resolve()
    assert not (PLUGIN / "bin").exists()  # claude.ai refuses plugins that ship bin/


def test_plugin_hooks_cover_the_settings_hooks_and_autonomy_never_blocks():
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"PreToolUse", "Stop", "UserPromptSubmit"}
    cmds = {ev: [h["command"] for g in groups for h in g["hooks"]] for ev, groups in hooks.items()}
    assert cmds["PreToolUse"] == ["agentic-dev cc-hook pretool"] and cmds["Stop"] == ["agentic-dev cc-hook stop"]
    # exit 2 from a UserPromptSubmit hook drops the user's prompt: an old CLI (argparse error = 2) must not do that
    (auto,) = cmds["UserPromptSubmit"]
    assert "${CLAUDE_PLUGIN_ROOT}/hooks/agentic-autonomy.py" in auto and auto.endswith("|| true")


@pytest.mark.skipif(not shutil.which("claude"), reason="claude CLI no instalado")
def test_claude_plugin_validate_passes():
    for target in (PLUGIN, ROOT):
        r = subprocess.run([shutil.which("claude"), "plugin", "validate", str(target)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr


# ------------------------------------------------------------------ where
def test_where_prints_framework_root_and_role_skills(capsys):
    assert cli.main(["where"]) == 0
    assert Path(capsys.readouterr().out.strip()) == ROOT
    assert cli.main(["where", "--skill", "reviewer"]) == 0
    assert capsys.readouterr().out.strip().endswith("hermes/skills/agentic-dev/agentic-reviewer/SKILL.md")
    for bad in ("../../etc", "nope"):
        assert cli.main(["where", "--skill", bad]) == 1
        capsys.readouterr()


# ------------------------------------------------------------------ cc-hook autonomy
def test_autonomy_hook_runs_script_with_this_interpreter(tmp_path, capsys):
    script = tmp_path / "auto.py"
    script.write_text("import os, sys\nprint(sys.stdin.read().upper(), os.environ['AGENTIC_DEV_ROOT'])\n",
                      encoding="utf-8")
    assert cc_hooks.main("autonomy", "hola", str(script)) == 0
    out = capsys.readouterr().out
    assert "HOLA" in out and str(ROOT) in out
    assert cc_hooks.main("autonomy", "x", str(tmp_path / "missing.py")) == 0
    boom = tmp_path / "boom.py"
    boom.write_text("raise SystemExit(2)\n", encoding="utf-8")
    assert cc_hooks.main("autonomy", "x", str(boom)) == 0  # never blocks the prompt


def test_shipped_autonomy_script_finds_the_framework_without_personal_paths(tmp_path):
    env = {**os.environ, "AGENTIC_DEV_ROOT": str(ROOT)}
    payload = json.dumps({"prompt": "hola", "session_id": "t", "cwd": str(tmp_path)})
    r = subprocess.run([sys.executable, "-I", str(PLUGIN / "hooks" / "agentic-autonomy.py")], input=payload,
                       capture_output=True, text=True, encoding="utf-8", timeout=30, env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr


# ------------------------------------------------------------------ install-claude with the plugin enabled
def _profile(tmp_path: Path, settings: dict) -> Path:
    prof = tmp_path / ".claude"
    prof.mkdir()
    (prof / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return prof


def test_plugin_enabled_matches_any_marketplace():
    assert claude_setup.plugin_enabled({"enabledPlugins": {"agentic-dev@agentic-dev": True}})
    assert claude_setup.plugin_enabled({"enabledPlugins": {"agentic-dev@inline": True}})
    assert not claude_setup.plugin_enabled({"enabledPlugins": {"agentic-dev@x": False, "agentic-devx@y": True}})
    assert not claude_setup.plugin_enabled({})


def test_install_skips_commands_and_hooks_when_the_plugin_is_enabled(tmp_path, monkeypatch):
    prof = _profile(tmp_path, {"enabledPlugins": {"agentic-dev@agentic-dev": True}})
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    claude_setup.install()
    saved = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    assert "hooks" not in saved and not (prof / "commands").exists() and not (prof / "agents").exists()


def test_install_without_plugin_still_installs_everything(tmp_path, monkeypatch):
    prof = _profile(tmp_path, {})
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    claude_setup.install()
    saved = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    assert "hooks" in saved and (prof / "commands" / "agentic-dev.md").is_file()


# ------------------------------------------------------------------ --mcp
class _FakeClaude:
    def __init__(self, existing: set[str], add_code: int = 0):
        self.existing, self.add_code, self.calls = existing, add_code, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw.get("env", {}).get("CLAUDE_CONFIG_DIR")))
        if cmd[1:3] == ["mcp", "get"]:
            return subprocess.CompletedProcess(cmd, 0 if cmd[3] in self.existing else 1, "", "")
        return subprocess.CompletedProcess(cmd, self.add_code, "", "boom" if self.add_code else "")


def test_install_mcp_adds_pinned_servers_per_profile_and_never_replaces(tmp_path, monkeypatch):
    home = tmp_path / "home"
    default, other = home / ".claude", home / ".claude-otros"
    default.mkdir(parents=True)
    other.mkdir()
    monkeypatch.setattr(claude_setup.Path, "home", lambda: home)
    monkeypatch.setattr(claude_setup, "profiles", lambda: [default, other])
    monkeypatch.setattr(claude_setup, "which", lambda name: "claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))  # inherited from the running session
    fake = _FakeClaude(existing={"context7"})
    monkeypatch.setattr(claude_setup.subprocess, "run", fake)
    lines = claude_setup.install_mcp(["playwright", "context7"])
    adds = [(c, d) for c, d in fake.calls if c[1:3] == ["mcp", "add"]]
    assert len(adds) == 2 and all("context7" not in c for c, _ in adds)  # existing one never touched
    assert [d for _, d in adds] == [None, str(other)]  # ~/.claude is the default profile: no CLAUDE_CONFIG_DIR
    cmd = adds[0][0]
    assert cmd[3:7] == ["--scope", "user", "playwright", "--"] and "@playwright/mcp@0.0.86" in cmd
    assert (cmd[7:9] == ["cmd", "/c"]) == (os.name == "nt")
    assert len(lines) == 2 and all("agregado" in x for x in lines)


def test_install_mcp_check_unknown_and_failures(tmp_path, monkeypatch):
    prof = tmp_path / ".claude-x"
    prof.mkdir()
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "which", lambda name: "claude")
    fake = _FakeClaude(existing=set(), add_code=1)
    monkeypatch.setattr(claude_setup.subprocess, "run", fake)
    assert claude_setup.install_mcp(["firebase"], check=True) == [f"{prof}: falta MCP firebase"]
    assert not [c for c, _ in fake.calls if c[1:3] == ["mcp", "add"]]
    assert "FALLÓ: boom" in claude_setup.install_mcp(["firebase"])[0]
    assert "desconocido" in claude_setup.install_mcp(["evil; rm"])[0]
    assert "desconocido" in claude_setup.install_mcp([])[0]
    monkeypatch.setattr(claude_setup, "which", lambda name: None)
    assert "no está en el PATH" in claude_setup.install_mcp(["firebase"])[0]
