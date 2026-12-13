"""`agentic-dev install-claude`: install the Claude Code side of agentic-dev into every local profile.

Source of truth is `claude/` in this repo (commands, subagents, autonomy hook). Profiles: `~/.claude` and, if it
exists, `~/.claude-otros` (alias claudecp) or the dir in AGENTIC_DEV_CLAUDE_CONFIG_DIR. Idempotent: hooks are
identified by their command text and never duplicated; other hooks and settings are left untouched. `--check`
only reports what differs.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .util import which

PKG_ROOT = Path(__file__).resolve().parent.parent
SRC = PKG_ROOT / "claude"
FILES = {
    "commands/agentic-dev.md": "commands/agentic-dev.md",
    "commands/agentic-dev-v1.md": "commands/agentic-dev-v1.md",
    "agents/agentic-reviewer.md": "agents/agentic-reviewer.md",
    "agents/agentic-security-reviewer.md": "agents/agentic-security-reviewer.md",
    "hooks/agentic-autonomy.py": "hooks/agentic-autonomy.py",
}
# How an existing hook is recognised (any exe path / quoting): one needle per event.
NEEDLES = {"PreToolUse": "cc-hook pretool", "Stop": "cc-hook stop", "UserPromptSubmit": "agentic-autonomy.py"}


def profiles() -> list[Path]:
    home = Path.home()
    cands = [home / ".claude", home / ".claude-otros"]
    extra = os.environ.get("AGENTIC_DEV_CLAUDE_CONFIG_DIR")
    if extra:
        cands.append(Path(extra).expanduser())
    out = []
    for c in cands:
        if c.is_dir() and c.resolve() not in [o.resolve() for o in out]:
            out.append(c)
    return out


def _hook_entries(profile: Path) -> dict[str, dict]:
    exe = (which("agentic-dev") or "agentic-dev").replace("\\", "/")
    py = f'python -I "{(profile / "hooks" / "agentic-autonomy.py").as_posix()}"'
    return {
        "PreToolUse": {"matcher": "Bash|PowerShell|mcp__.*",
                       "hooks": [{"type": "command", "command": f'"{exe}" cc-hook pretool', "timeout": 15}]},
        "Stop": {"hooks": [{"type": "command", "command": f'"{exe}" cc-hook stop', "timeout": 15}]},
        "UserPromptSubmit": {"hooks": [{"type": "command", "command": py, "timeout": 10}]},
    }


def _has(groups: list, needle: str) -> bool:
    return any(needle in str(h.get("command", "")) for g in groups for h in (g.get("hooks") or []))


def merge_settings(settings: dict, profile: Path) -> list[str]:
    """Add missing agentic-dev hooks to `settings` in place. Returns the changes made."""
    hooks = settings.setdefault("hooks", {})
    changes = []
    for event, entry in _hook_entries(profile).items():
        groups = hooks.setdefault(event, [])
        if not _has(groups, NEEDLES[event]):
            groups.append(entry)
            changes.append(f"hook {event}")
    return changes


def install(check: bool = False) -> list[str]:
    lines = []
    for prof in profiles():
        for src_rel, dst_rel in FILES.items():
            src, dst = SRC / src_rel, prof / dst_rel
            same = dst.exists() and dst.read_bytes().replace(b"\r\n", b"\n") == src.read_bytes().replace(b"\r\n", b"\n")
            if same:
                continue
            lines.append(f"{prof}: {'difiere' if check else 'instalado'} {dst_rel}")
            if not check:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
        sp = prof / "settings.json"
        try:
            settings = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        except json.JSONDecodeError as e:
            lines.append(f"{prof}: settings.json inválido ({e}); no se tocó")
            continue
        changes = merge_settings(settings, prof)
        if changes:
            lines.append(f"{prof}: {'faltan' if check else 'agregados'} " + ", ".join(changes))
            if not check:
                if sp.exists():
                    shutil.copyfile(sp, sp.with_name("settings.json.bak-agentic-dev"))
                sp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if not profiles():
        lines.append("sin perfiles de Claude Code (~/.claude)")
    return lines or ["todo al día"]
