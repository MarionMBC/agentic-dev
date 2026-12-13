import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentic_dev import cli, scaffold, taskstate  # noqa: E402
from agentic_dev.discover import discover  # noqa: E402

TOKEN = "perm:test-token-abcdefghijklmnop"


class FakeYT:
    def __init__(self):
        self.issues = {"DEMO-1": {"summary": "Login con Google roto", "state": "To do"}}
        self.comments, self.commands, self.down = [], [], False


def make_handler(yt):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def _auth(self):
            n = int(self.headers.get("Content-Length") or 0)
            if yt.down and n:
                self.rfile.read(n)  # drain the body first: answering early makes Windows reset the connection
            if yt.down:
                self._send(503, {"error": "down"})
                return False
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self._send(401, {"error": "unauthorized"})
                return False
            return True

        def do_GET(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/api/users/me":
                return self._send(200, {"login": "dev"})
            if u.path == "/api/admin/projects/DEMO/customFields":
                return self._send(200, [
                    {"field": {"name": "State"}, "bundle": {"values": [{"name": "To do"}, {"name": "In Progress"}, {"name": "Done"}]}},
                    {"field": {"name": "Type"}, "bundle": {"values": [{"name": "Task"}, {"name": "Bug"}]}},
                    {"field": {"name": "Priority"}, "bundle": {"values": [{"name": "Normal"}]}}])
            if u.path == "/api/issues":
                text = q["query"][0].replace("project: DEMO", "").strip().lower()
                hits = [{"idReadable": k, "summary": v["summary"],
                         "customFields": [{"name": "State", "value": {"name": v["state"]}}]}
                        for k, v in yt.issues.items() if any(w in v["summary"].lower() for w in text.split())]
                return self._send(200, hits)
            if u.path.startswith("/api/issues/"):
                iid = u.path.split("/")[3]
                return self._send(200, {"idReadable": iid, "summary": yt.issues[iid]["summary"], "project": {"shortName": "DEMO"}})
            self._send(404, {})

        def do_POST(self):
            if not self._auth():
                return
            u = urlparse(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            if u.path == "/api/issues":
                iid = f"DEMO-{len(yt.issues) + 1}"
                yt.issues[iid] = {"summary": body["summary"], "state": "To do"}
                return self._send(200, {"idReadable": iid})
            if u.path.endswith("/comments"):
                yt.comments.append((u.path.split("/")[3], body["text"]))
                return self._send(200, {"id": "c1"})
            if u.path == "/api/commands":
                yt.commands.append(body)
                iid = body["issues"][0]["idReadable"]
                yt.issues[iid]["state"] = body["query"].replace("State ", "")
                return self._send(200, {})
            self._send(404, {})
    return H


@pytest.fixture
def env(tmp_path, monkeypatch):
    yt = FakeYT()
    srv = HTTPServer(("127.0.0.1", 0), make_handler(yt))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (tmp_path / "package.json").write_text('{"name":"x","scripts":{}}', encoding="utf-8")
    (tmp_path / ".git").mkdir()
    scaffold.scaffold(tmp_path, discover(tmp_path), {"use": []})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YOUTRACK_TOKEN", TOKEN)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield tmp_path, yt, url
    srv.shutdown()


def test_full_flow(env, capsys):
    root, yt, url = env
    assert cli.main(["youtrack", "setup", "--url", url, "--project", "DEMO"]) == 0
    cfg = json.loads((root / ".agent" / "config.json").read_text(encoding="utf-8"))["youtrack"]
    assert cfg["states"] == {"start": "In Progress", "verify": "In Progress", "done": "Done"}  # no review column
    assert TOKEN not in (root / ".agent" / "config.json").read_text(encoding="utf-8")

    # search-before-create: related issue exists -> refuses
    assert cli.main(["task", "new", "Arreglar login con Google", "--request", "el login falla"]) == 7
    out = capsys.readouterr().out
    assert "DEMO-1" in out and not list((root / ".agent" / "artifacts").glob("TASK-*"))

    # link to the existing one instead
    assert cli.main(["task", "new", "Arreglar login con Google", "--issue", "DEMO-1"]) == 0
    st = json.loads(next((root / ".agent" / "artifacts").glob("TASK-*/state.json")).read_text(encoding="utf-8"))
    assert st["youtrack_issue"] == "DEMO-1" and yt.issues["DEMO-1"]["state"] == "In Progress"

    # unrelated title -> creates a new issue
    assert cli.main(["task", "new", "Exportar reporte PDF mensual"]) == 0
    assert "DEMO-2" in yt.issues

    tid = st["id"]
    taskstate.advance(root, tid)
    (taskstate.task_dir(root, tid) / "spec.md").write_text("# Spec\nAC1: login ok", encoding="utf-8")
    assert cli.main(["task", "advance", tid]) == 0           # SPEC -> PLAN posts the spec
    assert any("Spec lista" in c for _, c in yt.comments)
    for _ in range(2):
        cli.main(["task", "advance", tid])                    # PLAN -> IMPLEMENT -> TEST
    assert any("Implementado" in c for _, c in yt.comments)
    assert cli.main(["task", "fail", tid, "--reason", "vitest rojo", "--signature", "x"]) == 2
    assert any("Falló TEST" in c for _, c in yt.comments)


def test_outage_is_queued_and_synced(env, capsys):
    root, yt, url = env
    cli.main(["youtrack", "setup", "--url", url, "--project", "DEMO"])
    cli.main(["task", "new", "Exportar reporte PDF", "--youtrack-create"])
    st_p = next((root / ".agent" / "artifacts").glob("TASK-*/state.json"))
    tid = json.loads(st_p.read_text(encoding="utf-8"))["id"]
    yt.down = True
    taskstate.advance(root, tid)
    (taskstate.task_dir(root, tid) / "spec.md").write_text("# Spec", encoding="utf-8")
    assert cli.main(["task", "advance", tid]) == 0              # local state machine keeps working
    assert json.loads(st_p.read_text(encoding="utf-8"))["youtrack_pending"]
    yt.down = False
    assert cli.main(["youtrack", "sync"]) == 0
    assert not json.loads(st_p.read_text(encoding="utf-8"))["youtrack_pending"]
    assert any("Spec lista" in c for _, c in yt.comments)


def test_bad_token_blocks_creation(env, monkeypatch, capsys):
    root, yt, url = env
    cli.main(["youtrack", "setup", "--url", url, "--project", "DEMO"])
    monkeypatch.setenv("YOUTRACK_TOKEN", "perm:wrong-token-xxxxxxxxxxxxxxxx")
    assert cli.main(["task", "new", "Algo nuevo"]) == 8
    out = capsys.readouterr().out
    assert "wrong-token" not in out and "--no-youtrack" in out
    assert cli.main(["task", "new", "Algo nuevo", "--no-youtrack"]) == 0



@pytest.mark.parametrize("exc", [ConnectionAbortedError(10053, "aborted"), ConnectionResetError(104, "reset"),
                                 TimeoutError("read timed out"), __import__("http.client").client.RemoteDisconnected("x")])
def test_connection_dropped_mid_response_is_an_outage(monkeypatch, exc):
    """urllib wraps errors while SENDING in URLError, not while reading the response: those must still surface as
    YouTrackError so the CLI queues the change (root cause of the old flaky outage test, CI windows/3.13)."""
    from agentic_dev import youtrack

    def boom(*a, **k):
        raise exc
    monkeypatch.setenv("YOUTRACK_TOKEN", "x")
    monkeypatch.setattr(youtrack.urllib.request, "urlopen", boom)
    with pytest.raises(youtrack.YouTrackError, match="interrumpida"):
        youtrack.Client("http://127.0.0.1:9")._req("POST", "/api/issues", body={"a": 1})
