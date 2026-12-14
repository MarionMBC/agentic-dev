"""Shared helpers: secret redaction, command execution, paths."""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
import subprocess
from pathlib import Path

# Patterns for values that must never land in reports/artifacts.
_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|token|passw(or)?d|bearer|authorization|private[_-]?key|client[_-]?secret)"
               r"(\s*[:=]\s*|\s+)([\"']?)([^\s\"',;]{6,})"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
               r"|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{16,}"
               r"|perm:[A-Za-z0-9._=-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]


def redact(text: str) -> str:
    if not text:
        return text
    text = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}***REDACTED***", text)
    text = _SECRET_PATTERNS[1].sub(lambda m: m.group(0)[:4] + "***REDACTED***", text)
    text = _SECRET_PATTERNS[2].sub("***REDACTED PRIVATE KEY***", text)
    return text


def is_link_like(p: Path) -> bool:
    """A symlink, or on Windows any reparse point (junctions, which Path.is_symlink() does not report)."""
    import stat as _stat
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    return _stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def safe_write(path: Path, text: str | bytes, root: Path | None = None, refuse_links: bool = True) -> None:
    """Write `text` to `path` never following a symlink: a sandboxed worker controls the repo (and .agent/) and could
    plant `report.md -> ~/.bashrc` for the host to write through. Refuses symlinks on the path (from `root` down) and
    replaces the target atomically (os.replace swaps the name, it does not write through a link)."""
    import tempfile
    path = Path(path)
    parts = [path, *path.parents]
    if root is not None:
        root = Path(root)
        try:
            path.relative_to(root)
        except ValueError:
            raise OSError(f"fuera de {root}: {path}") from None
        parts = [p for p in parts if p == root or root in p.parents]
    for p in parts if refuse_links else []:
        if is_link_like(p):
            raise OSError(f"symlink o junction en la ruta, no se escribe: {p}")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8") if isinstance(text, str) else text)
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(tmp, 0o666 & ~mask)  # mkstemp creates 0600: keep the permissions a plain write would give
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today() -> str:
    return _dt.date.today().isoformat()


def which(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    # common per-user install locations on Windows
    home = Path.home()
    for cand in (home / "go" / "bin" / f"{name}.exe", home / ".local" / "bin" / f"{name}.exe",
                 home / ".local" / "bin" / name):
        if cand.exists():
            return str(cand)
    return None


def run(cmd: str | list[str], cwd: Path | str, timeout: int = 900, env: dict | None = None) -> dict:
    """Run a command; never raises. Returns exit code, duration and redacted output tail."""
    start = _dt.datetime.now()
    shell = isinstance(cmd, str)
    try:
        p = subprocess.run(cmd, cwd=str(cwd), shell=shell, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env={**os.environ, **(env or {}), "CI": "1", "FORCE_COLOR": "0", "NO_COLOR": "1"})
        code, out = p.returncode, (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
    except subprocess.TimeoutExpired as e:
        code, out = 124, f"TIMEOUT after {timeout}s\n{(e.stdout or '')!s}"
    except FileNotFoundError as e:
        code, out = 127, f"command not found: {e}"
    dur = (_dt.datetime.now() - start).total_seconds()
    out = redact(out)
    return {"cmd": cmd if shell else " ".join(cmd), "exit_code": code, "seconds": round(dur, 1),
            "ok": code == 0, "output_tail": "\n".join(out.strip().splitlines()[-60:])}


def find_root(start: Path | None = None) -> Path:
    """Nearest ancestor containing .agent/ or .git, else cwd."""
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".agent").is_dir():
            return cand
    for cand in [p, *p.parents]:
        if (cand / ".git").exists():
            return cand
    return p


def kill_tree(p: subprocess.Popen) -> None:
    """Terminate a process and all its children (dev servers, npx → node → Chrome)."""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        import signal
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
