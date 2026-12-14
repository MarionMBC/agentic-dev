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

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .util import which

PKG_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path.home() / ".agentic-dev"
CLAUDE_CODE_PIN = "2.1.337"
DOCKERFILE = PKG_ROOT / "docker" / "worker.Dockerfile"


def _image_tag() -> str:
    """Pin + Dockerfile hash: editing the Dockerfile builds a new image instead of reusing a stale one."""
    try:
        h = hashlib.sha256(DOCKERFILE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:8]
    except OSError:
        h = "nofile"
    return f"agentic-dev-worker:{CLAUDE_CODE_PIN}-{h}"


WORKER_IMAGE = _image_tag()
TOKEN_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
MODES = ("none", "docker", "wsl")
CONTAINER_CFG = "/home/node/.claude"
SETTINGS_IN_CONTAINER = "/etc/agentic-dev/worker-settings.json"
GUARD_PYTHON = "/usr/bin/python3"
MIN_TOKEN_LIFE_S = 300  # an access token must outlive the run by this margin (the copy cannot refresh)
# read by the guard hook: the sandboxed guard must block exactly what the host guard blocks
GUARD_VARS = ("AGENTIC_DEV_RUNNER", "AGENTIC_DEV_RUNNER_DENY_HOSTS", "AGENTIC_DEV_ALLOW",
              "AGENTIC_DEV_PROTECTED_BRANCHES", "AGENTIC_DEV_GUARD")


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
    # -I: no cwd, no PYTHONPATH, no user site on sys.path — a worker cannot plant /work/agentic_dev or a .pth to
    # replace the guard. Absolute interpreter: a python3 dropped on PATH is never picked.
    boot = f"import sys; sys.path.insert(0, {python_path!r}); import runpy; runpy.run_module('agentic_dev', run_name='__main__')"
    cmd = f"{GUARD_PYTHON} -I -c {shlex.quote(boot)} claude-hook"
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


def _passed_guard_vars(environ: dict) -> list[str]:
    return [k for k in GUARD_VARS if environ.get(k)]


def _access_only_copy(cred: Path, dst: Path, timeout: int) -> None:
    """The sandbox gets the access token only: no refresh token, so it can neither rotate the host's login nor carry a
    long-lived token out; nothing is ever copied back. The token must outlive the run."""
    try:
        oauth = json.loads(cred.read_text(encoding="utf-8"))["claudeAiOauth"]
        token, expires = oauth["accessToken"], int(oauth["expiresAt"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise IsolationError(f"no se pudo leer {cred}: {type(e).__name__}") from None
    left = expires / 1000 - time.time()
    if left < timeout + MIN_TOKEN_LIFE_S:
        raise IsolationError(f"el token de {cred.parent.name} vence en {max(0, int(left // 60))} min, antes de que termine "
                             f"el worker ({timeout // 60} min): abre `claude` en el host para renovarlo, baja --timeout o "
                             "usa CLAUDE_CODE_OAUTH_TOKEN (`claude setup-token`)")
    keep = {k: oauth[k] for k in ("accessToken", "expiresAt", "scopes", "subscriptionType", "rateLimitTier") if k in oauth}
    dst.write_text(json.dumps({"claudeAiOauth": {**keep, "accessToken": token}}), encoding="utf-8")


def _git_mounts(cwd: Path) -> list[str]:
    """The whole .git read-only. A writable .git shared with the host cannot be made safe piecemeal: commondir, a
    gitlink to a nested repo, alternates, info/exclude… each makes the host's next git command run or hide what the
    sandbox planted. The worker edits the working tree; the host reviews and commits."""
    git = cwd / ".git"
    if git.is_file():
        print("aviso: el repo es un worktree de git (.git es un archivo): git no funciona dentro del contenedor",
              file=sys.stderr)
        return []
    return ["-v", f"{git}:/work/.git:ro"] if git.is_dir() else []


def git_view(cwd: Path) -> dict[str, str] | None:
    """What the host's git sees in the working tree: {path: status}. Asked to git itself (not a file walk), so it is
    exactly what a later `git add -A` would take: an embedded repo shows as `dir/` whatever its .git is called
    (.GIT on a case-insensitive disk), however deep, inside any folder. fsmonitor, hooks and the untracked cache are
    off, and submodule configs are not read."""
    if not (cwd / ".git").exists():
        return None
    git = which("git")
    if not git:
        raise IsolationError("git no está en el PATH: no se puede revisar lo que dejó el worker")
    r = subprocess.run([git, "-C", str(cwd), "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
                        "-c", "core.untrackedCache=false", "status", "--porcelain=v1", "-z", "-uall",
                        "--ignore-submodules=all"], capture_output=True, timeout=600)
    if r.returncode != 0:
        raise IsolationError(f"git status falló: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
    view = {}
    for entry in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if len(entry) > 3:
            view[entry[3:]] = entry[:2]
    return view


def quarantine_new(cwd: Path, before: dict[str, str] | None, run_id: str) -> list[str]:
    """After the run: a new embedded repo (an untracked `dir/` in git's own view) gets its git dir renamed, so a host
    `git add -A` cannot register it as a gitlink whose config then runs on the host. New or retyped symlinks are
    reported (agentic-dev's own reports never follow them). Anything that cannot be checked is an alert, never a pass."""
    alerts: list[str] = []
    try:
        after = git_view(cwd)
    except (IsolationError, OSError, subprocess.SubprocessError) as e:
        return [f"no se pudo revisar el árbol tras la corrida: {e}"]
    if after is None or before is None:
        return alerts
    for path, st in sorted(after.items()):
        if before.get(path) == st:
            continue
        full = cwd / path.rstrip("/")
        try:
            if st == "??" and path.endswith("/"):
                gits = [c for c in full.iterdir() if c.name.lower() == ".git"]
                for g in gits:  # moved out of the repo: a later `git add -A` must not take it, not even as files
                    dst = STATE_DIR / "quarantine" / run_id / path.rstrip("/") / g.name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(g), str(dst))
                    alerts.append(f"repo git anidado creado por el worker: {path} → su {g.name} se movió a {dst}")
                if not gits:
                    alerts.append(f"git ve un repo anidado en {path} y no se encontró su .git: revisarlo a mano")
            elif full.is_symlink():
                alerts.append(f"symlink creado por el worker: {path} → {os.readlink(full)}")
        except OSError as e:
            alerts.append(f"no se pudo revisar {path}: {e}")
    return alerts


def _framework_copy(dst: Path) -> Path:
    """The sandbox mounts its own copy of the framework: when the repo being worked on IS agentic-dev, /work and the
    mounted guard must not be the same files."""
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    shutil.copytree(PKG_ROOT / "agentic_dev", dst / "agentic_dev", ignore=ignore)
    shutil.copytree(PKG_ROOT / "hermes", dst / "hermes", ignore=ignore)
    return dst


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
    """Throwaway config dirs (credential copies) left by a crashed or killed run. A run writes its own deadline
    (`.deadline`): a concurrent run with a long timeout is never pruned while it may still be going."""
    if not base.is_dir():
        return
    now = time.time()
    for d in base.iterdir():
        try:
            if d.is_file() and d.name.endswith(".settings.json"):  # hook settings of a run that crashed
                if now - d.stat().st_mtime > max_age_s:
                    d.unlink(missing_ok=True)
                continue
            if not d.is_dir():
                continue
            mtime = d.stat().st_mtime
            try:  # capped: a sandbox cannot write a far-future deadline to keep its dir forever
                deadline = min(float((d / ".deadline").read_text(encoding="utf-8")), mtime + 48 * 3600)
            except (OSError, ValueError):
                deadline = mtime + max_age_s
            if now > deadline:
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
    (cfg / ".deadline").write_text(str(time.time() + timeout + 900), encoding="utf-8")
    if not tokens:
        try:
            _access_only_copy(cred, cfg / ".credentials.json", timeout)
        except IsolationError:
            _remove(cfg)
            raise
    settings = STATE_DIR / "isolation" / f"{run_id}.settings.json"  # mounted read-only: the worker cannot edit its hooks
    settings.write_text(json.dumps(hook_settings("/opt/agentic-dev"), indent=2), encoding="utf-8")
    fw = _framework_copy(cfg.with_name(f"{run_id}-fw"))
    (fw / ".deadline").write_text(str(time.time() + timeout + 900), encoding="utf-8")
    before = git_view(cwd)
    name = f"agentic-worker-{run_id}"
    uid, gid = (os.getuid(), os.getgid()) if os.name != "nt" else (1000, 1000)
    argv = [docker, "run", "--rm", "-i", "--name", name, "--init",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
            "--memory", "4g", "--cpus", "2",
            # root fs read-only; writable scratch in RAM only
            "--read-only", "--tmpfs", "/tmp:exec,mode=1777", "--tmpfs", f"/home/node:uid={uid},gid={gid},mode=0700",
            "-v", f"{cwd}:/work", "-w", "/work",
            *_git_mounts(cwd),
            "-v", f"{cfg}:{CONTAINER_CFG}",
            # account-synced plugins land in RAM, never on the host (and never in the credentials dir we delete)
            "--tmpfs", f"{CONTAINER_CFG}/plugins:uid={uid},gid={gid},mode=0700",
            "-v", f"{fw}:/opt/agentic-dev:ro",
            "-v", f"{settings}:{SETTINGS_IN_CONTAINER}:ro",
            "-e", f"CLAUDE_CONFIG_DIR={CONTAINER_CFG}", "-e", "AGENTIC_DEV_AUTONOMY=full",
            "-e", f"AGENTIC_DEV_CLAUDE_CONFIG_DIR={CONTAINER_CFG}",
            "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory", "-e", "GIT_CONFIG_VALUE_0=/work"]
    if os.name != "nt":  # bind mounts keep host ownership: run as the caller, with a writable HOME
        argv += ["--user", f"{uid}:{gid}", "-e", "HOME=/tmp"]
    for k in (*tokens, *_passed_guard_vars(environ)):
        argv += ["-e", k]  # by name: the value comes from this process's env, never from argv
    # --strict-mcp-config + empty config: no claude.ai connectors (mail, drive…) inside the sandbox
    argv += [WORKER_IMAGE, "timeout", "-k", "30", str(timeout), "claude", *claude_args,
             "--settings", SETTINGS_IN_CONTAINER,
             "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    env = {k: v for k, v in environ.items() if k not in TOKEN_VARS or k in tokens}

    def cleanup() -> None:
        _remove(cfg)
        _remove(fw)
        settings.unlink(missing_ok=True)
        for a in quarantine_new(cwd, before, run_id):
            print(f"ALERTA sandbox: {a}", file=sys.stderr)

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
    match = next((d for d in have if d.lower() == distro.lower()), None)  # WSL names are case-insensitive
    if not match:
        raise IsolationError(f"distro WSL {distro!r} no instalada (hay: {', '.join(have) or 'ninguna'}); "
                             "p. ej. `wsl --install -d Ubuntu-24.04` y `npm i -g @anthropic-ai/claude-code` + login adentro")
    distro = match
    # the guard hook runs `python3 -m agentic_dev` inside the distro: without a 3.11+ python3 it would exit 127,
    # a non-blocking hook error, and the worker would run unguarded
    try:
        ok = subprocess.run([wsl, "-d", distro, "--exec", GUARD_PYTHON, "-c",
                             "import sys; sys.exit(sys.version_info < (3, 11))"], capture_output=True,
                            timeout=120).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    if not ok:
        raise IsolationError(f"la distro {distro} no tiene {GUARD_PYTHON} >= 3.11 (lo necesita el guard): "
                             f"`wsl -d {distro} -- sudo apt install -y python3`")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    settings = STATE_DIR / "claude-worker-settings-wsl.json"
    settings.write_text(json.dumps(hook_settings(wsl_path(PKG_ROOT)), indent=2), encoding="utf-8")
    tokens = [*_passed_tokens(environ), *_passed_guard_vars(environ)]
    env = dict(environ)
    if tokens:  # WSLENV forwards only the named vars into the distro (tokens and the guard's settings)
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
