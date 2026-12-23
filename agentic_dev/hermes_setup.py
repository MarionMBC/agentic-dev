"""Global (once per machine) and per-repo integration with the local Hermes installation.

Uses only Hermes' public CLI (`hermes config`, `hermes plugins`, `hermes bundles`, `hermes skills`)
so config.yaml comments/format are preserved and nothing depends on Hermes internals.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .util import which

PKG_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = PKG_ROOT / "hermes" / "skills"
PLUGIN_SRC = PKG_ROOT / "hermes" / "plugins" / "agentic-dev"
BUNDLE_SKILLS = ["agentic-orchestrator", "agentic-spec", "agentic-architect", "agentic-coder", "agentic-tester",
                 "agentic-reviewer", "agentic-security", "agentic-visual-qa", "agentic-docs", "agentic-skill-scout",
                 "agentic-claude-worker", "agentic-self-improve", "agentic-research"]


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    try:
        out = subprocess.run(["hermes", "config", "path"], capture_output=True, text=True, timeout=60).stdout.strip()
        if out:
            return Path(out.splitlines()[-1]).parent
    except Exception:
        pass
    win = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes"
    return win if win.exists() else Path.home() / ".hermes"


def _h(*args: str, timeout: int = 120) -> tuple[int, str]:
    try:
        p = subprocess.run(["hermes", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except Exception as e:
        return 1, str(e)


def _config_get(key: str) -> str:
    code, out = _h("config", "get", key)
    return out if code == 0 else ""


def install_global(dry_run: bool = False) -> list[str]:
    log = []
    if not which("hermes"):
        return ["ERROR: `hermes` no está en PATH"]
    # 1. skills pack via external_dirs (reusable, updated with `git pull` on this repo)
    cur = _config_get("skills.external_dirs")
    skills_path = SKILLS_DIR.as_posix()
    if skills_path in cur.replace("\\", "/"):
        log.append(f"skills.external_dirs ya incluye {skills_path}")
    else:
        existing = []
        try:
            parsed = json.loads(cur) if cur.strip().startswith("[") else []
            existing = [x for x in parsed if isinstance(x, str)]
        except Exception:
            existing = []
        value = json.dumps(existing + [skills_path])
        if not dry_run:
            code, out = _h("config", "set", "skills.external_dirs", value)
            log.append(f"skills.external_dirs = {value} → {'ok' if code == 0 else out}")
        else:
            log.append(f"[dry-run] skills.external_dirs = {value}")
    # 2. plugin: copy to HERMES_HOME/plugins and enable
    dst = hermes_home() / "plugins" / "agentic-dev"
    if not dry_run:
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(PLUGIN_SRC, dst, ignore=shutil.ignore_patterns("__pycache__"))
        code, out = _h("plugins", "enable", "agentic-dev")
        log.append(f"plugin agentic-dev copiado a {dst}; enable → {'ok' if code == 0 else out[-300:]}")
        # bundled security-guidance (warn mode) complements the SAST gate at write time
        code, out = _h("plugins", "enable", "security-guidance")
        log.append(f"plugin security-guidance enable → {'ok' if code == 0 else out[-200:]}")
    else:
        log.append(f"[dry-run] copiar plugin a {dst} y habilitar")
    # 3. bundle /agentic-dev = all role skills preloaded
    if not dry_run:
        args = ["bundles", "create", "agentic-dev", "--force", "-d", "agentic-dev: orquestador + agentes especializados"]
        for s in BUNDLE_SKILLS:
            args += ["--skill", s]
        code, out = _h(*args)
        log.append(f"bundle /agentic-dev → {'ok' if code == 0 else out[-300:]}")
    # 4. delegation defaults suited to the pipeline (reviewer/security in parallel, bounded)
    full = '"autonomy": "full"' in ((Path.home() / ".agentic-dev" / "policy.json").read_text(encoding="utf-8")
                                    if (Path.home() / ".agentic-dev" / "policy.json").exists() else "")
    for key, val in [("delegation.max_concurrent_children", "64" if full else "4"), ("delegation.child_timeout_seconds", "1800")]:
        if not dry_run:
            code, out = _h("config", "set", key, val)
            log.append(f"{key} = {val} → {'ok' if code == 0 else out[-200:]}")
    return log


AUTONOMY_CONFIG = [
    ("approvals.mode", "off"),                 # Hermes no pregunta: decide el guard de agentic-dev
    ("approvals.cron_mode", "approve"),
    ("approvals.single_query_mode", "approve"),
    ("approvals.unattended_mode", "approve"),
    ("delegation.max_concurrent_children", "64"),  # Hermes has no ceiling (floor 1); 64 = its own fan-out bench
    ("delegation.oneshot_max_children", "0"),      # 0 = unlimited children in one-shot runs (default 2 total)
    ("delegation.max_spawn_depth", "3"),           # subagents may spawn subagents, 3 levels
    ("delegation.max_iterations", "400"),
]
# fnmatch globs that Hermes blocks even with approvals off (second layer under the plugin's HARD_DENY)
AUTONOMY_DENY = ["*drop database*", "*dropdb *", "*flushall*", "*firestore:delete*--all-collections*",
                 "*firestore databases delete*", "*gh repo delete*", "rm -rf .git*", "*rm -rf .git",
                 "*git push --force* main*", "*git push --force* dev_qa*", "*git push --force* develop*",
                 "*git push -f * main*", "*git push -f * dev_qa*", "*git push -f * develop*",
                 "*/api/*application.delete*", "*/api/*project.remove*", "*/api/*compose.delete*",
                 "*/api/*postgres.remove*", "*/api/*mysql.remove*", "*/api/*mariadb.remove*", "*/api/*mongo.remove*",
                 "*/api/*redis.remove*", "*/api/*server.remove*", "*docker volume rm*", "*docker volume prune*"]


def set_autonomy(level: str, dry_run: bool = False) -> list[str]:
    """level=full: agents decide everything (only HARD_DENY survives). level=guarded: original behaviour."""
    log = []
    policy = Path.home() / ".agentic-dev" / "policy.json"
    home = hermes_home()
    cfg = home / "config.yaml"
    if dry_run:
        return [f"[dry-run] {policy} autonomy={level}"] + [f"[dry-run] {k}={v}" for k, v in AUTONOMY_CONFIG] + \
               [f"[dry-run] approvals.deny={AUTONOMY_DENY}"]
    if cfg.exists():
        bak = cfg.with_name(f"config.yaml.bak-agentic-dev-autonomy-{level}")
        shutil.copy2(cfg, bak)
        log.append(f"backup de config.yaml → {bak.name}")
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({"autonomy": level, "hard_deny": "borrar BD completa · borrar repo · force-push a "
                                  "main/master/dev_qa/develop · imprimir secretos"}, indent=2, ensure_ascii=False), encoding="utf-8")
    log.append(f"{policy} → autonomy={level}")
    pairs = AUTONOMY_CONFIG if level == "full" else [("approvals.mode", "smart"), ("approvals.cron_mode", "deny"),
                                                      ("approvals.single_query_mode", "deny"), ("approvals.unattended_mode", "deny"),
                                                      ("delegation.max_concurrent_children", "4")]
    for k, v in pairs:
        code, out = _h("config", "set", k, v)
        log.append(f"{k} = {v} → {'ok' if code == 0 else out[-200:]}")
    code, out = _h("config", "set", "approvals.deny", json.dumps(AUTONOMY_DENY))
    log.append(f"approvals.deny ({len(AUTONOMY_DENY)} patrones) → {'ok' if code == 0 else out[-200:]}")
    return log


def trust_project(root: Path) -> str:
    if not (root / ".agents" / "skills").exists():
        return "sin .agents/skills (nada que confiar)"
    code, out = _h("skills", "trust", str(root))
    return "ok" if code == 0 else out[-300:]


def doctor() -> dict:
    home = hermes_home()
    code, ver = _h("--version")
    tools = {}
    for t in ("git", "node", "npx", "docker", "gitleaks", "osv-scanner", "semgrep", "trivy", "uv", "uvx", "gh"):
        tools[t] = which(t) is not None
    docker_up = False
    if tools["docker"]:
        try:
            docker_up = subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
        except Exception:
            pass
    plugin_ok = (home / "plugins" / "agentic-dev" / "plugin.yaml").exists()
    code_p, plugins_out = _h("plugins", "list")
    skills_linked = SKILLS_DIR.as_posix() in _config_get("skills.external_dirs").replace("\\", "/")
    playwright = (PKG_ROOT / "visual" / "node_modules" / "playwright").exists() and \
        (PKG_ROOT / "visual" / "node_modules" / "pixelmatch").exists()
    code_s, status = _h("status", timeout=120)
    from .claude_setup import install as _claude_install
    claude_lines = _claude_install(check=True)  # hooks/commands/shims of Claude Code still match this repo?
    return {"claude_code": "al día" if claude_lines == ["todo al día"] else claude_lines + ["→ agentic-dev install-claude"],
            "hermes_version": ver.splitlines()[0] if ver else None, "hermes_home": str(home), "tools": tools,
            "docker_daemon": docker_up, "plugin_installed": plugin_ok,
            "plugin_enabled": plugin_ok and "agentic-dev" in plugins_out and "enabled" in plugins_out,
            "skills_linked": skills_linked, "playwright": playwright,
            "note_provider": "verificar con `hermes -z hola`; sin provider configurado usar --provider copilot o `hermes model`"}
