"""Costs: what Claude Code and the framework's workers actually spent.

- Claude Code sessions (interactive orchestrator): `ccusage claude` (pinned, offline, Claude transcripts only — plain
  `ccusage daily` also sums Hermes/Codex) over every local profile (~/.claude*, AGENTIC_DEV_CLAUDE_CONFIG_DIR), by day
  and by session.
- A task is attributed the sessions where a tool call (Edit, Write, Bash…) names the task id together with the repo:
  merely listing `.agent/artifacts` does not count. Subagent transcripts count for their parent session. The amount is
  what those sessions spent since the task was created: an upper bound when a session also worked on other things.
- Workers (`agentic-dev claude`): ~/.agentic-dev/workers.jsonl, per task since V2.2 (`task` field).
- Not covered: the orchestrator running inside Hermes (`agentic-dev run`) — Hermes keeps no Claude transcript.
- OpenTelemetry is the real-time alternative (`agentic-dev install-claude --otel <endpoint>`); this module needs no
  collector.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
from pathlib import Path

from .quality import _npx
from .util import now_iso

CCUSAGE_PIN = "20.1.2"   # >= 7 days old when chosen (2026-12)
STATE_DIR = Path.home() / ".agentic-dev"
CACHE = STATE_DIR / "costs-cache.json"


def claude_config_dirs() -> list[Path]:
    """Every Claude Code profile with transcripts: ~/.claude*, the one in CLAUDE_CONFIG_DIR (inherited by every process
    Claude Code starts — never treated as the only one) and the workers' (AGENTIC_DEV_CLAUDE_CONFIG_DIR).
    AGENTIC_DEV_COSTS_DIRS (comma-separated) narrows the scan to exactly those."""
    only = os.environ.get("AGENTIC_DEV_COSTS_DIRS")
    if only:
        return [Path(x.strip()).expanduser() for x in only.split(",") if x.strip()]
    cands = list(Path.home().glob(".claude*"))
    for var in ("CLAUDE_CONFIG_DIR", "AGENTIC_DEV_CLAUDE_CONFIG_DIR"):
        cands += [Path(x.strip()).expanduser() for x in (os.environ.get(var) or "").split(",") if x.strip()]
    out: list[Path] = []
    for d in sorted(cands):
        if d.is_dir() and (d / "projects").is_dir() and d.resolve() not in [o.resolve() for o in out]:
            out.append(d)
    return out


_CCUSAGE_ENV = {"PATH", "PATHEXT", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
                "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "TZ", "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME", "NODE_EXTRA_CA_CERTS", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"}
_MAX_LINE = 5 * 1024 * 1024  # a transcript line bigger than this (pasted blobs) is skipped, not parsed


def _home_rx() -> re.Pattern:
    """The home directory in any spelling node may print it: / or \\ (also JSON-escaped), any case."""
    parts = [re.escape(x) for x in re.split(r"[\\/]+", str(Path.home())) if x]
    return re.compile(("[\\\\/]*" if str(Path.home()).startswith(("/", "\\")) else "") + r"[\\/]+".join(parts), re.I)


def ccusage(report: str, since: str | None = None, dirs: list[Path] | None = None, timeout: int = 300) -> dict:
    """`ccusage claude <daily|session> --json --offline`: Claude Code transcripts only, bundled prices, no network.
    {"error"} on any failure (never a partial result)."""
    dirs = dirs if dirs is not None else claude_config_dirs()
    if not dirs:
        return {"error": "sin perfiles de Claude Code con transcripts (~/.claude*/projects)"}
    npx = _npx("")
    if not npx:
        return {"error": "npx no encontrado"}
    cmd = [*npx, "-y", f"ccusage@{CCUSAGE_PIN}", "claude", report, "--json", "--offline"]
    if since:
        cmd += ["--since", since.replace("-", "")]
    # third-party npm package: only what node/npx need, never the caller's tokens
    env = {k: v for k, v in os.environ.items() if k.upper() in _CCUSAGE_ENV or k.upper().startswith("NPM_CONFIG_")}
    env.update({"CLAUDE_CONFIG_DIR": ",".join(str(d) for d in dirs),
                "DO_NOT_TRACK": "1", "CCUSAGE_TELEMETRY_DISABLED": "1"})  # belt and braces next to --offline
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:  # cwd outside any repo: a project's node_modules/.bin can't stand in for the pinned package
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env, cwd=STATE_DIR)
    except subprocess.TimeoutExpired:
        return {"error": f"ccusage timeout {timeout}s"}
    except OSError as e:
        return {"error": f"ccusage no se pudo lanzar: {e.strerror or e}"}
    try:
        data = json.loads(p.stdout.decode("utf-8", "replace")) if p.returncode == 0 else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    tail = (p.stderr or p.stdout).decode("utf-8", "replace").strip().splitlines()
    last = _home_rx().sub("~", tail[-1][:200]) if tail else "sin salida"  # ends up in published costs.md
    return {"error": f"ccusage exit {p.returncode}: {last}"}


def _transcripts(dirs: list[Path]) -> list[tuple[str, Path]]:
    """(session id, transcript) for every main and subagent transcript (<session>/subagents/*.jsonl → parent)."""
    out = []
    for d in dirs:
        for f in (d / "projects").glob("*/*.jsonl"):
            out.append((f.stem, f))
        for f in (d / "projects").glob("*/*/subagents/*.jsonl"):
            out.append((f.parent.parent.name, f))
    return out


def _norm(text: str) -> str:
    """Path text with / separators; case-folded only where paths are case-insensitive (Windows)."""
    text = text.replace("\\", "/")
    return text.lower() if os.name == "nt" else text


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _mentions_task(f: Path, task_id: bytes, repo_root: Path) -> bool:
    """A tool call (assistant tool_use input) names the task id and this repo — the repo folder as a path component in
    the input (`…/repo/…`, `~/repo`), or the call ran inside the repo (cwd). A bare word (`agentic-dev task …`), tool
    results (a `ls` listing) and plain chat don't count."""
    rx = re.compile(re.escape(task_id.decode("utf-8")) + r"(?!\d)")
    name = re.escape(_norm(repo_root.name))
    component = re.compile(r"/" + name + r"(?![\w.-])|(?<![\w.-])" + name + r"/")
    root = _norm(str(repo_root.resolve())).rstrip("/")
    with f.open("rb") as fh:
        while line := fh.readline(_MAX_LINE + 1):
            if len(line) > _MAX_LINE:  # never hold a pasted blob in memory; a task named only inside it is missed
                while line and not line.endswith(b"\n"):
                    line = fh.readline(_MAX_LINE + 1)
                continue
            if b'"tool_use"' not in line or task_id not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            content = (entry.get("message") or {}).get("content") or []
            cwd = _norm(str(entry.get("cwd") or "")).rstrip("/")
            in_repo = bool(cwd) and (cwd == root or cwd.startswith(root + "/"))
            for c in content if isinstance(content, list) else []:
                if not (isinstance(c, dict) and c.get("type") == "tool_use"):
                    continue
                texts = _strings(c.get("input"))
                if any(rx.search(t) for t in texts) and (in_repo or any(component.search(_norm(t)) for t in texts)):
                    return True
    return False


def task_sessions(task_id: str, repo_root: Path, since: _dt.datetime, dirs: list[Path]) -> list[str]:
    """Session ids (transcripts modified after `since`) with a tool call on this task of this repo."""
    tid = task_id.encode("utf-8")
    out: set[str] = set()
    for sid, f in _transcripts(dirs):
        if sid in out:
            continue
        try:
            if _dt.datetime.fromtimestamp(f.stat().st_mtime, tz=_dt.timezone.utc) < since:
                continue
            if _mentions_task(f, tid, repo_root):
                out.add(sid)
        except OSError:
            continue
    return sorted(out)


def _worker_rows(workers_log: Path | None = None) -> list[dict]:
    log = workers_log or STATE_DIR / "workers.jsonl"
    rows = []
    if log.exists():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def worker_costs(task_id: str | None = None, workers_log: Path | None = None, since: str | None = None) -> dict:
    """Workers (`claude -p`) cost. Their sessions run in a local profile, so ccusage totals already include them."""
    rows = [r for r in _worker_rows(workers_log)
            if (task_id is None or r.get("task") == task_id) and (since is None or (r.get("at") or "") >= since)]
    by_label: dict[str, float] = {}
    for r in rows:
        by_label[r.get("label") or "worker"] = by_label.get(r.get("label") or "worker", 0.0) + (r.get("cost_usd") or 0.0)
    return {"runs": len(rows), "cost_usd": round(sum(r.get("cost_usd") or 0.0 for r in rows), 4),
            "by_label": {k: round(v, 4) for k, v in sorted(by_label.items())}}


def _session_rows(data: dict, only: set[str] | None = None) -> list[dict]:
    rows = []
    for s in data.get("sessions") or []:
        sid = s.get("sessionId")
        if only is not None and sid not in only:
            continue
        rows.append({"session": sid, "cost_usd": round(s.get("totalCost") or 0.0, 4),
                     "models": s.get("modelsUsed") or [], "last": s.get("lastActivity"),
                     "project": s.get("projectPath"), "tokens": s.get("totalTokens")})
    return sorted(rows, key=lambda r: -r["cost_usd"])


def task_report(task_id: str, task_dir: Path, created: str | None, dirs: list[Path] | None = None,
                timeout: int = 300) -> dict:
    dirs = dirs if dirs is not None else claude_config_dirs()
    since = _parse(created) or _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=30)
    repo_root = task_dir.parents[2]  # <repo>/.agent/artifacts/<task>
    workers = {r.get("session_id") for r in _worker_rows()}  # counted under workers, never twice
    sids = set(task_sessions(task_id, repo_root, since, dirs)) - workers
    day = since.astimezone().date().isoformat()  # ccusage --since is a local calendar day
    data = ccusage("session", since=day, dirs=dirs, timeout=timeout) if sids else {}
    sessions = _session_rows(data, sids) if sids else []
    return {"generated": now_iso(), "task": task_id, "since": day, "workers": worker_costs(task_id),
            "sessions": sessions, "sessions_cost_usd": round(sum(s["cost_usd"] for s in sessions), 4),
            **({"error": data["error"]} if data.get("error") else {})}


def summary(days: int = 7, dirs: list[Path] | None = None) -> dict:
    since = (_dt.date.today() - _dt.timedelta(days=days - 1)).isoformat()
    daily = ccusage("daily", since=since, dirs=dirs)
    sessions = ccusage("session", since=since, dirs=dirs)
    res = {"generated": now_iso(), "days": days,
           "daily": [{"day": d.get("date"), "cost_usd": round(d.get("totalCost") or 0.0, 2),
                      "models": {m.get("modelName"): round(m.get("cost") or 0.0, 2) for m in d.get("modelBreakdowns") or []}}
                     for d in daily.get("daily") or []],
           "total_usd": round((daily.get("totals") or {}).get("totalCost") or 0.0, 2),
           "top_sessions": _session_rows(sessions)[:10], "workers": worker_costs(since=since),
           **({"error": daily.get("error") or sessions.get("error")} if daily.get("error") or sessions.get("error") else {})}
    if not res.get("error"):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


def _parse(ts: str | None) -> _dt.datetime | None:
    try:
        t = _dt.datetime.fromisoformat(ts) if ts else None
        return (t if t.tzinfo else t.astimezone()) if t else None
    except ValueError:
        return None


def summary_markdown(s: dict) -> str:
    lines = [f"# Costos — últimos {s['days']} días", "", f"Generado: {s['generated']} · fuente: ccusage {CCUSAGE_PIN} "
             "(precios incluidos en ccusage, estimación del cliente, no facturación)", ""]
    if s.get("error"):
        lines += [f"**Error**: {s['error']}", ""]
    lines += [f"**Claude Code total**: ${s['total_usd']:.2f} — de eso, **workers agentic-dev** (`claude -p`): "
              f"${s['workers']['cost_usd']:.2f} en {s['workers']['runs']} corridas", "",
              "| Día | Costo | Por modelo |", "|---|---|---|"]
    for d in s["daily"]:
        lines.append(f"| {d['day']} | ${d['cost_usd']:.2f} | "
                     + ", ".join(f"{m} ${c:.2f}" for m, c in d["models"].items()) + " |")
    lines += ["", "## Sesiones más caras", "", "| Sesión | Costo | Modelos | Última actividad |", "|---|---|---|---|"]
    for r in s["top_sessions"]:
        lines.append(f"| `{r['session'][:8]}` | ${r['cost_usd']:.2f} | {', '.join(r['models'])} | {r['last'] or '-'} |")
    return "\n".join(lines) + "\n"


def task_markdown(t: dict) -> str:
    w = t["workers"]
    lines = ["# Costo de la tarea", "", f"Generado: {t['generated']} · ccusage {CCUSAGE_PIN} (estimación del cliente)", ""]
    if t.get("error"):
        lines += [f"**Error ccusage**: {t['error']}", ""]
    n = sum(not r["cost_usd"] for r in t["sessions"])
    unpriced = f" (sin contar {n}: ccusage no tiene precio para su modelo)" if n else ""
    lines += [f"- **Workers** (`agentic-dev claude --task`): ${w['cost_usd']:.2f} en {w['runs']} corridas"
              + (" — " + ", ".join(f"{k} ${v:.2f}" for k, v in w["by_label"].items()) if w["by_label"] else ""),
              f"- **Sesiones interactivas de Claude Code que trabajaron la tarea** (sin los workers): "
              f"${t['sessions_cost_usd']:.2f} en {len(t['sessions'])} sesiones{unpriced} — lo que gastaron esas sesiones desde "
              f"el {t['since']} (día de creación de la tarea). Si una sesión trabajó también en otras cosas, eso está "
              "sumado: es una cota superior.", ""]
    if t["sessions"]:
        lines += ["| Sesión | Costo | Modelos |", "|---|---|---|"]
        lines += [f"| `{r['session'][:8]}` | " + (f"${r['cost_usd']:.2f}" if r["cost_usd"] else "sin precio en ccusage") + f" | {', '.join(r['models'])} |" for r in t["sessions"]]
    return "\n".join(lines) + "\n"
