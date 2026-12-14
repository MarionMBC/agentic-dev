"""Temporary environments: what a task spins up is torn down once the task is DONE, and what agentic-dev creates for
itself (scanner scratch dirs, old worker images, expired quarantine) never piles up.

Nothing is deleted by guesswork: a task environment is removed only if it was registered (`agentic-dev env add`) and
is still the same thing it was then (a dir lives under the system temp dir or <repo>/.agent/tmp and holds no git
repository; a process keeps its start time; a docker resource keeps its id), and `clean` only touches agentic-dev's
own unmistakable leftovers. Docker volumes are never removed (the guard's
docker-volume-loss rule holds in every mode): a compose project goes down without -v and its volumes are reported."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from . import taskstate
from .util import is_link_like, now_iso, which

STATE_DIR = Path.home() / ".agentic-dev"
KINDS = ("container", "network", "compose", "image", "worktree", "dir", "process")  # no "volume": never deleted
QUARANTINE_DAYS = 14
_MKDTEMP = re.compile(r"^tmp[a-z0-9_]{8}$")
_WALK_LIMIT = 100_000  # entries inspected looking for a nested .git before refusing as "too big to verify"


class CleanupError(Exception):
    pass


# ------------------------------------------------------------------ safety
def _long(path: str) -> str:
    """Windows 8.3 short names (MARIO~1) expanded, so abspath and resolve() compare equal."""
    if os.name != "nt":
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetLongPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


def _known_local_appdata() -> str | None:
    """%LOCALAPPDATA% from the shell's known folder, not from an environment variable the caller controls."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]
    fid = GUID(0xF1B32785, 0x6FBA, 0x4FCF, (ctypes.c_ubyte * 8)(0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91))
    out = ctypes.c_wchar_p()
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) != 0:
            return None
        return out.value
    except (OSError, AttributeError):
        return None
    finally:
        if out:
            ctypes.windll.ole32.CoTaskMemFree(out)


def _system_temp_roots() -> list[Path]:
    """Fixed temp roots, not TEMP/TMP/TMPDIR (whoever runs the command controls those)."""
    if os.name == "nt":  # the user's own temp only: SystemRoot\Temp is shared with other local users
        local = _known_local_appdata()
        cands = [Path(local) / "Temp"] if local else []
    else:
        cands = [Path("/tmp"), Path("/var/tmp"), Path("/var/folders"), Path("/private/var/folders")]
    home = Path.home().resolve()
    out = []
    for c in cands:
        try:
            r = c.resolve()
        except OSError:
            continue
        if r.is_dir() and r != Path(r.anchor) and r != home and r not in home.parents:
            out.append(r)
    return out


def allowed_dir_roots(root: Path) -> list[Path]:
    return [*_system_temp_roots(), (root / ".agent" / "tmp").resolve()]


def _is_repo_dir(d: Path, names: list[str]) -> bool:
    low = {x.lower() for x in names}
    return ".git" in low or ({"head", "objects", "refs"} <= low and (d / "objects").is_dir())  # bare repo


def _has_git(r: Path) -> str | None:
    n, unreadable = 0, []
    for dirpath, dirnames, filenames in os.walk(r, followlinks=False, onerror=unreadable.append):
        if unreadable:
            return f"hay subcarpetas que no se pueden leer ({unreadable[0]}): no se puede verificar"
        if _is_repo_dir(Path(dirpath), dirnames + filenames):
            return f"contiene un repositorio git ({dirpath})"
        n += len(dirnames) + len(filenames)
        if n > _WALK_LIMIT:
            return "demasiado grande para verificar que no contenga un repositorio"
    if unreadable:  # the last dir walked (or the top one) could not be read: no further iteration reports it
        return f"hay subcarpetas que no se pueden leer ({unreadable[0]}): no se puede verificar"
    return None


def _unsafe_dir(p: Path, root: Path) -> str | None:
    """Why `p` must never be removed as a task environment (None = it may). Allow-list: strictly below the system temp
    dir or <repo>/.agent/tmp, reached without links, holding no git repository at any depth."""
    raw = str(p)
    if raw.startswith(("\\\\", "//")):
        return "ruta UNC o \\\\?\\ no permitida"
    if any(part.lower() == ".git" for part in p.parts):
        return "es parte de un repositorio git (.git)"
    if is_link_like(p):
        return "es un symlink o junction"
    try:
        r = p.resolve()
    except OSError as e:
        return f"no se pudo resolver: {e}"
    if os.path.normcase(str(r)) != os.path.normcase(_long(os.path.abspath(p))):
        return "la ruta pasa por un symlink o junction"
    agent_tmp = (root / ".agent" / "tmp").resolve()
    if root.resolve() in r.parents and agent_tmp not in r.parents:
        return "es una carpeta del repo (solo se permite .agent/tmp)"
    if not any(base in r.parents for base in allowed_dir_roots(root)):
        roots = ", ".join(str(x) for x in _system_temp_roots())
        return f"solo se registran carpetas dentro del temporal del sistema ({roots}) o de .agent/tmp del repo"
    if hasattr(os, "getuid") and r.exists() and os.lstat(r).st_uid != os.getuid():
        return "no es del usuario actual"
    home, repo, state = Path.home().resolve(), root.resolve(), STATE_DIR.resolve()
    if r == Path(r.anchor) or r == home or r == state or r in home.parents:
        return "es la raíz de una unidad, el home o ~/.agentic-dev"
    if r == repo or r in repo.parents:
        return "es el repo o una carpeta que lo contiene"
    if state in r.parents and r.parent == state:
        return "es una carpeta de estado de agentic-dev"
    return _has_git(r) if r.is_dir() else None


def _is_worktree_of(root: Path, p: Path) -> bool:
    git = which("git")
    if not git:
        return False
    r = subprocess.run([git, "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    paths = [Path(x[len("worktree "):]).resolve() for x in r.stdout.splitlines() if x.startswith("worktree ")]
    # the first entry is the main working tree: never a removable environment
    return p.resolve() in paths[1:]


def validate(root: Path, kind: str, ref: str) -> None:
    if kind not in KINDS:
        raise CleanupError(f"tipo inválido {kind!r}: {', '.join(KINDS)}")
    if not ref.strip():
        raise CleanupError("referencia vacía")
    if kind in ("dir", "worktree"):
        p = Path(ref)
        if not p.is_absolute():
            raise CleanupError("dir/worktree: ruta absoluta")
        why = _unsafe_dir(p, root) if kind == "dir" else (
            None if _is_worktree_of(root, p) else "no es un worktree secundario de este repo")
        if why:
            raise CleanupError(f"{ref}: {why}")
    elif kind == "process":
        if not re.fullmatch(r"[0-9]{1,10}", ref) or not 1 < int(ref) <= 0xFFFFFFFF:
            raise CleanupError("process: PID numérico (ni 0, ni 1)")
        if int(ref) in _ancestors(os.getpid()):
            raise CleanupError("process: es esta sesión o uno de sus procesos padre (shell, agente)")
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@-]*", ref):
        raise CleanupError(f"{kind}: nombre docker inválido {ref!r}")


# ------------------------------------------------------------------ registry
def _proc_start(pid: int) -> str | None:
    """Start time of a live process (None = no such process): a PID is recycled, a start time is not."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        if not 0 < pid <= 0xFFFFFFFF:
            return None
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:  # 259: STILL_ACTIVE
                return None
            return str((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime)
        finally:
            k32.CloseHandle(h)
    stat = Path(f"/proc/{pid}/stat")
    if stat.parent.parent.is_dir() and Path("/proc/self").exists():
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            return None if fields[0] in ("Z", "X") else fields[19]  # zombie = dead; field 22: starttime
        except (OSError, IndexError):
            return None
    code, out = _stdout(["ps", "-o", "lstart=", "-p", str(pid)], 30)
    return out.strip() if code == 0 and out.strip() else None


def _process_table() -> dict[int, int]:
    """pid -> parent pid of every process."""
    table: dict[int, int] = {}
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PE(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_wchar * 260)]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return table
        try:
            e = PE()
            e.dwSize = ctypes.sizeof(PE)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                table[e.th32ProcessID] = e.th32ParentProcessID
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return table
    if Path("/proc/self/stat").exists():
        for d in Path("/proc").iterdir():
            if d.name.isdigit():
                try:
                    table[int(d.name)] = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
                except (OSError, IndexError, ValueError):
                    pass
        return table
    code, out = _stdout(["ps", "-A", "-o", "pid=,ppid="], 30)
    for line in out.splitlines() if code == 0 else []:
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = int(parts[1])
    return table


def _ancestors(pid: int) -> set[int]:
    table, out = _process_table(), {pid}
    for _ in range(64):
        pid = table.get(pid, 0)
        if pid <= 0 or pid in out:
            break
        out.add(pid)
    return out


def _start_key(start: str | None) -> int | None:
    return int(start) if start and start.isdigit() else None


def _descendants(pid: int, start: str) -> list[tuple[int, str | None]]:
    """(pid, start time) of children, grandchildren…, deepest first, each born after its own parent (a reused PPID
    does not make a stranger a child)."""
    table = _process_table()
    out: list[tuple[int, str | None]] = []
    seen, frontier = {pid}, [(pid, start)]
    while frontier:
        nxt = []
        for parent, pstart in frontier:
            base = _start_key(pstart)
            for child, ppid in table.items():
                if ppid != parent or child in seen:
                    continue
                cstart = _proc_start(child)
                born = _start_key(cstart)
                if base is not None and (born is None or born < base):
                    continue
                seen.add(child)
                out.append((child, cstart))
                nxt.append((child, cstart))
        frontier = nxt
    return out[::-1]


def _terminate(pid: int, start: str | None) -> str | None:
    """Terminate `pid` only if it is still the process born at `start` (None = done or gone). On Windows the check
    and the kill go through one handle: the PID cannot be reused in between."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1001, False, pid)  # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None  # gone, or not ours to touch
        try:
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            if start is not None and str((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime) != start:
                return None  # another process now
            if not k32.TerminateProcess(h, 1):
                err = ctypes.get_last_error()
                return None if err in (5,) else f"TerminateProcess falló ({err})"
            return None
        finally:
            k32.CloseHandle(h)
    if start is not None and _proc_start(pid) != start:
        return None
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    except OSError as e:
        return str(e)
    return None


def _stdout(args: list[str], timeout: int = 60) -> tuple[int, str]:
    """Like _run but only stdout: a warning docker prints on stderr must never become an identity."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def _docker_identity(kind: str, ref: str) -> str | None:
    """Id of the docker resource now behind `ref` (None = it does not exist). A compose project: its working dir and
    its container ids (a later `up` that recreates the containers keeps the working dir)."""
    docker = which("docker")
    if not docker:
        raise CleanupError("docker no está en el PATH")
    if kind == "compose":
        code, out = _stdout([docker, "ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={ref}",
                             "--format", '{{.ID}} {{.Label "com.docker.compose.project.working_dir"}}'])
        rows = [x.split(" ", 1) for x in out.splitlines() if x.strip()] if code == 0 else []
        if not rows:
            return None
        wd = sorted({r[1].strip() for r in rows if len(r) > 1 and r[1].strip()})
        return (wd[0] if len(wd) == 1 else "") + "|" + ",".join(sorted(r[0] for r in rows))
    sub = {"container": ["container", "inspect"], "network": ["network", "inspect"], "image": ["image", "inspect"]}[kind]
    code, out = _stdout([docker, *sub, "-f", "{{.Id}}", ref])
    return out.strip() if code == 0 and out.strip() else None


def _dir_identity(p: Path) -> str | None:
    """Device and file id: a dir deleted and recreated at the same path (or a state.json pointing elsewhere) differs."""
    try:
        s = os.lstat(p)
    except OSError:
        return None
    return f"{s.st_dev}:{s.st_ino}" if s.st_ino else None


def _identity(kind: str, ref: str) -> str | None:
    if kind == "process":
        return _proc_start(int(ref))
    if kind in ("container", "network", "image", "compose"):
        return _docker_identity(kind, ref)
    return _dir_identity(Path(ref))


def _same(kind: str, now: str, then: str) -> bool:
    if kind != "compose":
        return now == then
    ids_now = now.partition("|")[2]
    ids_then = then.partition("|")[2]
    return not set(ids_now.split(",")).isdisjoint(ids_then.split(","))  # the user's own `up` in that dir: other ids


def add(root: Path, task_id: str, kind: str, ref: str, keep: bool = False, note: str = "") -> dict:
    if kind in ("dir", "worktree") and Path(ref).is_absolute() and not ref.startswith(("\\\\", "//")):
        ref = _long(os.path.abspath(ref))  # 8.3 short names (C:\\Users\\RUNNER~1) stored expanded
    validate(root, kind, ref)
    ident = _identity(kind, ref)
    if not ident:
        raise CleanupError(f"{kind} {ref} no existe: regístralo justo después de crearlo")
    st = taskstate.load(root, task_id)
    envs = st.setdefault("temp_envs", [])
    for e in envs:
        if e["kind"] == kind and e["ref"] == ref and not e.get("cleaned_at"):
            e.update(keep=keep or e.get("keep", False), note=note or e.get("note", ""), identity=ident)
            break
    else:
        envs.append({"kind": kind, "ref": ref, "keep": keep, "note": note, "added_at": now_iso(), "identity": ident})
    taskstate.save(root, st)
    return st


def _run(args: list[str], timeout: int = 300) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, (r.stderr or r.stdout).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def _gone(out: str) -> bool:
    return bool(re.search(r"no such|not found|does not exist|no existe", out, re.I))


def _remove_dir(p: Path) -> bool:
    """Last look right before rmtree: no link at the path or on the way to it."""
    if is_link_like(p) or os.path.normcase(str(p.resolve())) != os.path.normcase(_long(os.path.abspath(p))):
        return False
    from .isolation import _remove
    return _remove(p)


def teardown(root: Path, kind: str, ref: str, identity: str | None = None) -> str | None:
    """Remove one environment. None = removed (or already gone); otherwise the error. Everything is checked again:
    state.json is a file an agent can edit, and a path, PID or docker name may now be something else."""
    if kind not in KINDS:
        return f"tipo desconocido {kind!r}"
    if kind not in ("dir", "worktree"):
        try:
            validate(root, kind, ref)
        except CleanupError as ex:
            return str(ex)
    if kind in ("dir", "worktree") and not Path(ref).exists() and not is_link_like(Path(ref)):
        if kind == "worktree":
            _run([which("git") or "git", "-C", str(root), "worktree", "prune"])
        return None  # already gone
    try:
        now = _identity(kind, ref)
    except CleanupError as ex:
        return str(ex)
    if now is None:
        return None  # already gone
    if not identity:
        return "sin identidad registrada: no se puede comprobar que sea el mismo (borrarlo a mano)"
    if not _same(kind, now, identity):
        return "ya es otro recurso con el mismo nombre/ruta/PID (recreado o ajeno): no se toca"
    if kind == "dir":
        why = _unsafe_dir(Path(ref), root)
        if why:
            return why
        return None if _remove_dir(Path(ref)) else "no se pudo borrar"
    if kind == "worktree":
        if not _is_worktree_of(root, Path(ref)):
            return "ya no es un worktree secundario de este repo"
        code, out = _run([which("git") or "git", "-C", str(root), "worktree", "remove", "--force", ref])
        return None if code == 0 else out[-300:]
    if kind == "process":  # the whole tree: `npm run dev` leaves its node child otherwise
        pid = int(ref)
        mine = _ancestors(os.getpid())
        group = None
        if os.name != "nt":
            try:  # a group leader: its group also reaches children reparented to init (double fork, dead middle)
                group = pid if os.getpgid(pid) == pid and pid != os.getpgid(0) else None
            except OSError:
                group = None
        kids = _descendants(pid, identity)
        for target, tstart in kids:
            if target not in mine:
                _terminate(target, tstart)
        err = _terminate(pid, identity)
        if err:
            return err
        for target, tstart in _descendants(pid, identity):  # a supervisor may have respawned one meanwhile
            if target not in mine:
                _terminate(target, tstart)
        if group is not None:
            try:
                os.killpg(group, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(25):  # confirm it is gone, not just signalled
            if _proc_start(pid) != identity:
                return None
            time.sleep(0.2)
        return "recibió la señal pero sigue vivo"
    docker = which("docker")
    if not docker:
        return "docker no está en el PATH"
    cmd = {"container": ["rm", "-f", ref], "network": ["network", "rm", ref], "image": ["image", "rm", ref],
           "compose": ["compose", "-p", ref, "down", "--remove-orphans"]}[kind]
    code, out = _run([docker, *cmd])
    return None if code == 0 or _gone(out) else out[-300:]


def compose_volumes(project: str) -> list[str]:
    docker = which("docker")
    if not docker:
        return []
    code, out = _run([docker, "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"], 60)
    return out.split() if code == 0 else []


def pending_lines(root: Path, task_id: str) -> list[str]:
    st = taskstate.load(root, task_id)
    return [f"· {e['kind']} {e['ref']}" for e in st.get("temp_envs", [])
            if not e.get("cleaned_at") and not e.get("keep")]


def clean_task(root: Path, task_id: str, include_keep: bool = False) -> list[str]:
    """Tear down the task's registered environments. Returns one line per environment."""
    st = taskstate.load(root, task_id)
    lines = []
    for e in st.get("temp_envs", []):
        if e.get("cleaned_at") or (e.get("keep") and not include_keep):
            continue
        try:
            err = teardown(root, str(e["kind"]), str(e["ref"]), e.get("identity"))
        except Exception as ex:  # noqa: BLE001 — a malformed entry never stops the rest from being saved
            err = f"{type(ex).__name__}: {ex}"
        if err:
            e["error"] = err
            lines.append(f"✗ {e.get('kind')} {e.get('ref')}: {err}")
        else:
            e["cleaned_at"] = now_iso()
            e.pop("error", None)
            lines.append(f"✓ {e['kind']} {e['ref']} borrado")
            vols = compose_volumes(e["ref"]) if e["kind"] == "compose" else []
            if vols:
                lines.append(f"· {e['ref']}: volúmenes conservados (agentic-dev nunca borra volúmenes; a mano si "
                             f"sobran): {', '.join(vols)}")
    taskstate.save(root, st)
    return lines


# ------------------------------------------------------------------ agentic-dev's own leftovers
def _policy_days() -> int:
    try:
        return max(1, int(json.loads((STATE_DIR / "policy.json").read_text(encoding="utf-8")).get(
            "quarantine_days", QUARANTINE_DAYS)))  # 0 would delete a concurrent run's fresh quarantine
    except (OSError, ValueError, TypeError, AttributeError):
        return QUARANTINE_DAYS


def _older(p: Path, seconds: float) -> bool:
    try:
        return time.time() - p.stat().st_mtime > seconds
    except OSError:
        return False


def expired_quarantine(days: int | None = None) -> list[Path]:
    base = STATE_DIR / "quarantine"
    days = _policy_days() if days is None else days
    return [d for d in base.iterdir() if d.is_dir() and not is_link_like(d) and _older(d, days * 86400)] \
        if base.is_dir() else []


def prune_quarantine(days: int | None = None) -> int:
    from .isolation import _remove
    return sum(1 for d in expired_quarantine(days) if _remove(d, tries=1))


def old_worker_images(current: str | None = None, min_age_days: float = 0) -> list[str]:
    docker = which("docker")
    if not docker:
        return []
    if current is None:
        from .isolation import WORKER_IMAGE as current
    code, out = _run([docker, "image", "ls", "agentic-dev-worker", "--format",
                      "{{.Repository}}:{{.Tag}}\t{{.CreatedAt}}"], 60)
    if code != 0:
        return []
    res = []
    for line in out.splitlines():
        img, _, created = line.partition("\t")
        if not img.startswith("agentic-dev-worker:") or img == current:
            continue
        if min_age_days:
            try:  # "2026-12-01 10:00:00 -0600 CST"
                ts = time.mktime(time.strptime(created[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue  # unknown age: kept
            if time.time() - ts < min_age_days * 86400:
                continue
        res.append(img)
    return res


def prune_worker_images(current: str | None = None, min_age_days: float = 7) -> list[str]:
    """After a build: remove the other worker images older than a week (a second install of another version keeps
    its fresh image instead of both rebuilding 1 GB each run); one still in use just fails and stays."""
    docker = which("docker")
    return [img for img in old_worker_images(current, min_age_days)
            if docker and _run([docker, "image", "rm", img])[0] == 0]


def stale_scanner_dirs(max_age_s: int = 3600) -> list[Path]:
    tmp = Path(tempfile.gettempdir())
    return [d for d in tmp.glob("agentic-sec-*") if d.is_dir() and not is_link_like(d) and _older(d, max_age_s)]


def stray_tmp_dirs(root: Path) -> list[Path]:
    """mkdtemp-named dirs in the repo root that git neither tracks nor ignores: scratch a script left behind."""
    git = which("git")
    cands = [d for d in root.iterdir() if d.is_dir() and _MKDTEMP.match(d.name) and not is_link_like(d)]
    if not git or not cands or _run([git, "-C", str(root), "rev-parse", "--show-toplevel"], 60)[0] != 0:
        return []  # outside a git repo nothing tells a leftover from the user's own dir
    out = []
    for d in cands:
        tracked = subprocess.run([git, "-C", str(root), "ls-files", "--", d.name], capture_output=True, text=True,
                                 timeout=60).stdout.strip()
        ignored = subprocess.run([git, "-C", str(root), "check-ignore", "-q", d.name], capture_output=True,
                                 timeout=60).returncode == 0
        if not tracked and not ignored and not (d / ".git").exists():
            out.append(d)
    return out


def merged_task_branches(root: Path) -> list[str]:
    """Local agentic/TASK-* branches of DONE tasks, already merged into their base."""
    git = which("git")
    if not git:
        return []
    out = []
    for p in sorted(taskstate.artifacts_dir(root).glob("TASK-*/state.json")):
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not st.get("branch_base"):
            from .cli import _integration_branch
            st["branch_base"] = _integration_branch(root)
        name, base = st.get("branch"), st["branch_base"]
        if st.get("state") != "DONE" or not name or not str(name).startswith("agentic/TASK-") or name == base:
            continue
        if _run([git, "-C", str(root), "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"])[0] != 0:
            continue
        if _run([git, "-C", str(root), "merge-base", "--is-ancestor", name, base])[0] == 0:
            out.append(name)
    return out


def pending_task_envs(root: Path) -> list[tuple[str, dict]]:
    out = []
    for p in sorted(taskstate.artifacts_dir(root).glob("TASK-*/state.json")):
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if st.get("state") == "DONE":
            out += [(st["id"], e) for e in st.get("temp_envs", []) if not e.get("cleaned_at") and not e.get("keep")]
    return out


def sweep(root: Path | None, apply: bool) -> list[str]:
    """`agentic-dev clean`: list (and with apply, remove) everything that is no longer used."""
    from .isolation import _remove
    lines: list[str] = []

    def act(label: str, fn) -> None:
        if not apply:
            lines.append(f"· {label}")
            return
        ok = fn()
        lines.append(f"{'✓' if ok else '✗'} {label}")

    for d in stale_scanner_dirs():
        act(f"carpeta temporal del escáner {d}", lambda d=d: _remove(d, tries=1))
    for d in expired_quarantine():
        lost = " (con trabajo de un worker que no se pudo traer: sandbox-tree)" if (d / "sandbox-tree").exists() else ""
        act(f"cuarentena vencida {d}{lost}", lambda d=d: _remove(d, tries=1))
    from .isolation import remove_entry, stale_entries
    for d in stale_entries(STATE_DIR / "isolation", 24 * 3600, at_least=True):
        lost = " (con trabajo de un worker que no se pudo traer)" if (d / ".keep").exists() else ""
        act(f"carpeta huérfana de un worker aislado {d}{lost}", lambda d=d: remove_entry(d))
    docker = which("docker")
    for img in old_worker_images():
        act(f"imagen vieja del worker {img}", lambda img=img: _run([docker, "image", "rm", img])[0] == 0)
    if root is not None:
        git = which("git") or "git"
        for b in merged_task_branches(root):
            act(f"rama mergeada {b}", lambda b=b: _run([git, "-C", str(root), "branch", "-d", b])[0] == 0)
        pending: dict[str, list[dict]] = {}
        for tid, e in pending_task_envs(root):
            pending.setdefault(tid, []).append(e)
        for tid, envs in pending.items():  # one teardown per task, its own lines
            if apply:
                lines += [f"{x[:2]}{tid}: {x[2:]}" for x in clean_task(root, tid)]
            else:
                lines += [f"· {tid}: {e['kind']} {e['ref']}" for e in envs]
        for d in stray_tmp_dirs(root):
            act(f"carpeta temporal suelta en el repo {d.name}", lambda d=d: _remove(d, tries=1))
    return lines
