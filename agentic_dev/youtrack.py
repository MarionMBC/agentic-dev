"""YouTrack integration: every agentic-dev task lives in a YouTrack issue.

- Config per repo in .agent/config.json -> "youtrack" (url, project, state map). Off unless configured.
- Token comes ONLY from the environment (default YOUTRACK_TOKEN); never stored, printed or written to artifacts.
- Search before create: `task new` refuses to create an issue while related ones exist, unless told explicitly.
- Sync failures never break the local state machine: they are queued in state.json and retried by `youtrack sync`.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .util import now_iso, redact

DEFAULTS = {"enabled": False, "url": None, "project": None, "token_env": "YOUTRACK_TOKEN",
            "type": "Task", "priority": "Normal", "states": {}}
# preference order when auto-mapping pipeline milestones to the project's real State values
STATE_CANDIDATES = {
    "start": ["In Progress", "En progreso", "In progress"],
    "verify": ["To Verify", "Verify", "In Review", "Review", "Por verificar"],
    "done": ["Done", "Fixed", "Resolved", "Hecho"],
}
STOPWORDS = {"de", "la", "el", "los", "las", "un", "una", "y", "o", "en", "para", "por", "con", "que", "al", "del",
             "the", "a", "an", "to", "of", "and", "or", "for", "with", "agregar", "agrega", "add", "fix", "arreglar"}


class YouTrackError(Exception):
    pass


def load_cfg(root: Path) -> dict:
    p = root / ".agent" / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {**DEFAULTS, **cfg.get("youtrack", {})}


def enabled(root: Path) -> bool:
    c = load_cfg(root)
    return bool(c["enabled"] and c["url"] and c["project"])


class Client:
    def __init__(self, url: str, token_env: str = "YOUTRACK_TOKEN", timeout: int = 20):
        self.url = url.rstrip("/")
        self.token = os.environ.get(token_env) or ""
        self.token_env = token_env
        self.timeout = timeout
        if not self.token:
            raise YouTrackError(f"variable de entorno {token_env} no definida")

    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path + q, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - configured YouTrack URL
                raw = r.read().decode("utf-8") or "null"
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except (OSError, http.client.HTTPException):
                detail = ""
            raise YouTrackError(f"HTTP {e.code} {method} {path}: {redact(detail)}") from None
        except urllib.error.URLError as e:
            raise YouTrackError(f"sin conexión a {self.url}: {e.reason}") from None
        except (OSError, http.client.HTTPException) as e:  # reset/aborted/timeout mid-response: same as an outage
            raise YouTrackError(f"conexión interrumpida con {self.url}: {type(e).__name__}") from None

    def me(self) -> str:
        return self._req("GET", "/api/users/me", {"fields": "login"})["login"]

    def project_fields(self, project: str) -> dict[str, list[str]]:
        rows = self._req("GET", f"/api/admin/projects/{project}/customFields", {"fields": "field(name),bundle(values(name))"})
        return {r["field"]["name"]: [v["name"] for v in (r.get("bundle") or {}).get("values", [])] for r in rows}

    def search(self, project: str, text: str, top: int = 10) -> list[dict]:
        rows = self._req("GET", "/api/issues", {"query": f"project: {project} {text}", "$top": top,
                                                 "fields": "idReadable,summary,customFields(name,value(name))"})
        out = []
        for r in rows:
            state = next((c["value"]["name"] for c in r.get("customFields", [])
                          if c.get("name") == "State" and isinstance(c.get("value"), dict)), "?")
            out.append({"id": r["idReadable"], "summary": r["summary"], "state": state})
        return out

    def get(self, issue: str) -> dict:
        r = self._req("GET", f"/api/issues/{issue}", {"fields": "idReadable,summary,project(shortName)"})
        return {"id": r["idReadable"], "summary": r["summary"], "project": r["project"]["shortName"]}

    def create(self, project: str, summary: str, description: str, type_: str | None, priority: str | None) -> str:
        fields = []
        if type_:
            fields.append({"name": "Type", "$type": "SingleEnumIssueCustomField", "value": {"name": type_}})
        if priority:
            fields.append({"name": "Priority", "$type": "SingleEnumIssueCustomField", "value": {"name": priority}})
        r = self._req("POST", "/api/issues", {"fields": "idReadable"},
                      {"project": {"shortName": project}, "summary": summary[:250], "description": description,
                       "customFields": fields})
        return r["idReadable"]

    def comment(self, issue: str, text: str) -> None:
        self._req("POST", f"/api/issues/{issue}/comments", {"fields": "id"}, {"text": redact(text)})

    def set_state(self, issue: str, state: str) -> None:
        self._req("POST", "/api/commands", None, {"query": f"State {state}", "issues": [{"idReadable": issue}]})


def client(root: Path) -> Client:
    c = load_cfg(root)
    return Client(c["url"], c["token_env"])


def keywords(text: str, n: int = 4) -> list[str]:
    words = [w for w in re.findall(r"[\wáéíóúñü]{3,}", text.lower()) if w not in STOPWORDS]
    seen, out = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out[:n]


def related(root: Path, title: str, extra: list[str] | None = None) -> list[dict]:
    """Search with several keyword sets (one search is not enough to claim 'nothing related')."""
    c = load_cfg(root)
    cl = client(root)
    kws = keywords(title)
    queries = {" ".join(kws)} | {k for k in kws[:3]} | set(extra or [])
    found: dict[str, dict] = {}
    for q in filter(None, queries):
        for r in cl.search(c["project"], q):
            found[r["id"]] = r
    return sorted(found.values(), key=lambda r: int(re.sub(r"\D", "", r["id"]) or 0), reverse=True)


def setup(root: Path, url: str, project: str, token_env: str = "YOUTRACK_TOKEN") -> dict:
    cl = Client(url, token_env)
    login = cl.me()
    fields = cl.project_fields(project)
    states = fields.get("State", [])
    if not states:
        raise YouTrackError(f"proyecto {project} sin campo State (¿no existe o sin permisos?)")
    mapping = {}
    for milestone, cands in STATE_CANDIDATES.items():
        mapping[milestone] = next((s for s in cands if s in states), None)
    if not mapping["verify"]:
        mapping["verify"] = mapping["start"]  # no review column: keep In Progress until a human closes it
    type_ = "Task" if "Task" in fields.get("Type", []) else None
    prio = "Normal" if "Normal" in fields.get("Priority", []) else None
    cfg_p = root / ".agent" / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    cfg["youtrack"] = {"enabled": True, "url": url.rstrip("/"), "project": project, "token_env": token_env,
                       "type": type_, "priority": prio, "states": mapping, "available_states": states}
    cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"login": login, "project": project, "states": mapping, "available_states": states}


# ---------------------------------------------------------------- sync of task events
def _queue(st: dict, kind: str, payload: dict, error: str) -> None:
    st.setdefault("youtrack_pending", []).append({"at": now_iso(), "kind": kind, "payload": payload, "error": error})


def push(root: Path, st: dict, kind: str, **payload) -> str:
    """Apply one event to the linked issue. Never raises; returns a short status line."""
    issue = st.get("youtrack_issue")
    if not issue or not enabled(root):
        return ""
    c = load_cfg(root)
    try:
        cl = client(root)
        if kind == "state":
            target = c["states"].get(payload["milestone"])
            if not target:
                return f"youtrack: sin estado mapeado para {payload['milestone']}"
            cl.set_state(issue, target)
            if payload.get("comment"):
                cl.comment(issue, payload["comment"])
            return f"youtrack: {issue} → {target}"
        if kind == "comment":
            cl.comment(issue, payload["text"])
            return f"youtrack: comentario en {issue}"
    except YouTrackError as e:
        _queue(st, kind, payload, str(e))
        return f"youtrack: ✗ {e} (encolado; reintentar con `agentic-dev youtrack sync`)"
    return ""


def flush(root: Path, st: dict) -> tuple[int, int]:
    pending, st["youtrack_pending"] = st.get("youtrack_pending", []), []
    ok = 0
    for ev in pending:
        msg = push(root, st, ev["kind"], **ev["payload"])
        if "✗" not in msg:
            ok += 1
    return ok, len(st.get("youtrack_pending", []))
