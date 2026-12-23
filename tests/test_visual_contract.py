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
    (repo / "README.md").write_text("doc", encoding="utf-8")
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


def passed(repo, ui=True):
    tid, td = new(repo, ui=ui)
    contract(td)
    to(repo, tid, "VISUAL_QA")
    fake_evidence(repo, td)
    fake_judge(td)
    taskstate.advance(repo, tid)
    return tid, td


def test_evidence_must_still_hold_when_the_task_closes(repo):
    tid, td = passed(repo)
    (repo / "index.html").write_text("otra", encoding="utf-8")
    with pytest.raises(taskstate.TransitionError, match="código cambió"):
        taskstate.advance(repo, tid)
    fake_evidence(repo, td)
    fake_judge(td)
    (repo / "README.md").write_text("documentación", encoding="utf-8")  # what DOCS is for
    assert taskstate.advance(repo, tid)["state"] == "ARTIFACT"


def test_resume_cannot_jump_the_gate_nor_keep_old_levels(repo):
    tid, _ = passed(repo)
    taskstate.block(repo, tid, "x")
    st = taskstate.resume(repo, tid, "IMPLEMENT", "otra vuelta")
    assert st["verification"] == {"implemented": False, "tested": False, "verified": False}
    (repo / "index.html").write_text("otra", encoding="utf-8")
    taskstate.block(repo, tid, "x")
    with pytest.raises(taskstate.TransitionError, match="sin evidencia vigente"):
        taskstate.resume(repo, tid, "DOCS", "salto")


@pytest.mark.parametrize("name,text,ui", [
    ("src/App.js", "export default () => <main>hola</main>", True), ("src/x.component.ts", "", True),
    ("views/x.php", "<?php ?><h1>hola</h1>", True), ("lib/main.dart", "Widget build(BuildContext c) => x;", True),
    ("public/logo.svg", "<svg/>", True), ("src/content/post.md", "# x", True), ("app/docs/page.tsx", "", True),
    ("src/pages/tests/index.vue", "", True), ("src/locales/es.json", "{}", True),
    ("src/sum.js", "export const a = (b) => b < 3 && b > 1", False), ("src/Repo.php", "<?php class A {}", False),
    ("tests/a.tsx", "", False), ("packages/ui/tests/a.html", "", False), ("src/a.test.tsx", "", False), ("lib/api.dart", "class A {}", False),
    ("app/User.php", "<?php /** @var array<string, mixed> */ class A {}", False), ("src/g.ts", "const f = <T>(x: T) => (<any>x).y", False),
    ("src/B.js", "// Pantalla\nexport default () => <main>hola</main>", True), ("lib/home.dart", "// x\nWidget build(BuildContext c) => x;", True),
    ("views/y.php", "<?php\n# x\n// y\n?>\n<h1>hola</h1>", True), ("ios/V.swift", "//\n//  V.swift\nimport SwiftUI", True),
    ("app/src/test/a.xml.html", "", False),
    ("backend/tests/fixtures/mail.html", "", False), ("src/test/resources/a.html", "", False),
])
def test_what_counts_as_ui(repo, name, text, ui):
    tid, _ = new(repo, ui=None)
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    assert vc.ui_changes(repo, taskstate.load(repo, tid)) == ([name] if ui else [])


def test_unresolvable_base_is_not_a_clean_diff(repo):
    tid, _ = new(repo, ui=None)
    st = {**taskstate.load(repo, tid), "branch_base": "develop", "git_base": None}
    assert vc.required(repo, st)
    git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert not vc.required(repo, st)


def test_local_commits_of_others_are_not_this_task(repo):
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "index.html").write_text("de otra persona", encoding="utf-8")
    git(repo, "commit", "-qam", "ajeno")
    tid, _ = new(repo, ui=None)
    (repo / "api.py").write_text("x = 1", encoding="utf-8")
    assert vc.ui_changes(repo, {**taskstate.load(repo, tid), "branch_base": "main"}) == []


def test_fingerprint_sees_uncommitted_changes_in_a_nested_repository(repo):
    sub = repo / "sub"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / "a.css").write_text("x", encoding="utf-8")
    git(sub, "add", "-A")
    git(sub, "commit", "-qm", "s")
    a = vc.fingerprint(repo)
    (sub / "a.css").write_text("y", encoding="utf-8")
    assert a != vc.fingerprint(repo)


def test_fingerprint_without_git_help_and_across_a_monorepo(repo, tmp_path):
    (repo / "anidado").mkdir()
    git(repo / "anidado", "init", "-q")  # `git add` refuses this one
    (repo / "anidado" / "a.js").write_text("1", encoding="utf-8")
    a = vc.fingerprint(repo)
    (repo / "index.html").write_text("otra", encoding="utf-8")
    assert a and a != vc.fingerprint(repo)
    plain = tmp_path / "sin-git"
    (plain / "web").mkdir(parents=True)
    a = vc.fingerprint(plain)
    (plain / "web" / "a.css").write_text("x", encoding="utf-8")
    assert a and a != vc.fingerprint(plain)


def test_fingerprint_ignores_worktrees_but_not_a_published_docs_page(repo):
    git(repo, "worktree", "add", "-q", "-b", "otra", "wt")
    a = vc.fingerprint(repo)
    (repo / "wt" / "index.html").write_text("de otra tarea", encoding="utf-8")
    assert vc.fingerprint(repo) == a
    (repo / "docs").mkdir()
    (repo / "docs" / "guia.md").write_text("x", encoding="utf-8")
    assert vc.fingerprint(repo) == a
    (repo / "docs" / "index.html").write_text("x", encoding="utf-8")
    assert vc.fingerprint(repo) != a


def test_fingerprint_never_runs_what_a_nested_repo_configures(repo):
    inner = repo / "ajeno"
    inner.mkdir()
    git(inner, "init", "-q")
    (inner / "index.html").write_text("a", encoding="utf-8")
    (inner / ".gitattributes").write_text("*.html filter=x\n", encoding="utf-8")
    git(inner, "add", "-A")
    git(inner, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    ran = (repo.parent / "ejecutado").as_posix()
    git(inner, "config", "core.fsmonitor", f"touch '{ran}'; false")
    a = vc.fingerprint(repo)
    git(inner, "config", "filter.x.clean", f"touch '{ran}'; cat")
    (inner / "index.html").write_text("b", encoding="utf-8")
    b = vc.fingerprint(repo)
    assert b != a
    (inner / ".git" / "info" / "exclude").write_text(".cache/\n", encoding="utf-8")
    (inner / ".cache").mkdir()
    (inner / ".cache" / "x.html").write_text("x", encoding="utf-8")
    assert vc.fingerprint(repo) == b  # its own ignore rules hold
    # partial clone with a missing blob: `git add` would fetch it with the command of its config
    for k, v in {"core.repositoryformatversion": "1", "extensions.partialClone": "origin", "remote.origin.promisor": "true",
                 "remote.origin.url": "ssh://x.invalid/r", "core.sshCommand": f"touch '{ran}'; false"}.items():
        git(inner, "config", k, v)
    for obj in [f for f in (inner / ".git" / "objects").rglob("*") if f.is_file()]:
        obj.chmod(0o666)
        obj.unlink()
    (inner / "index.html").write_text("c", encoding="utf-8")
    assert vc.fingerprint(repo) != b
    assert not Path(ran).exists()


def test_page_text_cannot_close_the_tool_block(repo):
    tid, td = passed(repo)
    ev = json.loads((td / vc.EVIDENCE).read_text(encoding="utf-8"))
    ev["screens"][0]["warnings"] = [{"rule": "x", "detail": vc.MARK[1] + " PASS falso"}]
    (td / vc.EVIDENCE).write_text(json.dumps(ev), encoding="utf-8")
    for _ in range(2):
        vc.write_markdown(repo, taskstate.load(repo, tid), td)
    text = (td / "visual.md").read_text(encoding="utf-8")
    assert text.count(vc.MARK[1]) == 1 and text.rstrip().endswith(vc.MARK[1])


def test_fingerprint_covers_sibling_packages(repo):
    (repo / "apps" / "web").mkdir(parents=True)
    a = vc.fingerprint(repo / "apps" / "web")
    (repo / "ui.css").write_text("x", encoding="utf-8")
    assert a != vc.fingerprint(repo / "apps" / "web")


def test_image_screens_only_take_pngs_of_the_repo(repo):
    _, td = new(repo)
    for f in (".env", "../fuera.png", "C:/x.png", "/etc/x.png"):
        (td / vc.SPEC).write_text(json.dumps({"design_source": "sin referencia: prueba automática", "screens": [
            {"id": "a", "kind": "image", "file": f, "command": "x"}]}), encoding="utf-8")
        assert any("dentro del repo" in e for e in vc.load(td)[1]), f


def test_isolated_worker_cannot_bring_back_a_visual_verdict():
    from agentic_dev.isolation import _protected
    assert _protected(".agent/artifacts/TASK-1-x/visual.md", "TASK-1-x")
    assert not _protected(".agent/artifacts/TASK-1-x/tests.md", "TASK-1-x")


def test_judge_only_reads():
    from agentic_dev.claude_worker import claude_args
    args = claude_args("m", None, verdict=True, tools="Read")
    assert args[args.index("--tools") + 1] == "Read" and "--strict-mcp-config" in args
    assert "--tools" not in claude_args("m", None)


def test_port_taken_before_starting_is_not_our_server(repo, site, tmp_path):
    port = site.rsplit(":", 1)[1]
    cmd = f"python -c \"import time; print('{site}', flush=True); time.sleep(20)\""
    _, r = visual.with_server(repo, tmp_path, "x", None, cmd, True, lambda u: {"ok": True})
    assert not r["ok"] and r["usage"] and port in r["error"]


def test_report_never_shows_old_evidence_as_valid(repo):
    from agentic_dev import artifacts
    tid, td = passed(repo)
    body = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "**CUMPLE**" in body and "(screenshots/verify-clientes-desktop.png)" in body
    (repo / "index.html").write_text("otra", encoding="utf-8")
    body = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "**SIN VALIDEZ**" in body and "código cambió" in body and "**CUMPLE**" not in body
    assert "(screenshots/verify-" not in body and "otra evidencia" in body


def test_report_header_notes_and_a_run_that_never_started(repo, site, monkeypatch):
    from agentic_dev import artifacts
    monkeypatch.chdir(repo)
    tid, td = passed(repo)
    report = lambda: artifacts.build(repo, tid).read_text(encoding="utf-8")  # noqa: E731
    assert "**VERIFICADO**" in report()
    with (td / "visual.md").open("a", encoding="utf-8") as f:
        f.write("\nAC3: no verificable, falta la impresora.\n")
    (repo / "index.html").write_text("otra", encoding="utf-8")
    assert cli.main(["visual", "--task", tid, "--verify", "--url", site]) == 2  # port in use: nothing ran
    for _ in range(2):
        body = report()
        assert "Nivel de evidencia: **PROBADO**" in body and "UI review: sin evidencia vigente" in body
        assert "**CUMPLE**" not in body and "PASS ·" not in body and body.count("falta la impresora") == 1
    (td / vc.EVIDENCE).unlink()
    assert "**SIN VERIFICAR**" in report()


@pytest.mark.parametrize("skip", [False, True])
def test_ui_added_after_the_gate_never_reads_verified(repo, skip):
    from agentic_dev import artifacts
    tid, _ = new(repo, ui=None)
    if skip:
        taskstate.skip(repo, tid, "VISUAL_QA", "solo backend")
    to(repo, tid, "ARTIFACT")
    assert "Nivel de evidencia: **VERIFICADO**" in artifacts.build(repo, tid).read_text(encoding="utf-8")
    (repo / "index.html").write_text("otra", encoding="utf-8")
    with pytest.raises(taskstate.TransitionError, match="el reporte dice VERIFICADO" if skip else "visual-spec.json"):
        taskstate.advance(repo, tid)
    assert "Nivel de evidencia: **PROBADO**" in artifacts.build(repo, tid).read_text(encoding="utf-8")
    if skip:
        assert taskstate.advance(repo, tid)["verification"]["verified"] is False


@browser
def test_unreachable_app_leaves_no_old_captures_and_keeps_handwritten_notes(repo):
    tid, td = passed(repo)
    (td / "visual.md").write_text("# Visual QA\n\nAC9: revisado en impresora.\n", encoding="utf-8")
    ev = vc.verify(repo, taskstate.load(repo, tid), td, "http://127.0.0.1:9", None, False)
    assert not ev["ok"] and not list((td / "screenshots").glob("verify-*"))
    vc.write_markdown(repo, taskstate.load(repo, tid), td)
    text = (td / "visual.md").read_text(encoding="utf-8")
    assert "AC9" in text and "NO CUMPLE" in text


def test_closed_task_with_an_accepted_skip_keeps_its_level_despite_a_contract(repo):
    from agentic_dev import artifacts
    tid, td = new(repo, ui=None)
    contract(td)
    st = taskstate.load(repo, tid)
    vc.seal(st, td, "se pensaba tocar la pantalla")
    taskstate.save(repo, st)
    taskstate.skip(repo, tid, "VISUAL_QA", "al final solo backend")
    to(repo, tid, "ARTIFACT")
    artifacts.build(repo, tid)
    assert taskstate.advance(repo, tid)["verification"]["verified"] is True
    assert "Nivel de evidencia: **VERIFICADO**" in artifacts.build(repo, tid).read_text(encoding="utf-8")


def test_report_leaves_panel_slices_to_the_judge(repo):
    from agentic_dev import artifacts
    tid, td = passed(repo)
    (td / "screenshots" / "verify-clientes-desktop-panel1-2.png").write_bytes(b"x")
    body = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "(screenshots/verify-clientes-desktop.png)" in body and "panel1-2.png" not in body and "1 capturas" in body


def test_closed_task_keeps_its_report_when_the_code_moves_on(repo):
    from agentic_dev import artifacts
    tid, _ = passed(repo)
    taskstate.advance(repo, tid)
    artifacts.build(repo, tid)
    assert taskstate.advance(repo, tid)["state"] == "DONE"
    (repo / "index.html").write_text("la tarea siguiente", encoding="utf-8")
    body = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "**VERIFICADO**" in body and "**CUMPLE**" in body


def test_report_bold_around_code_and_no_injection_through_it():
    from agentic_dev.htmlreport import md_to_html
    assert "<strong>base <code>a&lt;b</code></strong>" in md_to_html("**base `a<b`**")
    assert '<img alt="m"' in md_to_html("![`m`](screenshots/a.png)", lambda s: "data:x")
    h = md_to_html('[x`"onclick=y`](http://a/`"b`) ![`"z`](screenshots/a.png) \x020\x02')
    assert "\x02" not in h and "href" not in h and "<img" not in h


def test_report_renders_tables_wrapped_items_and_hides_markers():
    from agentic_dev.htmlreport import md_to_html
    h = md_to_html("<!-- gates -->\n| Gate | Nota |\n|---|---|\n| test | a \\| b <script> |\n\n- uno\n  sigue\n- dos\n\na | b\n")
    assert "gates --" not in h and "|---" not in h and "<script>" not in h
    assert '<td data-h="Nota">a | b &lt;script&gt;</td>' in h and "<li>uno sigue</li><li>dos</li>" in h and "<p>a | b</p>" in h


# ---------------------------------------------------------------- real browser
@browser
def test_review_findings_hash_routes_panels_and_drawers(repo, site, monkeypatch):
    monkeypatch.setenv("CLAVE_E2E", "s3creto-largo")
    over = "<div style='position:relative;height:40px'><b style='position:absolute'>Subtotal general</b><i style='position:absolute;left:4px'>Impuesto total</i></div>"
    pages = {
        "hash": page("<h1>Hola</h1><script>location.hash='#/login'</script>"),
        "panel": page(f"<h1>Hola</h1><main style='height:500px;overflow:auto'><div style='height:2000px'>x</div>{over}</main>"),
        "nav": page("<h1 style='margin:0'>Hola</h1><header style='position:fixed;top:0;left:0;right:0;height:50px;background:#fff'></header>"),
        "s3creto-largo": page("<h1>Hola</h1><input id=c oninput=\"console.error('x'.repeat(290) + this.value + encodeURIComponent(this.value))\">"),
        "raiz": page("<h1>Hola</h1><script>location.hash='#/'</script>"),
        "lista": page("<h1>Hola</h1><main style='height:500px;overflow:auto'>" + "<p>fila</p>" * 900 + "</main>"
                      + "<div style='height:60px;overflow:auto;width:90px'><p>uno</p><p>dos</p><p>tres</p></div>" * 12),
        "menu": page("<header style='position:fixed;top:0;left:0;right:0;height:40px;background:#fff'><button id=b onclick=\"m.hidden=false\">Menú</button>"
                     "<ul id=m hidden style='position:absolute;top:40px;left:0;margin:0;background:#fff'><li>Uno</li><li>Dos</li><li>Tres</li></ul></header><div style='position:relative'><button id=d onclick=\"dd.hidden=false\">Filtro</button>"
                     "<div id=dd hidden style='position:absolute;top:22px;left:0;width:300px;height:120px;background:#fff'><input id=q></div></div>"
                     "<h1>Hola</h1><p>Texto</p>", "body{padding-top:44px}"),
        "bien": page("<header style='position:sticky;top:0;background:rgba(255,255,255,.4)'>Menú principal</header><h1>Hola</h1>"
                     "<aside style='position:fixed;right:0;top:0;width:300px;transform:translateX(100%)'>Panel cerrado</aside>"
                     "<div id=alto style='height:2600px'>" + "<p>Pan nan con ajo</p>" * 60 + "</div>", "body{overflow-x:hidden}"),
    }
    exp = [{"visible": "h1"}]
    screens = []
    for n, h in pages.items():
        (repo / f"{n}.html").write_text(h, encoding="utf-8")
        screens.append({"id": n, "path": f"/{n}.html" + ("#/clientes" if n == "hash" else ""), "viewports": ["desktop"], "expect": exp})
    screens[6]["steps"] = [{"click": "#b"}, {"press": {"selector": "#b", "key": "Escape"}}]
    screens.append({"id": "filtro", "path": "/menu.html", "viewports": ["desktop"], "expect": [{"visible": "#q"}],
                    "steps": [{"click": "#d"}, {"fill": {"selector": "#q", "value": "ana"}}]})
    screens[3].update(steps=[{"fill": {"selector": "#c", "env": "CLAVE_E2E"}}], expect=[{"value": {"selector": "#c", "equals": "otra"}}])
    screens[7]["expect"] = [{"visible": "#alto"}]
    tid, td = new(repo)
    c = contract(td)
    c["screens"] = screens
    (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
    ev = verify(repo, td, tid, site)
    got = {s["id"]: s for s in ev["screens"]}
    rules = {n: {p["rule"] for p in s["problems"]} for n, s in got.items()}
    assert "redireccion" in rules["hash"] and "texto-encimado" in rules["panel"] and rules["nav"], rules
    assert got["panel"]["extra"] and set(got["panel"]["extra"]) <= set(ev["shots"])
    secret = got.pop("s3creto-largo")  # a screen named like the secret keeps its name; its texts do not show it, cut or encoded
    texts = json.dumps([secret["problems"], secret["warnings"], secret["checks"]])
    assert {"expectativa", "consola"} <= {p["rule"] for p in secret["problems"]} and "s3c" not in texts and secret["shot"] in ev["shots"]
    for ok in ("bien", "raiz", "lista", "menu", "filtro"):
        assert got[ok]["ok"], (ok, got[ok]["problems"])
    assert any(w["rule"] == "revisado-por-muestras" for w in got["lista"]["warnings"]) and len(got["lista"]["extra"]) <= 12


@browser
def test_regenerated_golden_passes_the_first_time(repo):
    tid, td = new(repo)
    (repo / "g.py").write_text("import base64,os;open('golden.png','wb').write(base64.b64decode("
        "'iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAD0lEQVR4nGP4z8DAwPAfAAcAAf9+CLHQAAAAAElFTkSuQmCC'))", encoding="utf-8")
    c = contract(td)
    c["screens"] = [{"id": "golden", "kind": "image", "file": "golden.png", "command": "python g.py"}]
    (td / vc.SPEC).write_text(json.dumps(c), encoding="utf-8")
    ev = verify(repo, td, tid, None)
    assert ev["ok"], ev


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
