"""Isolated headless workers: `agentic-dev claude --isolation docker|wsl`.

docker: the worker runs in a container built from docker/worker.Dockerfile. It sees the repo (/work, read-write), a
throwaway Claude config dir holding only a copy of the profile's credentials, and the framework (read-only, for the
guard hook). Not mounted: the host home, other repos, SSH keys, cloud credentials. No env vars from the host except
CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY when set (passed by name, never in argv).
wsl: the worker runs inside a WSL2 distro with that distro's own Claude login and tools; Windows drives stay
reachable under /mnt (WSL's default), so it isolates the toolchain and the process tree, not the files.
Both wrap claude in coreutils `timeout`, so a hung worker dies inside the sandbox even if the host side is killed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .util import which

PKG_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path.home() / ".agentic-dev"
CLAUDE_CODE_PIN = "2.1.337"
WORKER_IMAGE = f"agentic-dev-worker:{CLAUDE_CODE_PIN}"
DOCKERFILE = PKG_ROOT / "docker" / "worker.Dockerfile"
TOKEN_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
MODES = ("none", "docker", "wsl")
CONTAINER_CFG = "/home/node/.claude"


class IsolationError(Exception):
    pass


@dataclass
class Plan:
    argv: list[str]
    env: dict
    cwd: Path
    cleanup: Callable[[], None] = field(default=lambda: None)
    on_timeout: Callable[[], None] = field(default=lambda: None)


def resolve_mode(flag: str | None, config: dict | None = None, environ: dict | None = None) -> str:
    environ = os.environ if environ is None else environ
    mode = (flag or environ.get("AGENTIC_DEV_WORKER_ISOLATION") or (config or {}).get("isolation") or "none")
    mode = str(mode).strip().lower()
    if mode not in MODES:
        raise IsolationError(f"aislamiento desconocido: {mode!r} (opciones: {', '.join(MODES)})")
    return mode


def hook_settings(python_path: str) -> dict:
    """Guard hook for a worker running where the framework is mounted at `python_path` (same rules as on the host)."""
    from .claude_worker import _settings_file
    settings = json.loads(_settings_file().read_text(encoding="utf-8"))
    cmd = f"PYTHONPATH='{python_path}' python3 -m agentic_dev claude-hook"
    for group in settings["hooks"]["PreToolUse"]:
        for h in group["hooks"]:
            h["command"] = cmd
    return settings


def wsl_path(p: Path) -> str:
    """C:\\Users\\x → /mnt/c/Users/x (WSL's default automount)."""
    s = str(p)
    m = re.match(r"^([A-Za-z]):[\\/]*(.*)$", s)
    if not m:
        raise IsolationError(f"ruta no traducible a WSL: {s}")
    rest = m.group(2).replace("\\", "/")
    return f"/mnt/{m.group(1).lower()}/{rest}".rstrip("/")


def _passed_tokens(environ: dict) -> list[str]:
    return [k for k in TOKEN_VARS if environ.get(k)]


def _remove(d: Path, tries: int = 5) -> bool:
    """Docker Desktop releases a bind mount's handles a moment after the container exits: retry, then give up
    (the next run prunes it)."""
    target = "\\\\?\\" + str(d.resolve()) if os.name == "nt" else d  # paths past MAX_PATH (synced plugin caches)
    for i in range(tries):
        shutil.rmtree(target, ignore_errors=True)
        if not d.exists():
            return True
        time.sleep(0.5 * (i + 1))
    return False


def _prune_stale(base: Path, max_age_s: int = 6 * 3600) -> None:
    """Throwaway config dirs (credential copies) left by a crashed or killed run."""
    if not base.is_dir():
        return
    for d in base.iterdir():
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime > max_age_s:
                _remove(d, tries=1)
        except OSError:
            pass


# ------------------------------------------------------------------ docker
def ensure_image(timeout: int = 1800) -> None:
    docker = which("docker")
    if not docker:
        raise IsolationError("docker no está en el PATH")
    if subprocess.run([docker, "image", "inspect", WORKER_IMAGE], capture_output=True, timeout=60).returncode == 0:
        return
    print(f"construyendo {WORKER_IMAGE} (una vez)…", flush=True)
    r = subprocess.run([docker, "build", "-t", WORKER_IMAGE, "-f", str(DOCKERFILE), str(DOCKERFILE.parent)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise IsolationError(f"docker build falló: {(r.stderr or r.stdout).strip()[-400:]}")


def docker_plan(claude_args: list[str], cwd: Path, profile: Path, timeout: int, environ: dict | None = None) -> Plan:
    environ = os.environ if environ is None else environ
    docker = which("docker")
    if not docker:
        raise IsolationError("docker no está en el PATH")
    tokens = _passed_tokens(environ)
    cred = profile / ".credentials.json"
    if not tokens and not cred.is_file():
        raise IsolationError(f"sin credenciales para el contenedor: ni {', '.join(TOKEN_VARS)} ni {cred}")
    run_id = uuid.uuid4().hex[:12]
    _prune_stale(STATE_DIR / "isolation")
    cfg = STATE_DIR / "isolation" / run_id
    cfg.mkdir(parents=True)
    if not tokens:
        shutil.copy2(cred, cfg / ".credentials.json")  # a copy: a refresh inside the container never touches the host
    (cfg / "worker-settings.json").write_text(json.dumps(hook_settings("/opt/agentic-dev"), indent=2), encoding="utf-8")
    name = f"agentic-worker-{run_id}"
    argv = [docker, "run", "--rm", "-i", "--name", name, "--init",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
            "--memory", "4g", "--cpus", "2",
            "-v", f"{cwd}:/work", "-w", "/work",
            "-v", f"{cfg}:{CONTAINER_CFG}",
            # account-synced plugins land in RAM, never on the host (and never in the credentials dir we delete)
            "--tmpfs", f"{CONTAINER_CFG}/plugins:uid=1000,gid=1000,mode=0700",
            "-v", f"{PKG_ROOT}:/opt/agentic-dev:ro",
            "-e", f"CLAUDE_CONFIG_DIR={CONTAINER_CFG}", "-e", "AGENTIC_DEV_AUTONOMY=full",
            "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory", "-e", "GIT_CONFIG_VALUE_0=/work"]
    if os.name != "nt":  # bind mounts keep host ownership: run as the caller, with a writable HOME
        argv += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    for k in tokens:
        argv += ["-e", k]  # by name: the value comes from this process's env, never from argv
    # --strict-mcp-config + empty config: no claude.ai connectors (mail, drive…) inside the sandbox
    argv += [WORKER_IMAGE, "timeout", "-k", "30", str(timeout), "claude", *claude_args,
             "--settings", f"{CONTAINER_CFG}/worker-settings.json",
             "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    env = {k: v for k, v in environ.items() if k not in TOKEN_VARS or k in tokens}

    def cleanup() -> None:
        _remove(cfg)

    def on_timeout() -> None:
        subprocess.run([docker, "kill", name], capture_output=True, timeout=60)

    return Plan(argv, env, cwd, cleanup, on_timeout)


# ------------------------------------------------------------------ wsl
def wsl_distros() -> list[str]:
    wsl = which("wsl.exe") or which("wsl")
    if not wsl:
        return []
    r = subprocess.run([wsl, "-l", "-q"], capture_output=True, timeout=60)
    text = r.stdout.decode("utf-16-le", "replace") if b"\x00" in r.stdout else r.stdout.decode("utf-8", "replace")
    return [x.strip() for x in text.replace("\x00", "").splitlines() if x.strip()]


def wsl_plan(claude_args: list[str], cwd: Path, timeout: int, distro: str | None,
             environ: dict | None = None) -> Plan:
    environ = os.environ if environ is None else environ
    wsl = which("wsl.exe") or which("wsl")
    if not wsl:
        raise IsolationError("WSL no está instalado (wsl.exe)")
    if not distro:
        raise IsolationError("falta la distro: AGENTIC_DEV_WSL_DISTRO o workers.wsl_distro en .agent/config.json")
    if distro.lower().startswith("docker-desktop"):
        raise IsolationError(f"{distro} es la VM interna de Docker Desktop, no una distro de trabajo")
    have = wsl_distros()
    if distro not in have:
        raise IsolationError(f"distro WSL {distro!r} no instalada (hay: {', '.join(have) or 'ninguna'}); "
                             "p. ej. `wsl --install -d Ubuntu-24.04` y `npm i -g @anthropic-ai/claude-code` + login adentro")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    settings = STATE_DIR / "claude-worker-settings-wsl.json"
    settings.write_text(json.dumps(hook_settings(wsl_path(PKG_ROOT)), indent=2), encoding="utf-8")
    tokens = _passed_tokens(environ)
    env = dict(environ)
    if tokens:  # WSLENV forwards only the named vars into the distro
        env["WSLENV"] = ":".join([*filter(None, (environ.get("WSLENV") or "").split(":")), *tokens])
    env.pop("CLAUDE_CONFIG_DIR", None)  # the distro uses its own ~/.claude login
    argv = [wsl, "-d", distro, "--cd", str(cwd), "--exec", "env", "AGENTIC_DEV_AUTONOMY=full",
            "timeout", "-k", "30", str(timeout), "claude", *claude_args, "--settings", wsl_path(settings)]
    return Plan(argv, env, cwd)


def plan(mode: str, claude_args: list[str], cwd: Path, profile: Path, timeout: int,
         distro: str | None = None) -> Plan:
    if mode == "docker":
        ensure_image()
        return docker_plan(claude_args, cwd, profile, timeout)
    if mode == "wsl":
        return wsl_plan(claude_args, cwd, timeout, distro)
    raise IsolationError(f"aislamiento {mode!r} no requiere plan")
