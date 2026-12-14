"""`agentic-dev install-claude`: install the Claude Code side of agentic-dev into every local profile.

Source of truth is `claude/` in this repo (commands, subagents, autonomy hook). Profiles: `~/.claude` and, if it
exists, `~/.claude-otros` (alias claudecp) or the dir in AGENTIC_DEV_CLAUDE_CONFIG_DIR. Idempotent: hooks are
identified by their command text and never duplicated; other hooks and settings are left untouched. `--check`
only reports what differs.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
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


# Shims of the frozen V1.0 CLI (tag v1.0.0, worktree ~/agentic-dev-v1), next to the `agentic-dev` executable.
BIN_FILES = ["bin/agentic-dev-v1", "bin/agentic-dev-v1.cmd"]


def bin_dir() -> Path:
    """Where `uv tool install` puts executables (~/.local/bin). Not `which("agentic-dev")`: under `uv run` that
    resolves to the repo's .venv/Scripts, which is not on the user's PATH."""
    local = Path.home() / ".local" / "bin"
    if local.is_dir():
        return local
    exe = which("agentic-dev")
    return Path(exe).parent if _safe_exe(exe) else local


_UNSAFE = set('$`"%')


def _safe_exe(p: str | None) -> bool:
    """A path we may persist into a hook that runs on every prompt: absolute, outside the current directory (on
    Windows `which` also searches cwd: a planted python.cmd in a repo must not end up in settings), no shell-expanded
    characters, not the WindowsApps alias stub."""
    if not p:
        return False
    path = Path(p)
    try:  # the cwd hit of Windows `which` is a file directly in cwd (not anything under it: cwd may be ~)
        from_cwd = path.resolve().parent == Path.cwd().resolve()
    except OSError:
        from_cwd = True
    return (path.is_absolute() and not from_cwd and not (_UNSAFE & set(p))
            and "windowsapps" not in p.lower())


def hook_python() -> str:
    """Absolute interpreter for the autonomy hook (stdlib only)."""
    for name in ("python", "python3", "py"):
        p = which(name)
        if _safe_exe(p):
            return Path(p).as_posix()
    return Path(sys.executable).as_posix()


def agentic_exe() -> str:
    for cand in (bin_dir() / "agentic-dev.exe", bin_dir() / "agentic-dev"):
        if cand.exists():
            return cand.as_posix()
    p = which("agentic-dev")
    return Path(p).as_posix() if _safe_exe(p) else "agentic-dev"


def _sync(src: Path, dst: Path, check: bool) -> bool:
    """Copy src→dst if they differ (line endings ignored). Returns True if they differed."""
    if dst.exists() and dst.read_bytes().replace(b"\r\n", b"\n") == src.read_bytes().replace(b"\r\n", b"\n"):
        return False
    if not check:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return True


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
    exe = agentic_exe()
    # absolute interpreter: a bare `python` may resolve to the WindowsApps alias and the hook silently does nothing
    py = f'"{hook_python()}" -I "{(profile / "hooks" / "agentic-autonomy.py").as_posix()}"'
    return {
        "PreToolUse": {"matcher": "Bash|PowerShell|mcp__.*",
                       "hooks": [{"type": "command", "command": f'"{exe}" cc-hook pretool', "timeout": 15}]},
        "Stop": {"hooks": [{"type": "command", "command": f'"{exe}" cc-hook stop', "timeout": 15}]},
        "UserPromptSubmit": {"hooks": [{"type": "command", "command": py, "timeout": 10}]},
    }


def _has(groups: list, needle: str) -> bool:
    return any(needle in str(h.get("command", "")) for g in groups for h in (g.get("hooks") or []))


def _exe_ok(command: str) -> bool:
    """The hook's executable is an absolute path that exists (quoted first token)."""
    c = command.strip()
    exe = c[1:c.index('"', 1)] if c.startswith('"') and '"' in c[1:] else c.split(" ", 1)[0]
    p = Path(exe)
    return p.is_absolute() and p.exists() and "windowsapps" not in exe.lower()


def merge_settings(settings: dict, profile: Path) -> list[str]:
    """Add missing agentic-dev hooks to `settings` in place. Returns the changes made."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings.hooks no es un objeto")
    changes = []
    for event, entry in _hook_entries(profile).items():
        groups = hooks.setdefault(event, [])
        want = entry["hooks"][0]["command"]
        if not _has(groups, NEEDLES[event]):
            groups.append(entry)
            changes.append(f"hook {event}")
            continue
        for g in groups:  # already installed: refresh only a broken command (relative `python`, exe that moved)
            for h in g.get("hooks") or []:
                if NEEDLES[event] in str(h.get("command", "")) and not _exe_ok(str(h.get("command", ""))):
                    h["command"] = want
                    changes.append(f"hook {event} (actualizado)")
    return changes


def _write_settings(sp: Path, settings: dict) -> None:
    """Atomic write; keeps the FIRST backup (the user's original) and its permissions (settings may hold tokens)."""
    bak = sp.with_name("settings.json.bak-agentic-dev")
    if sp.exists() and not bak.exists():
        shutil.copy2(sp, bak)
    tmp = sp.with_name(sp.name + ".tmp-agentic-dev")
    mode = (sp.stat().st_mode & 0o777) if sp.exists() else 0o600
    tmp.unlink(missing_ok=True)  # a leftover temp would keep its old mode
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)  # never readable by others, not even briefly
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, sp)


OTEL_MARK = "AGENTIC_DEV_OTEL"  # set together with the keys below: `--otel off` removes only what agentic-dev added


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback  # "127.evil.com" is a hostname, not 127/8
    except ValueError:
        return False


def otel_env(endpoint: str) -> dict[str, str]:
    """Claude Code's native OpenTelemetry export (metrics claude_code.cost.usage / token.usage + api_request events)."""
    if not re.fullmatch(r"https?://([\w.-]+|\[[0-9a-fA-F:]+\])(:\d+)?(/[\w./-]*)?", endpoint):
        raise ValueError(f"endpoint OTLP inválido: {endpoint!r} (esperado http(s)://host[:puerto][/ruta]; IPv6 entre "
                         "corchetes)")
    host = re.match(r"https?://(\[[^\]]+\]|[^/:]+)", endpoint).group(1).strip("[]").lower()
    if endpoint.startswith("http://") and not _loopback(host):
        raise ValueError(f"endpoint OTLP remoto sin TLS: {endpoint!r} (las métricas llevan cuenta y organización; "
                         "usa https:// o un collector local)")
    return {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_METRICS_EXPORTER": "otlp", "OTEL_LOGS_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf", "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint.rstrip("/")}


def merge_otel(settings: dict, endpoint: str) -> list[str]:
    """Set (endpoint) or remove ("off") the OTel env in user settings. The marker lists the keys agentic-dev added:
    `off` removes only those, never telemetry the user configured by hand (even with identical values)."""
    env = settings.setdefault("env", {})
    if not isinstance(env, dict):
        raise ValueError("settings.env no es un objeto")
    ours = [k for k in (env.get(OTEL_MARK) or "").split(",") if k]
    if endpoint == "off":
        if not ours:
            return []
        for k in ours:
            env.pop(k, None)
        env.pop(OTEL_MARK, None)
        return ["OTel desactivado"]
    want = otel_env(endpoint)
    if any(k in env and env[k] != v and k not in ours for k, v in want.items()):
        raise ValueError("telemetría OTel ya configurada a mano en settings.env: no se pisa")
    added = [k for k, v in want.items() if k not in env or k in ours]
    if all(env.get(k) == v for k, v in want.items()) and set(added) == set(ours):
        return []
    env.update({k: want[k] for k in added})
    if added:
        env[OTEL_MARK] = ",".join(sorted(added))
    return [f"OTel → {want['OTEL_EXPORTER_OTLP_ENDPOINT']}"]


PLUGIN_NAME = "agentic-dev"
# MCP servers offered by `install-claude --mcp` (opt-in: each one adds tools to every session's context).
# Versions >= 7 days old when chosen (2026-12). Firebase uses the account of `firebase login`.
MCP_SERVERS = {
    "playwright": ["npx", "-y", "@playwright/mcp@0.0.86"],
    "context7": ["npx", "-y", "@upstash/context7-mcp@4.9.6"],
    "firebase": ["npx", "-y", "firebase-tools@15.38.1", "mcp"],
}


def _plugin_keys(d) -> list[str]:
    return [str(k) for k in (d if isinstance(d, dict) else {}) if str(k).split("@", 1)[0] == PLUGIN_NAME]


def plugin_state(settings: dict, profile: Path) -> str:
    """"active" (enabled and installed for the user), "broken" (enabled but not installed: the profile would be left
    without hooks/commands) or "off". Project/managed enablement is out of scope: those settings live elsewhere."""
    enabled = [k for k in _plugin_keys(settings.get("enabledPlugins")) if settings["enabledPlugins"][k]]
    if not enabled:
        return "off"
    try:
        installed = json.loads((profile / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        installed = {}
    plugins = installed.get("plugins") if isinstance(installed, dict) else None
    for k in enabled:
        entries = (plugins or {}).get(k) or []
        if any(isinstance(e, dict) and e.get("scope", "user") == "user" for e in entries):
            return "active"
    return "broken"


def plugin_enabled(settings: dict, profile: Path) -> bool:
    return plugin_state(settings, profile) == "active"


def unmerge_settings(settings: dict) -> list[str]:
    """Remove the classic agentic-dev hooks (the plugin brings its own). Returns the changes made."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return []
    changes = []
    for event, needle in NEEDLES.items():
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            inner = g.get("hooks") if isinstance(g, dict) else None
            if isinstance(inner, list):
                rest = [h for h in inner if not (isinstance(h, dict) and needle in str(h.get("command", "")))]
                if len(rest) != len(inner):
                    changes.append(f"hook clásico {event} quitado (lo trae el plugin)")
                if not rest:
                    continue
                g = {**g, "hooks": rest}
            kept.append(g)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event)
    if not hooks:
        settings.pop("hooks")
    return changes


def _retire_classic_files(profile: Path, check: bool) -> list[str]:
    """Classic copies shadow the plugin's /agentic-dev: move them aside (reversible), never delete."""
    lines = []
    for dst_rel in FILES.values():
        f = profile / dst_rel
        if f.is_file():
            if not check:
                bak = f.with_name(f.name + ".pre-plugin.bak")
                if bak.exists():  # keep the first copy: it may hold the user's own edits
                    bak = f.with_name(f"{f.name}.pre-plugin.{time.strftime('%Y%m%d%H%M%S')}.bak")
                f.replace(bak)
            lines.append(f"{profile}: {'duplicado con el plugin' if check else 'apartado (.pre-plugin.bak)'} {dst_rel}")
    return lines


def _claude_env(profile: Path) -> dict:
    """Env that points `claude mcp` at this profile. ~/.claude is the default (its user config is ~/.claude.json)."""
    env = dict(os.environ)
    if profile.resolve() == (Path.home() / ".claude").resolve():
        env.pop("CLAUDE_CONFIG_DIR", None)
    else:
        env["CLAUDE_CONFIG_DIR"] = str(profile)
    return env


def _cmd_exe() -> str:
    """cmd.exe from the OS (GetSystemDirectoryW), not from env vars: it is persisted into the MCP config."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    return str(Path(buf.value if n else r"C:\Windows\System32") / "cmd.exe")


def install_mcp(names: list[str], check: bool = False) -> list[str]:
    """`claude mcp add --scope user` for each requested server in every profile; never replaces an existing one."""
    unknown = [n for n in names if n not in MCP_SERVERS]
    if unknown or not names:
        return [f"MCP desconocido: {', '.join(unknown) or '(vacío)'} (opciones: {', '.join(MCP_SERVERS)})"]
    claude = which("claude")
    if not _safe_exe(claude):  # on Windows `which` also searches cwd: a planted claude.cmd must not run
        return ["claude no está en el PATH (o solo en la carpeta actual): no se configuraron MCP"]
    lines = []
    for prof in profiles():
        env = _claude_env(prof)
        for name in names:
            try:  # cwd = profile: `mcp get` must not pick up a project/local server of the caller's repo
                got = subprocess.run([claude, "mcp", "get", name], capture_output=True, text=True, encoding="utf-8",
                                     errors="replace", env=env, timeout=120, cwd=prof)
                if got.returncode == 0 and re.search(r"Scope:\s*User", got.stdout, re.I):
                    continue  # already configured for the user (by us or by hand): never replaced
                if check:
                    lines.append(f"{prof}: falta MCP {name}")
                    continue
                cmd = MCP_SERVERS[name]
                if os.name == "nt":  # npx is a .cmd shim: Claude Code needs it wrapped on native Windows
                    cmd = [_cmd_exe(), "/c", *cmd]
                r = subprocess.run([claude, "mcp", "add", "--scope", "user", name, "--", *cmd], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", env=env, timeout=120, cwd=prof)
            except subprocess.TimeoutExpired:
                lines.append(f"{prof}: MCP {name} FALLÓ: claude mcp no respondió en 120 s")
                continue
            lines.append(f"{prof}: MCP {name} " + ("agregado" if r.returncode == 0 else
                                                   f"FALLÓ: {(r.stderr or r.stdout).strip()[-200:]}"))
    return lines


def install(check: bool = False, otel: str | None = None) -> list[str]:
    lines = []
    bd = bin_dir()
    for rel in BIN_FILES:
        if _sync(PKG_ROOT / rel, bd / Path(rel).name, check):
            lines.append(f"{bd}: {'difiere' if check else 'instalado'} {Path(rel).name}")
    for prof in profiles():
        sp = prof / "settings.json"
        try:
            settings = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        except json.JSONDecodeError as e:
            lines.append(f"{prof}: settings.json inválido ({e}); no se tocó")
            continue
        state = plugin_state(settings, prof)
        if state == "broken":
            lines.append(f"{prof}: el plugin {PLUGIN_NAME} está habilitado pero no instalado; se usa la instalación clásica")
        via_plugin = state == "active"
        if via_plugin and not _safe_exe(which("agentic-dev")):
            # the plugin's hooks call bare `agentic-dev`: without it on PATH they fail with 127 (non-blocking) and
            # the guard is off. Keep the classic hooks (absolute path) until the CLI is reachable.
            lines.append(f"{prof}: plugin activo pero `agentic-dev` no está en el PATH: se mantiene la instalación "
                         "clásica para que el guard siga activo")
            via_plugin = False
        if not via_plugin:
            for src_rel, dst_rel in FILES.items():
                if _sync(SRC / src_rel, prof / dst_rel, check):
                    lines.append(f"{prof}: {'difiere' if check else 'instalado'} {dst_rel}")
        try:
            changes = unmerge_settings(settings) if via_plugin else merge_settings(settings, prof)
        except ValueError as e:
            lines.append(f"{prof}: {e}; no se tocó")
            continue
        if otel:
            try:
                changes += merge_otel(settings, otel)
            except ValueError as e:  # hooks/commands still installed; only the OTel part is refused
                lines.append(f"{prof}: OTel no aplicado: {e}")
        if changes:
            lines.append(f"{prof}: {'pendiente' if check else 'aplicado'}: " + ", ".join(changes))
            if not check:
                _write_settings(sp, settings)
        if via_plugin:  # after settings: a failed write must not leave a classic hook pointing at a moved script
            lines += _retire_classic_files(prof, check)
    if not profiles():
        lines.append("sin perfiles de Claude Code (~/.claude)")
    return lines or ["todo al día"]
