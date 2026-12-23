"""Visual contract: sealed before the code, evidence tied to the source, no way to leave VISUAL_QA without it."""
import functools
import http.server
import json
import subprocess
import threading
from pathlib import Path

import pytest

from agentic_dev import cli, taskstate, visual
from agentic_dev import visual_contract as vc

HAS_BROWSER = (visual.VISUAL_DIR / "node_modules" / "pixelmatch").is_dir()
browser = pytest.mark.skipif(not HAS_BROWSER, reason="visual/node_modules no instalado")

GOOD = """<!doctype html><html lang=es><meta charset=utf-8><title>t</title><style>
body{margin:0;font:16px sans-serif;background:#fff;color:#111}header{position:sticky;top:0;background:#024;color:#fff;padding:12px}
main{padding:16px}.t{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;width:120px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
.scroll{overflow:auto;width:200px;white-space:nowrap}#go{background:#0055aa;color:#fff;border:0;width:140px;height:40px}
.cap{position:relative;width:200px;height:60px;background:#eee}.cap span{position:absolute;bottom:4px;left:4px}
</style><header>Panel</header><main><h1>Clientes</h1><span class=sr>solo lector de pantalla</span>
<p class=t>Un nombre larguísimo que no entra</p><div class=scroll>texto largo dentro de una zona con desplazamiento propio</div>
<div class=cap><span>Pie de foto</span></div><button id=go onclick="document.querySelector('#m').hidden=false">Guardar</button>
<p id=m hidden>Guardado</p><div style="height:1500px"></div><p>Final</p></main></html>"""


def page(body, css=""):
    return f"<!doctype html><html lang=es><meta charset=utf-8><style>body{{margin:0;font:16px sans-serif}}{css}</style>{body}</html>"


BAD = {
    "cortado": ("texto-cortado", page("<h1>Hola</h1><div style='width:90px;overflow:hidden;white-space:nowrap'>Total a pagar 12,500.00</div>")),
    "tapado": ("texto-tapado", page("<h1>Hola</h1><p id=a style='margin:0;height:30px'>Total a pagar</p>"
                                    "<div style='position:absolute;top:60px;left:0;width:400px;height:80px;background:#c00'></div>")),
    "encimado": ("texto-encimado", page("<h1>Hola</h1><div style='position:relative;height:40px'><b style='position:absolute;top:0;left:0'>"
                                        "Subtotal general</b><i style='position:absolute;top:2px;left:4px'>Impuesto total</i></div>")),
    "imagen": ("imagen-rota", page("<h1>Hola</h1><img src=/no-existe.png width=80 height=80>")),
    "blanco": ("pagina-en-blanco", page("<div id=root></div>")),
    "nan": ("dato-sin-resolver", page("<h1>Hola</h1><p>Total: NaN</p>")),
    "ancho": ("desborde-horizontal", page("<h1>Hola</h1><div style='width:3000px;height:20px;background:#ccc'></div>")),
    "js": ("excepcion", page("<h1>Hola</h1><script>throw new Error('boom')</script>")),
    "vivo": ("inestable", page("<h1>Hola</h1><p id=c>0</p><script>setInterval(()=>c.textContent=Math.random(),50)</script>")),
}


def git(root, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "r"
    (root / ".agent" / "artifacts").mkdir(parents=True)
    (root / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    (root / "index.html").write_text(GOOD, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "x")
    return root


def new(root, ui=True):
    st = taskstate.new_task(root, "Pantalla", "pantalla de clientes", ui=ui)
    st["git_base"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    taskstate.save(root, st)
    td = taskstate.task_dir(root, st["id"])
    (td / "spec.md").write_text("# spec", encoding="utf-8")
    return st["id"], td


def contract(td, **over):
    s = {"id": "clientes", "ac": ["AC1"], "path": "/index.html", "viewports": ["desktop"],
         "expect": [{"text": {"selector": "h1", "equals": "Clientes"}}], **over}
    c = {"version": 1, "design_source": "sin referencia: no se entregó diseño", "screens": [s]}
    (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
    return c


def to(root, tid, state):
    while taskstate.load(root, tid)["state"] != state:
        taskstate.advance(root, tid)


def fake_evidence(root, td, ok=True):
    shot = td / "screenshots" / "verify-clientes-desktop.png"
    shot.write_bytes(b"png")
    ev = {"ok": ok, "contract": vc.digest(td), "source": vc.fingerprint(root), "shots": {shot.name: vc._sha(shot)},
          "screens": [{"id": "clientes", "viewport": "desktop", "ok": ok, "problems": [], "warnings": [], "checks": []}]}
    (td / vc.EVIDENCE).write_text(json.dumps(ev), encoding="utf-8")


def fake_judge(td, **over):
    j = {"evidence": vc._sha(td / vc.EVIDENCE), "verdict": "PASS", "opened_all": True, "summary": "", **over}
    (td / vc.JUDGE).write_text(json.dumps(j), encoding="utf-8")


# ---------------------------------------------------------------- contract
def test_ui_task_needs_the_contract_before_code(repo):
    tid, td = new(repo)
    to(repo, tid, "PLAN")
    with pytest.raises(taskstate.TransitionError, match="visual-spec.json"):
        taskstate.advance(repo, tid)
    contract(td)
    st = taskstate.advance(repo, tid)
    assert st["state"] == "IMPLEMENT" and taskstate.load(repo, tid)["visual_contract"]["in"] == "PLAN"


@pytest.mark.parametrize("over,msg", [
    ({"expect": [{"visible": "body"}]}, "concreta"), ({"expect": []}, "concreta"), ({"path": "x"}, "path"),
    ({"viewports": ["reloj"]}, "viewport"), ({"expect": [{"color": "x"}]}, "desconocida"),
    ({"expect": [{"text": {"selector": "h1"}}]}, "equals"), ({"max_diff": 0.9}, "max_diff"),
    ({"mask": [{"selector": ".x"}]}, "reason"), ({"layout_ignore": [{"selector": "body", "reason": "porque"}]}, "toda la página"),
    ({"reference": {"desktop": "../../../index.html"}}, "PNG"),
    ({"steps": [{"fill": {"selector": "#password", "value": "x"}}]}, "env"),
])
def test_contract_rejects_what_proves_nothing(repo, over, msg):
    _, td = new(repo)
    contract(td, **over)
    assert any(msg in e for e in vc.load(td)[1]), vc.load(td)[1]


def test_no_reference_must_be_declared(repo):
    _, td = new(repo)
    c = contract(td)
    for src in (None, "sin referencia: <motivo del diseño>"):
        c["design_source"] = src
        (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
        assert any("design_source" in e for e in vc.load(td)[1])


def test_template_is_not_a_valid_contract(repo):
    _, td = new(repo)
    (td / vc.SPEC).write_text(json.dumps(vc.TEMPLATE), encoding="utf-8")
    assert vc.load(td)[1]


# ---------------------------------------------------------------- gate
def test_gate_needs_fresh_intact_judged_evidence(repo):
    tid, td = new(repo)
    contract(td)
    to(repo, tid, "VISUAL_QA")

    def blocked(match):
        with pytest.raises(taskstate.TransitionError, match=match):
            taskstate.advance(repo, tid)
    blocked("no hay evidencia")
    fake_evidence(repo, td, ok=False)
    blocked("falló")
    fake_evidence(repo, td)
    blocked("juez")
    fake_judge(td, verdict="FAIL")
    blocked("no dio PASS")
    fake_judge(td, opened_all=False)
    blocked("no dio PASS")
    fake_judge(td)
    (repo / "index.html").write_text(GOOD + "<!-- -->", encoding="utf-8")
    blocked("código cambió")
    fake_evidence(repo, td)
    blocked("juez")  # the verdict was about the previous evidence
    fake_judge(td)
    (td / "screenshots" / "verify-clientes-desktop.png").write_bytes(b"otra")
    blocked("no es la que se verificó")
    fake_evidence(repo, td)
    fake_judge(td)
    contract(td, expect=[{"visible": "h1"}])
    blocked("cambiaron después de sellarse")
    contract(td)
    st = taskstate.advance(repo, tid)
    assert st["state"] == "DOCS" and st["verification"]["verified"]


def test_undeclared_ui_change_is_caught_and_skip_is_refused(repo):
    tid, td = new(repo, ui=None)
    to(repo, tid, "SECURITY")
    (repo / "index.html").write_text(GOOD + "<p>x</p>", encoding="utf-8")
    with pytest.raises(taskstate.TransitionError, match="index.html"):
        taskstate.skip(repo, tid, "VISUAL_QA", "sin UI")
    taskstate.skip(repo, tid, "VISUAL_QA", "solo un comentario", no_visible_change=True)
    st = taskstate.advance(repo, tid)
    assert st["state"] == "DOCS" and st["verification"] == {"implemented": True, "tested": True, "verified": False}


def test_merged_change_still_counts_as_ui(repo):
    tid, _ = new(repo, ui=None)
    st = {**taskstate.load(repo, tid), "branch_base": "main"}
    (repo / "index.html").write_text("x", encoding="utf-8")
    git(repo, "commit", "-qam", "y")
    assert vc.ui_changes(repo, st) == ["index.html"]


def test_backend_only_and_older_tasks_keep_working(repo):
    tid, _ = new(repo, ui=None)
    (repo / "api.py").write_text("x = 1\n", encoding="utf-8")
    to(repo, tid, "DOCS")
    assert taskstate.load(repo, tid)["verification"]["verified"]
    old, _ = new(repo, ui=True)
    st = taskstate.load(repo, old)
    del st["visual_gate"]
    taskstate.save(repo, st)
    to(repo, old, "DOCS")


def test_fingerprint_sees_content_not_commits(repo):
    a = vc.fingerprint(repo)
    before = sorted(p.name for p in (repo / ".git" / "objects").rglob("*"))
    (repo / "n.js").write_text("1", encoding="utf-8")
    b = vc.fingerprint(repo)
    assert a and b and a != b
    assert before == sorted(p.name for p in (repo / ".git" / "objects").rglob("*"))  # repository untouched
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "n")
    (repo / "NOTAS.md").write_text("doc", encoding="utf-8")
    (repo / ".agent" / "x").write_text("doc", encoding="utf-8")
    assert vc.fingerprint(repo) == b


def test_reseal_needs_a_reason_and_is_recorded(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    tid, td = new(repo)
    contract(td)
    to(repo, tid, "IMPLEMENT")
    contract(td, expect=[{"visible": "h1"}])
    assert cli.main(["visual", "--task", tid, "--verify", "--url", "http://127.0.0.1:9"]) == 2
    assert cli.main(["visual", "--task", tid, "--reseal"]) == 2
    assert cli.main(["visual", "--task", tid, "--reseal", "--reason", "el usuario cambió el título"]) == 0
    st = taskstate.load(repo, tid)
    assert st["visual_reseals"][0]["reason"] == "el usuario cambió el título" and st["visual_contract"]["sha"] == vc.digest(td)


def test_judge_must_prove_it_opened_every_image(repo, monkeypatch):
    from agentic_dev import claude_worker
    tid, td = new(repo)
    contract(td)
    st = taskstate.load(repo, tid)
    vc.seal(st, td)
    fake_evidence(repo, td)
    parts = [{"shot": "a.png", "file": str(td / f"p{i}.png"), "code": c} for i, c in enumerate(("111111", "222222"))]
    real = subprocess.run
    monkeypatch.setattr(vc.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, json.dumps(parts), "")
                        if "stamp.mjs" in str(cmd) else real(cmd, **k))

    def worker(says):
        def run(prompt, *a, **k):
            assert "111111" not in prompt
            (td / "verdict-visual-judge.json").write_text(json.dumps({"verdict": "PASS", "summary": says, "findings": []}), encoding="utf-8")
            return {"verdict": "PASS", "model": "m", "result": says}
        return run
    monkeypatch.setattr(claude_worker, "run_worker", worker("CONTROLES 111111"))
    j = vc.judge(repo, st, td, None, "none", None)
    assert j["verdict"] is None and "p1.png" in j["summary"] and vc.gate_problems(repo, st, td)
    monkeypatch.setattr(claude_worker, "run_worker", worker("CONTROLES 111111 222222"))
    assert vc.judge(repo, st, td, None, "none", None)["verdict"] == "PASS" and not vc.gate_problems(repo, st, td)


# ---------------------------------------------------------------- real browser
@pytest.fixture
def site(repo):
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/privado":
                self.send_response(302)
                self.send_header("Location", "/index.html")
                self.end_headers()
            elif self.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                super().do_GET()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(H, directory=str(repo)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def verify(repo, td, tid, url):
    return vc.verify(repo, taskstate.load(repo, tid), td, url, None, False, "servidor de la prueba")


@browser
def test_correct_page_passes_and_wrong_expectations_fail(repo, site):
    tid, td = new(repo)
    contract(td, viewports=["desktop", "mobile"], steps=[{"click": "#go"}], expect=[
        {"text": {"selector": "h1", "equals": "Clientes"}}, {"visible": "#m"}, {"count": {"selector": "button", "equals": 1}},
        {"css": {"selector": "#go", "property": "background-color", "equals": "#0055aa"}},
        {"box": {"selector": "#go", "width": 140, "height": 40}}])
    ev = verify(repo, td, tid, site)
    assert ev["ok"], json.dumps(ev, indent=1, ensure_ascii=False)
    assert ev["existing_server"] and len(ev["shots"]) == 2
    contract(td, expect=[{"text": {"selector": "h1", "equals": "Proveedores"}}, {"visible": "#m"},
                         {"css": {"selector": "#go", "property": "background-color", "equals": "#0055ab"}},
                         {"box": {"selector": "#go", "width": 150}}, {"hidden": "h1"}])
    ev = verify(repo, td, tid, site)
    assert [c["ok"] for c in ev["screens"][0]["checks"]] == [False] * 5 and not ev["ok"]


@browser
def test_broken_pages_never_pass(repo, site):
    tid, td = new(repo)
    c = contract(td)
    c["screens"] = []
    for name, (_, html) in BAD.items():
        (repo / f"{name}.html").write_text(html, encoding="utf-8")
        c["screens"].append({"id": name, "path": f"/{name}.html", "viewports": ["desktop"], "expect": [{"visible": "h1"}]})
    c["screens"].append({"id": "privado", "path": "/privado", "viewports": ["desktop"], "expect": [{"visible": "h1"}]})
    c["screens"].append({"id": "nada", "path": "/nada.html", "viewports": ["desktop"], "expect": [{"visible": "h1"}]})
    (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
    ev = verify(repo, td, tid, site)
    got = {s["id"]: {p["rule"] for p in s["problems"]} for s in ev["screens"]}
    want = {**{n: r for n, (r, _) in BAD.items()}, "privado": "redireccion", "nada": "http"}
    assert not ev["ok"] and {n: r for n, r in want.items() if r not in got.get(n, set())} == {}, got


@browser
def test_reference_catches_one_missing_button(repo, site):
    tid, td = new(repo)
    contract(td)
    assert verify(repo, td, tid, site)["ok"]
    (td / "references").mkdir()
    (td / "references" / "d.png").write_bytes((td / "screenshots" / "verify-clientes-desktop.png").read_bytes())
    contract(td, reference={"desktop": "references/d.png"})
    ev = verify(repo, td, tid, site)
    assert ev["ok"] and ev["screens"][0]["reference"]["ratio"] == 0
    (repo / "index.html").write_text(GOOD.replace("<button id=go", "<button style='visibility:hidden' id=go"), encoding="utf-8")
    ev = verify(repo, td, tid, site)
    ref = ev["screens"][0]["reference"]
    assert not ev["ok"] and ref["ratio"] < 0.01 and "zona" in ref["why"]  # under 1% of the page: only the local check sees it


@browser
def test_unexplained_running_server_is_refused_without_spending_an_attempt(repo, site, monkeypatch):
    monkeypatch.chdir(repo)
    tid, td = new(repo)
    contract(td)
    to(repo, tid, "VISUAL_QA")
    assert cli.main(["visual", "--task", tid, "--verify", "--url", site]) == 2
    assert taskstate.load(repo, tid)["state"] == "VISUAL_QA"
    contract(td, expect=[{"visible": "#nunca"}])
    assert cli.main(["visual", "--task", tid, "--reseal", "--reason", "prueba"]) == 0
    assert cli.main(["visual", "--task", tid, "--verify", "--url", site, "--existing", "servidor de prueba"]) == 2
    assert taskstate.load(repo, tid)["state"] == "FIX"


@browser
def test_image_screen_must_come_from_its_command(repo):
    tid, td = new(repo)
    src = Path(__file__).parent / "nada.png"
    assert not src.exists()
    contract(td)
    c = json.loads((td / vc.SPEC).read_text(encoding="utf-8"))
    c["screens"] = [{"id": "golden", "kind": "image", "file": "out.png", "command": "git --version"}]
    (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
    ev = verify(repo, td, tid, None)
    assert not ev["ok"] and any("no generó" in p["detail"] for p in ev["screens"][0]["problems"])


@browser
def test_stamp_paints_a_code_per_readable_part(repo, site):
    tid, td = new(repo)
    contract(td, viewports=["mobile"])
    ev = verify(repo, td, tid, site)
    name = next(iter(ev["shots"]))
    p = subprocess.run(["node", str(visual.VISUAL_DIR / "stamp.mjs")], capture_output=True, text=True, input=json.dumps(
        {"outDir": str(td / "j"), "shots": [{"name": name, "src": str(td / "screenshots" / name)}]}))
    parts = json.loads(p.stdout)
    assert len(parts) > 1 and len({x["code"] for x in parts}) == len(parts) and all(Path(x["file"]).is_file() for x in parts)
