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
_REAL_SAFE_EXE = claude_setup._safe_exe


@pytest.fixture(autouse=True)
def _cli_found(monkeypatch):
    """Fakes return bare names; the real `_safe_exe` (absolute, not in cwd) is tested on its own below."""
    monkeypatch.setattr(claude_setup, "_safe_exe", lambda p: bool(p))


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


def _installed(prof: Path, key: str = "agentic-dev@agentic-dev", scope: str = "user") -> None:
    (prof / "plugins").mkdir(parents=True, exist_ok=True)
    (prof / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {key: [{"scope": scope, "installPath": "x"}]}}), encoding="utf-8")


def test_plugin_state_needs_enabled_and_installed_for_the_user(tmp_path):
    on = {"enabledPlugins": {"agentic-dev@agentic-dev": True}}
    prof = tmp_path / "p"
    prof.mkdir()
    assert claude_setup.plugin_state({}, prof) == "off"
    assert claude_setup.plugin_state({"enabledPlugins": {"agentic-dev@x": False, "agentic-devx@y": True}}, prof) == "off"
    assert claude_setup.plugin_state(on, prof) == "broken"  # enabled, never installed (marketplace removed)
    _installed(prof, scope="project")
    assert claude_setup.plugin_state(on, prof) == "broken"
    _installed(prof)
    assert claude_setup.plugin_state(on, prof) == "active"


def _classic_profile(tmp_path: Path, monkeypatch, enabled: bool) -> Path:
    prof = _profile(tmp_path, {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}})
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    monkeypatch.setattr(claude_setup, "which", lambda name: f"/opt/bin/{name}")  # CLI on PATH (CI has none)
    claude_setup.install()  # classic install first, like the real profiles
    if enabled:
        s = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
        s["enabledPlugins"] = {"agentic-dev@agentic-dev": True}
        (prof / "settings.json").write_text(json.dumps(s), encoding="utf-8")
        _installed(prof)
    return prof


def test_enabling_the_plugin_retires_the_classic_install(tmp_path, monkeypatch):
    prof = _classic_profile(tmp_path, monkeypatch, enabled=True)
    check = claude_setup.install(check=True)
    assert any("duplicado con el plugin" in x for x in check) and any("pendiente" in x for x in check)
    assert (prof / "commands" / "agentic-dev.md").is_file()  # --check changes nothing
    claude_setup.install()
    saved = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    cmds = [h["command"] for g in saved.get("hooks", {}).get("Stop", []) for h in g["hooks"]]
    assert cmds == ["mine"] and set(saved["hooks"]) == {"Stop"} and saved["model"] == "opus"  # user's own kept
    assert not (prof / "commands" / "agentic-dev.md").exists()
    assert (prof / "commands" / "agentic-dev.md.pre-plugin.bak").is_file()  # moved aside, reversible
    assert claude_setup.install() == ["todo al día"]  # idempotent


def test_enabled_but_not_installed_plugin_keeps_the_classic_install(tmp_path, monkeypatch):
    prof = _classic_profile(tmp_path, monkeypatch, enabled=False)
    s = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    s["enabledPlugins"] = {"agentic-dev@agentic-dev": True}
    (prof / "settings.json").write_text(json.dumps(s), encoding="utf-8")
    lines = claude_setup.install()
    assert any("no instalado" in x for x in lines) and (prof / "commands" / "agentic-dev.md").is_file()
    assert "Stop" in json.loads((prof / "settings.json").read_text(encoding="utf-8"))["hooks"]


def test_install_without_plugin_still_installs_everything(tmp_path, monkeypatch):
    prof = _profile(tmp_path, {})
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "BIN_FILES", [])
    claude_setup.install()
    saved = json.loads((prof / "settings.json").read_text(encoding="utf-8"))
    assert "hooks" in saved and (prof / "commands" / "agentic-dev.md").is_file()


# ------------------------------------------------------------------ --mcp
class _FakeClaude:
    def __init__(self, existing: set[str], add_code: int = 0, scope: str = "User config (available in all your projects)"):
        self.existing, self.add_code, self.scope, self.calls = existing, add_code, scope, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw.get("env", {}).get("CLAUDE_CONFIG_DIR")))
        if cmd[1:3] == ["mcp", "get"]:
            found = cmd[3] in self.existing
            return subprocess.CompletedProcess(cmd, 0 if found else 1, f"{cmd[3]}:\n  Scope: {self.scope}\n" if found else "", "")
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
    assert (cmd[8] == "/c" and cmd[7].lower().endswith("system32\\cmd.exe")) if os.name == "nt" else cmd[7] == "npx"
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


def test_install_mcp_adds_user_scope_even_if_a_project_server_shares_the_name(tmp_path, monkeypatch):
    prof = tmp_path / ".claude-x"
    prof.mkdir()
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "which", lambda name: "claude")
    fake = _FakeClaude(existing={"context7"}, scope="Project config (shared via .mcp.json)")
    monkeypatch.setattr(claude_setup.subprocess, "run", fake)
    assert claude_setup.install_mcp(["context7"]) == [f"{prof}: MCP context7 agregado"]


def test_install_mcp_reports_a_hung_claude(tmp_path, monkeypatch):
    prof = tmp_path / ".claude-x"
    prof.mkdir()
    monkeypatch.setattr(claude_setup, "profiles", lambda: [prof])
    monkeypatch.setattr(claude_setup, "which", lambda name: "claude")

    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 120)
    monkeypatch.setattr(claude_setup.subprocess, "run", hang)
    assert "no respondió" in claude_setup.install_mcp(["playwright"])[0]


def test_cli_rejects_unknown_mcp_before_touching_profiles(monkeypatch, capsys):
    monkeypatch.setattr(claude_setup, "install", lambda **k: pytest.fail("must validate first"))
    assert cli.main(["install-claude", "--mcp", "playwright,nope"]) == 2
    assert "nope" in capsys.readouterr().out
    assert cli.main(["where", "--skill", ""]) == 1


def test_failed_settings_write_keeps_the_classic_files(tmp_path, monkeypatch):
    prof = _classic_profile(tmp_path, monkeypatch, enabled=True)

    def locked(path, settings):
        raise OSError("settings.json bloqueado")
    monkeypatch.setattr(claude_setup, "_write_settings", locked)
    with pytest.raises(OSError):
        claude_setup.install()
    assert (prof / "hooks" / "agentic-autonomy.py").is_file()  # the classic hook still has its script


def test_plugin_active_without_the_cli_on_path_keeps_the_guard(tmp_path, monkeypatch):
    prof = _classic_profile(tmp_path, monkeypatch, enabled=True)
    monkeypatch.setattr(claude_setup, "which", lambda name: None if name == "agentic-dev" else name)
    lines = claude_setup.install()
    assert any("no está en el PATH" in x for x in lines)
    hooks = json.loads((prof / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert any("cc-hook pretool" in h["command"] for g in hooks["PreToolUse"] for h in g["hooks"])
    assert (prof / "commands" / "agentic-dev.md").is_file()


def test_retiring_twice_never_overwrites_the_first_backup(tmp_path, monkeypatch):
    prof = _classic_profile(tmp_path, monkeypatch, enabled=True)
    claude_setup.install()
    first = (prof / "commands" / "agentic-dev.md.pre-plugin.bak").read_bytes()
    (prof / "commands" / "agentic-dev.md").write_text("copia nueva", encoding="utf-8")
    claude_setup.install()
    assert (prof / "commands" / "agentic-dev.md.pre-plugin.bak").read_bytes() == first
    assert len(list((prof / "commands").glob("agentic-dev.md.pre-plugin.*.bak"))) == 1


def test_install_mcp_refuses_a_claude_found_only_in_cwd(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_setup, "_safe_exe", _REAL_SAFE_EXE)
    monkeypatch.chdir(tmp_path)
    planted = tmp_path / "claude.cmd"
    planted.write_text("@echo pwned", encoding="utf-8")
    monkeypatch.setattr(claude_setup, "which", lambda name: str(planted))
    monkeypatch.setattr(claude_setup.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert "carpeta actual" in claude_setup.install_mcp(["playwright"])[0]


def test_malformed_settings_do_not_crash(tmp_path):
    assert claude_setup.plugin_state({"enabledPlugins": ["agentic-dev@x"]}, tmp_path) == "off"
    s = {"hooks": {"Stop": [{"hooks": ["raro", {"command": "agentic-dev cc-hook stop"}]}]}}
    assert claude_setup.unmerge_settings(s) and s["hooks"]["Stop"][0]["hooks"] == ["raro"]
