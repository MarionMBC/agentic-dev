"""Claude Code workers for agentic-dev: `claude -p` on the claudecp profile, Opus 5.5 by default.

Hermes orchestrates; heavy work (implementation, review, architecture, security review) is handed to a
headless Claude Code run. The worker runs unattended (permissions skipped) but the same HARD_DENY list
as the Hermes guard is enforced through a PreToolUse hook (`agentic-dev claude-hook`).
"""
from __future__ import annotations

import importlib.util
import json
import re
import os
import subprocess
import sys
import time
from pathlib import Path

from .util import now_iso, redact, safe_write, which

PKG_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path.home() / ".agentic-dev"
WORKERS_LOG = STATE_DIR / "workers.jsonl"


def claude_profile_dir(environ: dict | None = None) -> Path:
    """Perfil claudecp: env AGENTIC_DEV_CLAUDE_CONFIG_DIR; por defecto ~/.claude-otros (compatibilidad)."""
    val = str((os.environ if environ is None else environ).get("AGENTIC_DEV_CLAUDE_CONFIG_DIR") or "").strip()
    return Path(val).expanduser() if val else Path.home() / ".claude-otros"


CLAUDE_PROFILE_DIR = claude_profile_dir()  # = alias claudecp

MODELS = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
}
DEFAULT_MODEL = "opus"

AUTONOMY_PROMPT = """Eres un trabajador de agentic-dev en MODO AUTÓNOMO, lanzado por un orquestador (Hermes). Nadie va a
responder preguntas: NO pidas confirmación ni te detengas a esperar decisiones del usuario. Las reglas de
CLAUDE.md que dicen "PARAR y preguntar" / "presentar al usuario y esperar" quedan sustituidas por: decide tú con el
mejor criterio (la opción más segura y reversible), deja la decisión y su motivo por escrito en tu respuesta final, y sigue.
No dejes hallazgos "solo reportados" ni "pendientes de decisión del usuario": si está en tu encargo o es necesario para
cumplirlo, arréglalo con tests; lo que de verdad quede fuera, entrégalo como lista accionable (archivo:línea + fix exacto)
para que el orquestador lo asigne. YouTrack, ramas, merges y deploys los gestiona el orquestador salvo que el encargo diga lo contrario.
Prohibido siempre (el hook lo bloquea): borrar una base de datos completa, borrar un repositorio, force-push a
main/master/dev_qa/develop/staging/QA, imprimir secretos (.env, keys), modificar el guard o la politica de agentic-dev. No reintentes con variantes si algo queda bloqueado.
No dejes basura: todo ambiente que levantes (contenedor, proyecto compose, servidor en background, worktree, carpeta de
datos) se registra al crearlo con `agentic-dev env add <TASK> <tipo> <ref>` (se borra solo al cerrar la tarea); scripts,
sondas y archivos de un solo uso van en un directorio temporal, nunca en el repo, y se borran al terminar.
Trabaja con evidencia: corre los tests/linters que correspondan y reporta su salida real.
Respuesta final: RESULTADO (hecho/parcial/fallido) · archivos tocados · evidencia (comandos + resultado) · decisiones tomadas · riesgos."""


class WorkerError(Exception):
    pass


def resolve_model(name: str | None) -> str:
    name = (name or DEFAULT_MODEL).strip()
    if "fable" in name.lower():
        raise WorkerError("los modelos Fable no se usan en agentic-dev (política del usuario)")
    return MODELS.get(name.lower(), name)


def _load_guard():
    spec = importlib.util.spec_from_file_location("agentic_dev_guard", PKG_ROOT / "hermes" / "plugins" / "agentic-dev" / "guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hook_main(stdin_text: str) -> int:
    """Claude Code PreToolUse hook: exit 2 + stderr blocks the tool call."""
    try:
        data = json.loads(stdin_text or "{}")
    except json.JSONDecodeError:
        return 0
    tool = data.get("tool_name", "")
    inp = data.get("tool_input") or {}
    guard = _load_guard()
    deny = guard.worker_deny(tool, inp)
    if deny:
        pass
    elif tool in ("Bash", "PowerShell"):
        deny = guard.hard_deny("terminal", {"command": inp.get("command", "")})
        if not deny:
            hit = guard.classify("terminal", {"command": inp.get("command", "")})
            if hit and hit[0] == "read-secrets":
                deny = hit
    elif tool in ("Read", "Grep", "Glob"):
        path = str(inp.get("file_path") or inp.get("path") or "")
        hit = guard.classify("read_file", {"path": path})
        if not hit and tool != "Read":
            # a search whose tree contains a Claude config dir, or filtered to a secret file name, reads the secret
            filt = str((inp.get("pattern") if tool == "Glob" else inp.get("glob")) or "")
            root = re.split(r"[*?\[{]", filt.replace("\\", "/"), maxsplit=1)[0].rsplit("/", 1)[0] if tool == "Glob" else ""
            if _covers_config_dir(path) or (root and _covers_config_dir(root)) or _SECRET_FILTER.search(filt):
                hit = ("read-secrets", path or filt)
        if hit:
            deny = hit
    elif tool.startswith("mcp__"):
        # tool name (mcp__dokploy__application-delete) and any URL/command inside the arguments
        deny = guard.hard_deny(tool, inp) or guard.hard_deny("terminal", {"command": json.dumps(inp, ensure_ascii=False)})
    if deny:
        try:
            sys.stderr.write(f"agentic-dev: PROHIBIDO [{deny[0]}] → {deny[1]}. No reintentes con variantes.\n"
                             .encode("utf-8", "backslashreplace").decode("utf-8", "replace"))
        except Exception:
            pass
        return 2  # block even if the message could not be written
    return 0


_SECRET_FILTER = re.compile(r"(^|[*/{,])\.(env(?![\w-])(?!\.(example|sample|template|dist)\b)|cred)", re.I)


def _config_dirs() -> list[str]:
    dirs = [os.environ.get(k, "") for k in ("CLAUDE_CONFIG_DIR", "AGENTIC_DEV_CLAUDE_CONFIG_DIR")]
    home = Path.home()
    try:
        dirs += [str(p) for p in home.glob(".claude*") if p.is_dir()]
    except OSError:
        pass
    dirs += [str(home / ".claude"), "/home/node/.claude"]
    return [_norm_path(d) for d in dirs if d]


def _norm_path(p: str) -> str:
    import posixpath
    p = os.path.expanduser(p).replace("\\", "/")
    return posixpath.normpath(p).lower() if os.name == "nt" else posixpath.normpath(p)


def _covers_config_dir(path: str) -> bool:
    """True when a search rooted at `path` reaches a Claude config dir's top level, where .credentials.json lives:
    the dir itself or any ancestor (/, /home, ~). Its subdirs (commands/, skills/) stay searchable; relative paths
    resolve against cwd (the repo)."""
    if not path:
        return False
    rooted = re.match(r"^([\\/~]|[A-Za-z]:)", path)  # POSIX-rooted paths count too (Windows 3.13+ isabs says no)
    p = _norm_path(path if rooted else os.path.join(os.getcwd(), path))
    return any(p == d or d.startswith(p.rstrip("/") + "/") for d in _config_dirs())


def _settings_file() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    exe = which("agentic-dev") or "agentic-dev"
    settings = {
        "hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell|Read|Grep|Glob|Write|Edit|MultiEdit|NotebookEdit|mcp__.*",
                                  "hooks": [{"type": "command", "command": f'"{exe}" claude-hook', "timeout": 20}]}]},
        "permissions": {"deny": ["Bash(gh repo delete:*)", "Bash(dropdb:*)", "Bash(rm -rf .git:*)",
                                 "Bash(git push --force origin main:*)", "Bash(git push --force origin dev_qa:*)",
                                 "Bash(git push --force origin develop:*)", "Bash(git push -f origin main:*)",
                                 "Bash(git push -f origin dev_qa:*)", "Bash(git push -f origin develop:*)",
                                 "Bash(git push --force origin staging:*)", "Bash(git push -f origin staging:*)",
                                 "Bash(git push --force origin QA:*)", "Bash(git push -f origin QA:*)",
                                 "Bash(git push --force origin master:*)", "Bash(git push -f origin master:*)"]},
    }
    f = STATE_DIR / "claude-worker-settings.json"
    f.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return f


# V2: veredicto estructurado para roles que juzgan (review, security, visual-qa). `claude -p --json-schema` valida la
# salida contra el schema y la entrega en `structured_output`: el orquestador ya no interpreta texto libre.
VERDICT_SCHEMA = {
    "type": "object",
    "required": ["verdict", "summary", "findings"],
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["severity", "file", "issue"],
            "properties": {"severity": {"type": "string", "enum": ["blocker", "major", "minor", "nit"]},
                           "file": {"type": "string"}, "line": {"type": ["integer", "null"]},
                           "issue": {"type": "string"}, "fix": {"type": "string"}}}},
    },
}


def claude_args(model: str, max_turns: int | None, extra_dirs: list[str] | None = None, verdict: bool = False,
                max_budget_usd: float | None = None, tools: str | None = None) -> list[str]:
    """Flags for `claude -p` (no executable, no --settings): shared by host and isolated workers."""
    cmd = ["-p", "--model", model, "--output-format", "json", "--dangerously-skip-permissions",
           "--append-system-prompt", AUTONOMY_PROMPT]
    if max_turns:
        cmd += ["--max-turns", str(max_turns)]
    if tools:  # a role that only looks: no shell, no writing, no MCP servers
        cmd += ["--tools", tools, "--strict-mcp-config"]
    if verdict:
        cmd += ["--json-schema", json.dumps(VERDICT_SCHEMA, separators=(",", ":"))]
    if max_budget_usd:
        cmd += ["--max-budget-usd", f"{max_budget_usd:g}"]
    for d in extra_dirs or []:
        cmd += ["--add-dir", d]
    return cmd


def build_command(prompt: str, model: str, max_turns: int | None, extra_dirs: list[str] | None = None,
                  verdict: bool = False, max_budget_usd: float | None = None, tools: str | None = None) -> list[str]:
    exe = which("claude")
    if not exe:
        raise WorkerError("`claude` no está en PATH")
    # El encargo va por stdin (run_worker), nunca por argv: limite de 32767 de CreateProcess en Windows y
    # visibilidad en la lista de procesos. `prompt` se conserva en la firma por compatibilidad.
    return [exe, *claude_args(model, max_turns, extra_dirs, verdict, max_budget_usd, tools), "--settings", str(_settings_file())]


def worker_env(base: dict) -> dict:
    """Entorno del worker. Perfil por defecto: claudecp (CLAUDE_CONFIG_DIR=CLAUDE_PROFILE_DIR,
    env AGENTIC_DEV_CLAUDE_CONFIG_DIR o ~/.claude-otros).
    Con AGENTIC_DEV_CLAUDE_PROFILE=claude se usa el perfil estándar (~/.claude): se QUITA
    CLAUDE_CONFIG_DIR, también si venía heredado del proceso padre (Hermes lo reinyecta)."""
    env = {**base, "CLAUDE_CONFIG_DIR": str(CLAUDE_PROFILE_DIR), "AGENTIC_DEV_AUTONOMY": "full"}
    if str(base.get("AGENTIC_DEV_CLAUDE_PROFILE", "claudecp")).strip().lower() == "claude":
        env.pop("CLAUDE_CONFIG_DIR", None)
    return env


def kill_tree(pid: int) -> None:
    """Mata el proceso y TODOS sus hijos (claude -> bash -> git/php/curl...)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=60)
        else:
            import signal
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        pass


def _run(cmd: list[str], cwd: Path, env: dict, prompt: str, timeout: int,
         on_timeout=None) -> tuple[int, str, str]:
    try:
        p = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt",
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
    except OSError as e:  # p. ej. WinError 206 o binario ausente: resultado de error, sin traceback
        return 127, "", f"no se pudo lanzar el worker: {e}"
    try:
        out, err = p.communicate(input=prompt, timeout=timeout)
        return p.returncode, out or "", err or ""
    except BaseException as e:  # timeout, Ctrl+C or a crash: never leave the sandbox (or wsl.exe) running
        if on_timeout:  # the sandbox (container) outlives its client process: stop it first
            try:
                on_timeout()
            except Exception:
                pass
        kill_tree(p.pid)
        try:
            p.communicate(timeout=30)
        except Exception:
            pass
        if not isinstance(e, subprocess.TimeoutExpired):
            raise
        return 124, "", f"TIMEOUT tras {timeout}s (arbol de procesos terminado)"


def _report(path: Path, text: str, cwd: Path, isolation: str, rec: dict) -> None:
    """Task-dir report: never through a symlink after an isolated run (the sandbox controlled the repo); a failed
    write never loses the (paid) result."""
    try:
        safe_write(path, text, root=_root_of(path, cwd), refuse_links=isolation != "none")
    except OSError as e:
        rec.setdefault("report_errors", []).append(f"{path.name}: {e}")
        print(f"aviso: no se escribió {path.name}: {e}", file=sys.stderr)


def _root_of(path: Path, cwd: Path) -> Path | None:
    """The repo root that bounds the symlink check, when `path` lives inside it."""
    try:
        Path(path).resolve().relative_to(Path(cwd).resolve())
        return Path(cwd)
    except ValueError:
        return None


def run_worker(prompt: str, cwd: Path, model: str | None = None, max_turns: int | None = None,
               timeout: int = 3600, task_dir: Path | None = None, label: str = "worker", verdict: bool = False,
               max_budget_usd: float | None = None, isolation: str = "none", wsl_distro: str | None = None,
               tools: str | None = None) -> dict:
    mid = resolve_model(model)
    label = re.sub(r"[^\w-]", "_", label or "") or "worker"  # used in file names inside the task dir
    start = time.time()
    alerts: list[str] = []
    if isolation == "none":
        cmd = build_command(prompt, mid, max_turns, verdict=verdict, max_budget_usd=max_budget_usd, tools=tools)
        code, out, err = _run(cmd, cwd, worker_env(os.environ), prompt, timeout)
    else:
        from . import isolation as iso
        args = claude_args(mid, max_turns, verdict=verdict, max_budget_usd=max_budget_usd, tools=tools)
        try:
            pl = iso.plan(isolation, args, cwd, CLAUDE_PROFILE_DIR, timeout, wsl_distro,
                          task=task_dir.name if task_dir else None)
        except iso.IsolationError as e:
            raise WorkerError(str(e)) from e
        try:  # host deadline a bit past the in-sandbox `timeout`; _run stops the sandbox on timeout/Ctrl+C/crash
            code, out, err = _run(pl.argv, pl.cwd, pl.env, prompt, timeout + 90, on_timeout=pl.on_timeout)
        finally:
            alerts = pl.cleanup() or []
    secs = round(time.time() - start, 1)
    parsed: dict = {}
    try:
        parsed = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    except (json.JSONDecodeError, IndexError):
        parsed = {}
    structured = parsed.get("structured_output") if verdict else None
    result_text = redact(str(parsed.get("result") or out or err))
    if isinstance(structured, dict):
        result_text = redact(json.dumps(structured, ensure_ascii=False, indent=2))
    rec = {"at": now_iso(), "cwd": str(cwd), "label": label, "model": mid, "exit_code": code,
           "is_error": bool(parsed.get("is_error")) or code != 0, "seconds": secs,
           "cost_usd": parsed.get("total_cost_usd"), "turns": parsed.get("num_turns"),
           "session_id": parsed.get("session_id"), "prompt": redact(prompt[:300]), "isolation": isolation,
           "task": (m.group(0) if task_dir and (m := re.match(r"TASK-\d+", task_dir.name)) else None)}
    if alerts:
        rec["sandbox_alerts"] = alerts
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with WORKERS_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if task_dir:
        n = len(list(task_dir.glob("claude-*.md"))) + 1
        _report(task_dir / f"claude-{n:02d}-{label}.md",
                   f"# Worker Claude · {label}\n\n- modelo: `{mid}`\n- exit: {code} · {secs}s · turnos {rec['turns']} · "
                   f"costo {rec['cost_usd']}\n- sesión: `{rec['session_id']}`\n\n## Encargo\n\n{redact(prompt)}\n\n"
                f"## Resultado\n\n{result_text}\n"
                + ("\n## Alertas del sandbox (cambios no aplicados)\n\n" + "\n".join(f"- {a}" for a in alerts) + "\n"
                   if alerts else ""), cwd, isolation, rec)
    rec["result"] = result_text
    if verdict:
        v = structured.get("verdict") if isinstance(structured, dict) else None
        rec["verdict"] = v if v in ("PASS", "FAIL") else None
        if task_dir and isinstance(structured, dict):
            _report(task_dir / f"verdict-{label}.json", redact(json.dumps(structured, ensure_ascii=False, indent=2)),
                    cwd, isolation, rec)
        if rec["verdict"] is None:
            rec["is_error"] = True  # sin veredicto válido no hay PASS implícito
    if code != 0 and not parsed:
        rec["stderr"] = redact(err[-2000:])
    return rec
