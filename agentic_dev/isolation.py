"""Isolated headless workers: `agentic-dev claude --isolation docker|wsl`.

docker: the worker runs in a container built from docker/worker.Dockerfile, on a COPY of the repo (staging): the host
never lends its working tree. /work is the staging copy (tracked and untracked files, no ignored files, no secrets,
no symlinks, no .git); the host .git and known dependency dirs are mounted read-only. After the run the host compares
the copy with its manifest in Python (no git run on what the worker left) and applies regular files only, outside
protected paths (see apply_back). Also mounted: a throwaway Claude config dir holding only an access token, and a
copy of the framework (read-only, for the guard hook). Not mounted: the host home, other repos, SSH keys, cloud
credentials. No env vars from the host except CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY when set (by name).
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
import stat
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
    cleanup: Callable[[], list[str]] = field(default=lambda: [])  # returns sandbox alerts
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


# ------------------------------------------------------------------ staging copy
# ignored dependency dirs mounted read-only (tests need them; the worker cannot plant anything in them)
DEP_DIRS = ("node_modules", ".venv", "venv", ".dart_tool", "vendor", ".gradle", "Pods")
_SECRET_NAME = re.compile(r"^(\.env(?!\.(example|sample|template|dist)$)(\.[\w.-]+)?|\.credentials\.json|"
                          r"id_(rsa|dsa|ecdsa|ed25519)|.*\.(pem|key|p12|pfx|keystore|jks))$", re.I)
# paths something on the host runs or trusts without being asked: never taken back from the sandbox
_PROTECTED_DIRS = {".claude", ".vscode", ".idea", ".devcontainer", ".husky", ".githooks"}
_PROTECTED_FILES = {".mcp.json", ".envrc", ".gitmodules", ".pre-commit-config.yaml", "lefthook.yml", ".lefthook.yml"}
_AGENT_TRUSTED = re.compile(r"^(state|gates|security)\.json$|^verdict-.*\.json$|^workers\.jsonl$", re.I)


def _bad_component(c: str) -> bool:
    """A name that git or Windows may take as .git (case, trailing dots/spaces, 8.3 short name) or that is not a
    plain name (alternate data stream, traversal)."""
    low = c.lower().rstrip(" .")
    return low in ("", ".git") or c in (".", "..") or ":" in c or "\\" in c or re.fullmatch(r"git~\d+", low) is not None


def _protected(rel: str) -> bool:
    parts = rel.split("/")
    low = [x.lower() for x in parts]
    if any(x in _PROTECTED_DIRS for x in low[:-1]) or low[-1] in _PROTECTED_FILES or low[0] in _PROTECTED_DIRS:
        return True
    return low[0] == ".agent" and _AGENT_TRUSTED.match(parts[-1]) is not None


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _host_files(cwd: Path) -> list[str]:
    """What goes in the copy: the host's own git view before the run (tracked + untracked, minus ignored). Run on the
    host's repo before the sandbox exists, fsmonitor and hooks off. Not a git repo: every file."""
    git = which("git")
    if (cwd / ".git").exists() and git:
        r = subprocess.run([git, "-C", str(cwd), "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
                            "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True,
                           timeout=600)
        if r.returncode != 0:
            raise IsolationError(f"git ls-files falló: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
        listed = [x for x in r.stdout.decode("utf-8", "surrogateescape").split("\0") if x]
        if (cwd / ".agent").is_dir() and not (cwd / ".agent").is_symlink():  # ignored, but the task's spec lives there
            listed.append(".agent")
    else:
        listed = [p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if not p.is_dir()]
    out = []
    for rel in dict.fromkeys(listed):
        full = cwd / rel
        if full.is_dir() and not full.is_symlink():  # a submodule: its files, never its .git
            for root, dirs, files in os.walk(full):
                dirs[:] = [d for d in dirs if not _bad_component(d)]
                out += [(Path(root) / f).relative_to(cwd).as_posix() for f in files]
        else:
            out.append(rel)
    return out


def make_staging(cwd: Path, dst: Path) -> tuple[dict[str, str], list[str]]:
    """Copy the host tree into `dst`: regular files only (a symlink could pull a host file in), no secrets, no .git.
    Returns ({rel: sha256}, mounted dependency dirs)."""
    manifest: dict[str, str] = {}
    dst.mkdir(parents=True)
    for rel in _host_files(cwd):
        parts = rel.split("/")
        if any(_bad_component(x) for x in parts) or _SECRET_NAME.match(parts[-1]) or parts[0] in DEP_DIRS:
            continue
        src = cwd / rel
        if src.is_symlink() or not src.is_file():
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)
        manifest[rel] = _sha(out)
    deps = [d for d in DEP_DIRS if (cwd / d).is_dir() and not (cwd / d).is_symlink()]
    return manifest, deps


def _special(path: Path) -> bool:
    """Not a plain regular file or directory: a symlink, or (on Windows) any reparse point. A symlink created inside
    the container on a Windows bind mount is a WSL reparse point that is_symlink() does not report."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        return True
    return not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode))


def _quarantine(src: Path, qdir: Path, rel: str) -> Path:
    out = qdir / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if _special(src):
            try:
                target = os.readlink(src)
            except (OSError, ValueError):  # a WSL reparse point is not a Windows symlink
                target = "(destino ilegible)"
            out.with_name(out.name + ".link.txt").write_text(target, encoding="utf-8")
        else:
            shutil.copy2(src, out)
    except (OSError, ValueError) as e:
        out.with_name(out.name + ".error.txt").write_text(str(e), encoding="utf-8")
    return out


def apply_back(cwd: Path, staging: Path, manifest: dict[str, str], deps: list[str], qdir: Path) -> list[str]:
    """Take the worker's file changes back to the host. Never applied (kept in `qdir`, reported): symlinks, anything
    under a .git-like name, protected paths, secrets, and files the host changed during the run. Applied: regular
    files, written without following symlinks on the host. Pure Python: nothing the worker left is executed."""
    alerts: list[str] = []
    seen: set[str] = set()

    def hold(src: Path, rel: str, why: str) -> None:
        alerts.append(f"{rel}: {why}; no se aplicó (copia en {_quarantine(src, qdir, rel)})")

    for root, dirs, files in os.walk(staging):
        here = Path(root)
        rel_dir = here.relative_to(staging).as_posix()
        keep = []
        for d in dirs:
            rel = d if rel_dir == "." else f"{rel_dir}/{d}"
            full = here / d
            if _special(full):
                hold(full, rel, "symlink creado en el sandbox")
            elif rel_dir == "." and (d == ".git" or d in deps):
                continue  # mount points of the read-only host .git and dependency dirs
            elif _bad_component(d):
                if any(full.iterdir()):
                    alerts.append(f"{rel}: repo git (o nombre equivalente a .git) creado en el sandbox; se descartó")
            else:
                keep.append(d)
        dirs[:] = keep
        for f in files:
            rel = f if rel_dir == "." else f"{rel_dir}/{f}"
            full = here / f
            seen.add(rel)
            try:
                if _special(full):
                    hold(full, rel, "symlink o archivo especial creado en el sandbox")
                    continue
                sha = _sha(full)
            except OSError as e:
                hold(full, rel, f"no se pudo leer ({e})")
                continue
            if manifest.get(rel) == sha:
                continue
            if _bad_component(f) or _SECRET_NAME.match(f):
                hold(full, rel, "nombre reservado o de secreto")
            elif _protected(rel):
                hold(full, rel, "ruta protegida (el host la ejecuta o confía en ella)")
            else:
                _apply_one(cwd, rel, full, manifest.get(rel), alerts, hold)
    for rel in sorted(set(manifest) - seen):
        if _protected(rel):
            alerts.append(f"{rel}: el worker lo borró; es una ruta protegida, no se borró en el host")
            continue
        _apply_one(cwd, rel, None, manifest[rel], alerts, hold)
    return alerts


def _apply_one(cwd: Path, rel: str, new: Path | None, base: str | None, alerts: list[str], hold) -> None:
    from .util import safe_write
    target = cwd / rel
    try:
        for p in [target, *target.parents]:
            if p == cwd:
                break
            if p.is_symlink():
                raise OSError(f"symlink en la ruta del host: {p}")
        current = _sha(target) if target.is_file() else None
        if current != base:  # the host changed it during the run: the host's version wins
            if new is not None:
                hold(new, rel, "el host lo cambió durante la corrida")
            else:
                alerts.append(f"{rel}: el worker lo borró pero el host lo cambió durante la corrida; no se borró")
            return
        if new is None:
            target.unlink(missing_ok=True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_write(target, new.read_bytes(), root=cwd)
        if os.name != "nt" and os.stat(new).st_mode & 0o100:
            target.chmod(target.stat().st_mode | 0o111)
    except OSError as e:
        if new is not None:
            hold(new, rel, f"no se pudo escribir en el host ({e})")
        else:
            alerts.append(f"{rel}: no se pudo borrar en el host ({e})")


def _framework_copy(dst: Path) -> Path:
    """The sandbox mounts its own copy of the framework: when the repo being worked on IS agentic-dev, /work and the
    mounted guard must not be the same files."""
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    shutil.copytree(PKG_ROOT / "agentic_dev", dst / "agentic_dev", ignore=ignore)
    shutil.copytree(PKG_ROOT / "hermes", dst / "hermes", ignore=ignore)
    return dst


def _chmod_retry(func, path, _exc) -> None:
    """rmtree onerror: git objects (and Windows read-only files) need write permission to be removed."""
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)  # clears the read-only bit (Windows), owner-only
        func(path)
    except OSError:
        pass


def _remove(d: Path, tries: int = 5) -> bool:
    """Docker Desktop releases a bind mount's handles a moment after the container exits: retry, then give up
    (the next run prunes it)."""
    target = "\\\\?\\" + str(d.resolve()) if os.name == "nt" else d  # paths past MAX_PATH (synced plugin caches)
    for i in range(tries):
        shutil.rmtree(target, onerror=_chmod_retry)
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
    git = cwd / ".git"
    if git.is_file():
        print("aviso: el repo es un worktree de git (.git es un archivo): git no funciona dentro del contenedor",
              file=sys.stderr)
    work = STATE_DIR / "isolation" / f"{run_id}-work"  # .deadline next to the tree, never inside /work
    try:
        manifest, deps = make_staging(cwd, work / "tree")
    except (OSError, IsolationError, subprocess.SubprocessError) as e:
        _remove(work)
        raise IsolationError(f"no se pudo copiar el repo al sandbox: {e}") from None
    (work / ".deadline").write_text(str(time.time() + timeout + 900), encoding="utf-8")
    cfg = STATE_DIR / "isolation" / run_id
    cfg.mkdir(parents=True)
    (cfg / ".deadline").write_text(str(time.time() + timeout + 900), encoding="utf-8")
    if not tokens:
        try:
            _access_only_copy(cred, cfg / ".credentials.json", timeout)
        except IsolationError:
            _remove(cfg)
            _remove(work)
            raise
    settings = STATE_DIR / "isolation" / f"{run_id}.settings.json"  # mounted read-only: the worker cannot edit its hooks
    settings.write_text(json.dumps(hook_settings("/opt/agentic-dev"), indent=2), encoding="utf-8")
    fw = _framework_copy(cfg.with_name(f"{run_id}-fw"))
    (fw / ".deadline").write_text(str(time.time() + timeout + 900), encoding="utf-8")
    name = f"agentic-worker-{run_id}"
    uid, gid = (os.getuid(), os.getgid()) if os.name != "nt" else (1000, 1000)
    argv = [docker, "run", "--rm", "-i", "--name", name, "--init",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
            "--memory", "4g", "--cpus", "2",
            # root fs read-only; writable scratch in RAM only
            "--read-only", "--tmpfs", "/tmp:exec,mode=1777", "--tmpfs", f"/home/node:uid={uid},gid={gid},mode=0700",
            "-v", f"{work / 'tree'}:/work", "-w", "/work",
            *(["-v", f"{git}:/work/.git:ro"] if git.is_dir() else []),
            *[a for d in deps for a in ("-v", f"{cwd / d}:/work/{d}:ro")],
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

    def stop() -> None:
        try:  # the container must be gone before its tree is read back
            subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass

    def cleanup() -> list[str]:
        stop()
        _remove(cfg)
        _remove(fw)
        settings.unlink(missing_ok=True)
        try:
            alerts = apply_back(cwd, work / "tree", manifest, deps, STATE_DIR / "quarantine" / run_id)
        except OSError as e:  # never lose the worker's work: keep the copy
            alerts = [f"no se pudieron traer los cambios del sandbox ({e}); la copia quedó en {work / 'tree'}"]
        else:
            _remove(work)
        for a in alerts:
            print(f"ALERTA sandbox: {a}", file=sys.stderr)
        return alerts

    return Plan(argv, env, cwd, cleanup, stop)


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
