"""Work panel: one static HTML page with what the autonomous agents did across every registered repo.

Sources (all local, nothing leaves the machine):
- <repo>/.agent/artifacts/TASK-*/state.json   tasks (feature / fix / mejora), state, evidence level, branch, merge
- ~/.agentic-dev/workers.jsonl                  Claude worker runs (model, time, cost)
- ~/.agentic-dev/audit.log                      high-impact actions executed under full autonomy
- git log of the agentic-dev repo               self-improvements of the framework itself
"""
from __future__ import annotations

import html
import json
import re
import subprocess
from pathlib import Path

from .util import now_iso

STATE_DIR = Path.home() / ".agentic-dev"
REPOS_FILE = STATE_DIR / "repos.json"
PANEL_FILE = STATE_DIR / "panel" / "index.html"
PKG_ROOT = Path(__file__).resolve().parent.parent


def _raw_registered() -> list[Path]:
    try:
        return [Path(p) for p in json.loads(REPOS_FILE.read_text(encoding="utf-8"))]
    except Exception:
        return []


def _ephemeral(root: Path) -> bool:
    import os
    import tempfile
    tmp = Path(tempfile.gettempdir()).resolve()
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or root == tmp or tmp in root.parents


def registered() -> list[Path]:  # noqa: F811 — filtered view over the raw registry
    return [p for p in _raw_registered() if not _ephemeral(p) and (p / ".agent").is_dir()]


def register(root: Path) -> None:
    root = root.resolve()
    if _ephemeral(root):
        return
    repos = registered()
    if root not in repos and (root / ".agent").is_dir():
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        REPOS_FILE.write_text(json.dumps([str(p) for p in repos + [root]], indent=2), encoding="utf-8")


def _jsonl(path: Path, n: int) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


def _kind(st: dict) -> str:
    t = f"{st.get('title', '')} {st.get('kind', '')}".lower()
    if st.get("kind"):
        return st["kind"]
    if re.search(r"\b(fix|bug|arregl|error|crash|roto|falla)", t):
        return "fix"
    if re.search(r"\b(feat|nuev|agreg|añad|implement|pantalla)", t):
        return "feature"
    return "mejora"


def _level(st: dict) -> str:
    v = st.get("verification", {})
    return "verificado" if v.get("verified") else "probado" if v.get("tested") else "implementado" if v.get("implemented") else "—"


def collect() -> dict:
    tasks = []
    for root in registered():
        for f in sorted((root / ".agent" / "artifacts").glob("TASK-*/state.json")):
            try:
                st = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            hist = st.get("history") or [{}]
            tasks.append({"repo": root.name, "id": st.get("id"), "title": st.get("title", ""), "state": st.get("state"),
                          "kind": _kind(st), "level": _level(st), "youtrack": st.get("youtrack_issue"),
                          "branch": st.get("branch"), "merge": st.get("merge_commit"), "created": st.get("created", ""),
                          "updated": hist[-1].get("at", ""), "blocked": st.get("blocked_reason"),
                          "report": str(f.parent / "report.md") if (f.parent / "report.md").exists() else None})
    tasks.sort(key=lambda t: t["updated"] or "", reverse=True)
    try:
        improvements = subprocess.run(["git", "log", "--pretty=%h\x1f%ad\x1f%s", "--date=short", "-40"], cwd=PKG_ROOT,
                                      capture_output=True, text=True, timeout=20).stdout.splitlines()
    except Exception:
        improvements = []
    from . import costs
    try:
        cc = json.loads(costs.CACHE.read_text(encoding="utf-8")) if costs.CACHE.exists() else None
    except (ValueError, OSError):
        cc = None
    return {"generated": now_iso(), "tasks": tasks, "workers": _jsonl(STATE_DIR / "workers.jsonl", 40),
            "workers_total": costs.worker_costs(workers_log=STATE_DIR / "workers.jsonl"), "claude_costs": cc,
            "audit": _jsonl(STATE_DIR / "audit.log", 60),
            "improvements": [dict(zip(("sha", "date", "subject"), l.split("\x1f"))) for l in improvements if "\x1f" in l]}


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1c1c1a;--mute:#6b6b66;--line:#e4e4de;--ok:#1f7a4d;--warn:#a15c00;--bad:#b3261e;--acc:#3b5bdb}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#141413;--card:#1d1d1b;--ink:#ecebe6;--mute:#9a998f;--line:#2e2e2a;--ok:#5cc28f;--warn:#e0a44a;--bad:#f07167;--acc:#8fa6ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1200px;margin:0 auto;padding:24px 16px}h1{font-size:22px;margin:0 0 4px}h2{font-size:15px;margin:28px 0 10px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}
.sub{color:var(--mute);margin:0 0 20px}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}.kpi b{display:block;font-size:24px}.kpi span{color:var(--mute);font-size:12px}
.wrap:focus-visible{outline:2px solid var(--accent,#3b5bdb);outline-offset:2px}.wrap{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;white-space:nowrap}td.t{white-space:normal;min-width:260px}
th{font-size:12px;color:var(--mute);font-weight:600}tr:last-child td{border-bottom:0}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;border:1px solid var(--line)}
.DONE{color:var(--ok);border-color:var(--ok)}.BLOCKED{color:var(--bad);border-color:var(--bad)}.FIX{color:var(--warn);border-color:var(--warn)}
.feature{color:var(--acc)}.fix{color:var(--bad)}.mejora{color:var(--mute)}code{font-size:12px}
.filters{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}.filters button{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:99px;padding:3px 12px;cursor:pointer}
.filters button[aria-pressed=true]{border-color:var(--acc);color:var(--acc)}.empty{color:var(--mute);padding:14px}
"""


def render_main(data: dict) -> str:
    t = data["tasks"]
    done = [x for x in t if x["state"] == "DONE"]
    k = {"Tareas": len(t), "Hechas": len(done), "Features": sum(x["kind"] == "feature" for x in done),
         "Fixes": sum(x["kind"] == "fix" for x in done), "En curso": sum(x["state"] not in ("DONE", "BLOCKED") for x in t),
         "Bloqueadas": sum(x["state"] == "BLOCKED" for x in t),
         "Workers Claude": data["workers_total"]["runs"],
         "Costo workers": "$%.2f" % data["workers_total"]["cost_usd"]}
    cc = data.get("claude_costs")
    if cc:  # written by `agentic-dev costs` (ccusage); the panel never runs npx itself
        k[f"Claude Code {cc.get('days')}d (al {str(cc.get('generated', ''))[:10]})"] = "$%.2f" % (cc.get("total_usd") or 0)
    kpis = "".join(f'<div class="kpi"><b>{_e(v)}</b><span>{_e(n)}</span></div>' for n, v in k.items())
    rows = "".join(
        f'<tr data-kind="{_e(x["kind"])}" data-state="{_e(x["state"])}"><td><span class="pill {_e(x["kind"])}">{_e(x["kind"])}</span></td>'
        f'<td>{_e(x["repo"])}</td><td><code>{_e(x["id"])}</code></td><td class="t">{_e(x["title"])}'
        + (f'<br><small style="color:var(--bad)">{_e(x["blocked"])}</small>' if x["blocked"] else "")
        + f'</td><td><span class="pill {_e(x["state"])}">{_e(x["state"])}</span></td><td>{_e(x["level"])}</td>'
        f'<td>{_e(x["youtrack"] or "")}</td><td><code>{_e(x["branch"] or "")}</code></td><td><code>{_e(x["merge"] or "")}</code></td>'
        f'<td>{_e((x["updated"] or "")[:16].replace("T", " "))}</td></tr>' for x in t) or '<tr><td class="empty" colspan="10">Sin tareas todavía.</td></tr>'
    wrows = "".join(
        f'<tr><td>{_e(w.get("at", "")[:16].replace("T", " "))}</td><td>{_e(Path(w.get("cwd", "")).name)}</td><td>{_e(w.get("label"))}</td>'
        f'<td><code>{_e(w.get("model"))}</code></td><td>{"✗" if w.get("is_error") else "✓"}</td><td>{_e(w.get("seconds"))}s</td>'
        f'<td>{_e(w.get("turns"))}</td><td>{"" if w.get("cost_usd") is None else "$%.2f" % w["cost_usd"]}</td></tr>'
        for w in data["workers"]) or '<tr><td class="empty" colspan="8">Sin ejecuciones.</td></tr>'
    arows = "".join(
        f'<tr><td>{_e(a.get("at", "")[:16].replace("T", " "))}</td><td>{_e(Path(a.get("cwd", "")).name)}</td>'
        f'<td><span class="pill">{_e(a.get("category"))}</span></td><td class="t"><code>{_e(a.get("evidence"))}</code></td></tr>'
        for a in data["audit"]) or '<tr><td class="empty" colspan="4">Sin acciones de alto impacto.</td></tr>'
    irows = "".join(f'<tr><td><code>{_e(i["sha"])}</code></td><td>{_e(i["date"])}</td><td class="t">{_e(i["subject"])}</td></tr>'
                    for i in data["improvements"]) or '<tr><td class="empty" colspan="3">Sin commits.</td></tr>'
    return f"""<h1>Panel agentic-dev</h1><p class="sub">Lo que hicieron los agentes · actualizado {_e(data["generated"][11:19])}
<span id="live" class="pill"></span></p>
<div class="kpis">{kpis}</div>
<h2>Tareas</h2><div class="filters" role="group" aria-label="Filtro">
<button aria-pressed="true" data-f="all">Todas</button><button aria-pressed="false" data-f="feature">Features</button>
<button aria-pressed="false" data-f="fix">Fixes</button><button aria-pressed="false" data-f="mejora">Mejoras</button>
<button aria-pressed="false" data-f="DONE">Hechas</button><button aria-pressed="false" data-f="BLOCKED">Bloqueadas</button></div>
<div class="wrap" tabindex="0" role="region" aria-label="Tareas"><table id="tasks"><thead><tr><th>Tipo</th><th>Repo</th><th>Tarea</th><th>Título</th><th>Estado</th><th>Evidencia</th><th>YouTrack</th><th>Rama</th><th>Merge</th><th>Actualizada</th></tr></thead><tbody>{rows}</tbody></table></div>
<h2>Workers Claude</h2><div class="wrap" tabindex="0" role="region" aria-label="Workers Claude"><table><thead><tr><th>Cuándo</th><th>Repo</th><th>Rol</th><th>Modelo</th><th>OK</th><th>Tiempo</th><th>Turnos</th><th>Costo</th></tr></thead><tbody>{wrows}</tbody></table></div>
<h2>Acciones de alto impacto ejecutadas</h2><div class="wrap" tabindex="0" role="region" aria-label="Acciones de alto impacto"><table><thead><tr><th>Cuándo</th><th>Repo</th><th>Tipo</th><th>Comando</th></tr></thead><tbody>{arows}</tbody></table></div>
<h2>Auto-mejoras del framework</h2><div class="wrap" tabindex="0" role="region" aria-label="Auto-mejoras"><table><thead><tr><th>Commit</th><th>Fecha</th><th>Cambio</th></tr></thead><tbody>{irows}</tbody></table></div>"""


# Served over http://127.0.0.1 the page polls /main and swaps the content in place (no reload, filter kept).
# Opened as a file it still works, just static.
SCRIPT = """<script>
let filter='all';try{filter=localStorage.getItem('adp-filter')||'all'}catch(e){}
function apply(){document.querySelectorAll('.filters button').forEach(x=>x.setAttribute('aria-pressed',x.dataset.f===filter));
document.querySelectorAll('#tasks tbody tr[data-kind]').forEach(r=>{r.style.display=(filter==='all'||r.dataset.kind===filter||r.dataset.state===filter)?'':'none'})}
document.addEventListener('click',e=>{const b=e.target.closest('.filters button');if(!b)return;filter=b.dataset.f;
try{localStorage.setItem('adp-filter',filter)}catch(e){}apply()});
const live=location.protocol.startsWith('http');let last='';
function mark(ok){const s=document.getElementById('live');if(s){s.textContent=live?(ok?'● en vivo':'○ sin conexión'):'estático';s.style.color=ok?'var(--ok)':'var(--mute)'}}
async function tick(){try{const r=await fetch('/main',{cache:'no-store'});if(!r.ok)throw 0;const h=await r.text();
const body=h.replace(/actualizado [0-9:]+/,'');if(body!==last){last=body;document.querySelector('main').innerHTML=h;apply()}
else{const p=document.querySelector('.sub');if(p)p.innerHTML=h.match(/<p class="sub">([\\s\\S]*?)<\\/p>/)[1]}mark(true)}catch(e){mark(false)}}
apply();mark(live);if(live){tick();setInterval(tick,4000)}
</script>"""


def render(data: dict) -> str:
    return (f'<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Panel agentic-dev</title><style>{CSS}</style></head><body><main>{render_main(data)}</main>{SCRIPT}</body></html>')


PORT = 8765


def serve(port: int = PORT) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path not in ("/", "/main", "/health"):
                self.send_error(404)
                return
            body = ("ok" if path == "/health" else render_main(collect()) if path == "/main" else render(collect())).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def running(port: int = PORT) -> bool:
    import urllib.request
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).read() == b"ok"
    except Exception:
        return False


def build() -> Path:
    PANEL_FILE.parent.mkdir(parents=True, exist_ok=True)
    PANEL_FILE.write_text(render(collect()), encoding="utf-8")
    return PANEL_FILE
