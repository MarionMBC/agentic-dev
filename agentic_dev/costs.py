"""V2.1 costs: what Claude Code and the framework's workers actually spent.

- Claude Code sessions (interactive orchestrator): ccusage (pinned) over every local profile (~/.claude, ~/.claude-*),
  by day and by session. A task is attributed the sessions whose transcript names the task's folder (unique: id + date
  + slug). A session's cost is the whole session's: it can include other work — the report says so.
- Workers (`agentic-dev claude`): ~/.agentic-dev/workers.jsonl, per task since V2.1 (`task` field).
- OpenTelemetry is the real-time alternative (`agentic-dev install-claude --otel <endpoint>`); this module needs no
  collector.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
from pathlib import Path

from .quality import _npx
from .util import now_iso

CCUSAGE_PIN = "20.1.2"   # >= 7 days old when chosen (2026-12)
STATE_DIR = Path.home() / ".agentic-dev"
CACHE = STATE_DIR / "costs-cache.json"


def claude_config_dirs() -> list[Path]:
    """CLAUDE_CONFIG_DIR (comma-separated, as ccusage reads it) or every ~/.claude* profile that has transcripts."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        return [Path(p.strip()) for p in env.split(",") if p.strip()]
    home = Path.home()
    return sorted(d for d in home.glob(".claude*") if d.is_dir() and (d / "projects").is_dir())


def ccusage(report: str, since: str | None = None, dirs: list[Path] | None = None, timeout: int = 300) -> dict:
    """Run `ccusage <daily|session> --json --offline` (offline: bundled prices, no network). {"error"} on failure."""
    dirs = dirs if dirs is not None else claude_config_dirs()
    if not dirs:
        return {"error": "sin perfiles de Claude Code con transcripts (~/.claude*/projects)"}
    npx = _npx("")
    if not npx:
        return {"error": "npx no encontrado"}
    cmd = [*npx, "-y", f"ccusage@{CCUSAGE_PIN}", report, "--json", "--offline"]
    if since:
        cmd += ["--since", since.replace("-", "")]
    env = {**os.environ, "CLAUDE_CONFIG_DIR": ",".join(str(d) for d in dirs)}
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"error": f"ccusage timeout {timeout}s"}
    try:
        return json.loads(p.stdout.decode("utf-8", "replace"))
    except ValueError:
        tail = (p.stderr or p.stdout).decode("utf-8", "replace").strip().splitlines()
        return {"error": f"ccusage exit {p.returncode}: {tail[-1][:200] if tail else 'sin salida'}"}


def _transcripts(dirs: list[Path]) -> dict[str, Path]:
    return {f.stem: f for d in dirs for f in (d / "projects").glob("*/*.jsonl")}


def task_sessions(task_dir_name: str, since: _dt.datetime, dirs: list[Path]) -> list[str]:
    """Session ids whose transcript (modified after `since`) mentions the task folder name."""
    needle = task_dir_name.encode("utf-8")
    out = []
    for sid, f in _transcripts(dirs).items():
        try:
            if _dt.datetime.fromtimestamp(f.stat().st_mtime, tz=_dt.timezone.utc) < since:
                continue
            with f.open("rb") as fh:
                if any(needle in chunk for chunk in iter(lambda: fh.read(1 << 20) + fh.readline(), b"")):
                    out.append(sid)
        except OSError:
            continue
    return out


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
    for s in data.get("session") or data.get("sessions") or []:
        sid = s.get("period") or s.get("sessionId")
        if only is not None and sid not in only:
            continue
        rows.append({"session": sid, "cost_usd": round(s.get("totalCost") or 0.0, 4),
                     "models": s.get("modelsUsed") or [], "last": (s.get("metadata") or {}).get("lastActivity"),
                     "tokens": s.get("totalTokens")})
    return sorted(rows, key=lambda r: -r["cost_usd"])


def task_report(task_id: str, task_dir: Path, created: str | None, dirs: list[Path] | None = None) -> dict:
    dirs = dirs if dirs is not None else claude_config_dirs()
    since = _parse(created) or _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=30)
    workers = {r.get("session_id") for r in _worker_rows()}  # counted under workers, never twice
    sids = set(task_sessions(task_dir.name, since, dirs)) - workers
    data = ccusage("session", since=(since - _dt.timedelta(days=1)).date().isoformat(), dirs=dirs) if sids else {}
    sessions = _session_rows(data, sids) if sids else []
    return {"generated": now_iso(), "task": task_id, "workers": worker_costs(task_id),
            "sessions": sessions, "sessions_cost_usd": round(sum(s["cost_usd"] for s in sessions), 4),
            **({"error": data["error"]} if data.get("error") else {})}


def summary(days: int = 7, dirs: list[Path] | None = None) -> dict:
    since = (_dt.date.today() - _dt.timedelta(days=days - 1)).isoformat()
    daily = ccusage("daily", since=since, dirs=dirs)
    sessions = ccusage("session", since=since, dirs=dirs)
    res = {"generated": now_iso(), "days": days,
           "daily": [{"day": d.get("period") or d.get("date"), "cost_usd": round(d.get("totalCost") or 0.0, 2),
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
    lines += [f"- **Workers** (`agentic-dev claude --task`): ${w['cost_usd']:.2f} en {w['runs']} corridas"
              + (" — " + ", ".join(f"{k} ${v:.2f}" for k, v in w["by_label"].items()) if w["by_label"] else ""),
              f"- **Sesiones interactivas de Claude Code que trabajaron la tarea** (sin los workers): "
              f"${t['sessions_cost_usd']:.2f} en "
              f"{len(t['sessions'])} sesiones. Es el costo total de cada sesión: si la sesión hizo otras tareas, "
              "también está sumado (cota superior).", ""]
    if t["sessions"]:
        lines += ["| Sesión | Costo | Modelos |", "|---|---|---|"]
        lines += [f"| `{r['session'][:8]}` | ${r['cost_usd']:.2f} | {', '.join(r['models'])} |" for r in t["sessions"]]
    return "\n".join(lines) + "\n"
