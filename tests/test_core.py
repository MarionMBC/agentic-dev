import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agentic_dev import artifacts, knowledge, scaffold, taskstate  # noqa: E402
from agentic_dev.discover import discover  # noqa: E402
from agentic_dev.util import redact  # noqa: E402

_spec = importlib.util.spec_from_file_location("guard", ROOT / "hermes" / "plugins" / "agentic-dev" / "guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


# ---------------------------------------------------------------- guard
@pytest.mark.parametrize("cmd,cat", [
    ("git push origin main", "push"),
    ("git push --force origin main", "force-push"),
    ("git push -f", "force-push"),
    ("git merge feature/x", "merge"),
    ("git rebase main", "rebase"),
    ("git reset --hard HEAD~3", "destructive-git"),
    ("git branch -D old", "delete-branch"),
    ("firebase deploy --only hosting", "deploy"),
    ("npx vercel --prod", "deploy"),
    ("kubectl apply -f k8s/", "deploy"),
    ("terraform apply -auto-approve", "cloud-infra"),
    ("psql -c 'DROP DATABASE app'", "drop-database"),
    ("npx prisma migrate reset --force", "drop-database"),
    ("rm -rf src", "mass-delete"),
    ("rm -rf /", "mass-delete"),
    ("Remove-Item -Recurse -Force C:\\proj\\src", "mass-delete"),
    ("npm publish", "publish"),
    ("cat .env", "read-secrets"),
    ("Get-Content .env.production", "read-secrets"),
    ("gh pr merge 12", "remote-write"),
])
def test_guard_blocks_high_impact(cmd, cat):
    assert guard.classify("terminal", {"command": cmd})[0] == cat


@pytest.mark.parametrize("cmd", [
    "git status", "git diff --stat", "git log --oneline -5", "git merge --abort", "git rebase --continue",
    "npm run build", "npm test", "rm -rf node_modules", "rm -rf dist", "cat .env.example", "pytest -q",
    "firebase emulators:start", "docker compose up -d", "git push --dry-run-not-a-thing" and "git fetch origin",
    "DELETE FROM users WHERE id = 3",
])
def test_guard_allows_normal_dev(cmd):
    assert guard.classify("terminal", {"command": cmd}) is None


def test_guard_secret_files():
    assert guard.classify("read_file", {"path": "C:/proj/.env"})[0] == "read-secrets"
    assert guard.classify("read_file", {"path": "proj/.env.local"})[0] == "read-secrets"
    assert guard.classify("read_file", {"path": "proj/.env.example"}) is None
    assert guard.classify("write_file", {"path": "keys/id_rsa"})[0] == "write-secrets"
    assert guard.classify("read_file", {"path": "src/environment.ts"}) is None


def test_guard_decide_modes(monkeypatch, tmp_path):
    # Aislado de la máquina: sin esto lee ~/.agentic-dev/policy.json real, y un `allow`
    # del usuario (p. ej. read-secrets) o su `autonomy` cambian el resultado del test.
    monkeypatch.setattr(guard, "_policy_file", lambda: str(tmp_path / "policy.json"))
    monkeypatch.delenv("HERMES_YOLO_MODE", raising=False)
    monkeypatch.delenv("AGENTIC_DEV_ALLOW", raising=False)
    monkeypatch.delenv("AGENTIC_DEV_AUTONOMY", raising=False)
    assert guard.decide("terminal", {"command": "git push"})["action"] == "approve"
    assert guard.decide("terminal", {"command": "cat .env"})["action"] == "block"
    monkeypatch.setenv("HERMES_YOLO_MODE", "1")
    assert guard.decide("terminal", {"command": "git push"})["action"] == "block"
    monkeypatch.setenv("AGENTIC_DEV_ALLOW", "push")
    assert guard.decide("terminal", {"command": "git push"}) is None
    assert guard.decide("terminal", {"command": "firebase deploy"})["action"] == "block"


# ---------------------------------------------------------------- redaction
def test_redact():
    s = "token=ghp_abcdefghijklmnopqrstuvwxyz123456 and API_KEY: sk-live-1234567890abcdefgh"  # gitleaks:allow
    r = redact(s)
    assert "ghp_abcdefghijklmnop" not in r and "1234567890abcdefgh" not in r
    assert "REDACTED" in r


# ---------------------------------------------------------------- repo fixture
@pytest.fixture
def repo(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "demo", "scripts": {"build": "vite build", "lint": "eslint .", "test": "vitest run", "dev": "vite"},
        "dependencies": {"react": "^19", "express": "^5"}, "devDependencies": {"vite": "^7", "vitest": "^3", "typescript": "^5", "eslint": "^9"},
    }), encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.tsx").write_text("export default function App(){return null}", encoding="utf-8")
    (tmp_path / "src" / "user-service.ts").write_text("export {}", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=supersecretvalue123", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# Reglas del equipo\n\nNo tocar legacy/.\n", encoding="utf-8")
    return tmp_path


def test_discover(repo):
    d = discover(repo)
    assert "React" in d["stack"]["framework"]
    assert "Express" in d["stack"]["backend"]
    assert "Vitest" in d["stack"]["test"]
    assert d["package_managers"] == ["npm"]
    assert d["commands"]["build"] == "npm run build"
    assert d["commands"]["typecheck"] == "npx tsc --noEmit"
    assert set(d["app_kind"]) == {"web-frontend", "backend"}
    assert d["env_files"] == [".env"]
    assert "supersecretvalue123" not in json.dumps(d)


def test_scaffold_idempotent_and_preserves_agents_md(repo):
    d = discover(repo)
    scaffold.scaffold(repo, d, {"use": []})
    text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "No tocar legacy/." in text and scaffold.MARK_BEGIN in text
    (repo / ".agent" / "conventions.md").write_text("# mías\nregla humana\n", encoding="utf-8")
    cfg = json.loads((repo / ".agent" / "config.json").read_text(encoding="utf-8"))
    cfg["commands"]["test"] = "npm run test:ci"
    (repo / ".agent" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    r2 = scaffold.scaffold(repo, d, {"use": []})
    assert "regla humana" in (repo / ".agent" / "conventions.md").read_text(encoding="utf-8")
    assert json.loads((repo / ".agent" / "config.json").read_text(encoding="utf-8"))["commands"]["test"] == "npm run test:ci"
    assert (repo / "AGENTS.md").read_text(encoding="utf-8").count(scaffold.MARK_BEGIN) == 1
    assert r2["agents_md"] == "AGENTS.md: unchanged"


def test_scaffold_prefers_hermes_md(repo):
    (repo / ".hermes.md").write_text("# hermes rules\n", encoding="utf-8")
    r = scaffold.scaffold(repo, discover(repo), {"use": []})
    assert r["agents_md"].startswith(".hermes.md")


# ---------------------------------------------------------------- state machine
@pytest.fixture
def task(repo):
    scaffold.scaffold(repo, discover(repo), {"use": []})
    st = taskstate.new_task(repo, "Agregar login", "quiero login con email")
    return repo, st["id"]


def _to(repo, tid, state):
    while taskstate.load(repo, tid)["state"] != state:
        st = taskstate.load(repo, tid)
        if st["state"] == "SPEC":
            (taskstate.task_dir(repo, tid) / "spec.md").write_text("# spec", encoding="utf-8")
        taskstate.advance(repo, tid)


def test_spec_required(task):
    repo, tid = task
    taskstate.advance(repo, tid)
    with pytest.raises(taskstate.TransitionError, match="spec.md"):
        taskstate.advance(repo, tid)


def test_fix_loop_bounded(task):
    repo, tid = task
    _to(repo, tid, "TEST")
    states = []
    for i in range(4):
        st = taskstate.fail(repo, tid, f"test falló {i}", signature=f"err {i}")
        states.append(st["state"])
        if st["state"] == "FIX":
            taskstate.retest(repo, tid)
    assert states == ["FIX", "FIX", "FIX", "BLOCKED"]
    with pytest.raises(taskstate.TransitionError):
        taskstate.advance(repo, tid)
    st = taskstate.resume(repo, tid, "TEST", "humano ajustó entorno")
    assert st["state"] == "TEST" and st["attempts"] == {}


def test_same_error_blocks_early(task):
    repo, tid = task
    _to(repo, tid, "TEST")
    taskstate.fail(repo, tid, "x", signature="TypeError: a is undefined")
    taskstate.retest(repo, tid)
    taskstate.fail(repo, tid, "x", signature="TypeError: a is undefined")
    taskstate.retest(repo, tid)
    st = taskstate.fail(repo, tid, "x", signature="TypeError: a is undefined")
    assert st["state"] == "BLOCKED" and "no converge" in st["blocked_reason"]


def test_total_fix_cycles_cap(task):
    repo, tid = task
    _to(repo, tid, "TEST")
    st = None
    for i in range(10):
        st = taskstate.load(repo, tid)
        if st["state"] == "BLOCKED":
            break
        gate = st["state"]
        st = taskstate.fail(repo, tid, f"{gate} fail", signature=f"s{i}")
        if st["state"] == "FIX":
            taskstate.retest(repo, tid)
            # alternate gates so the per-gate limit isn't what stops us
            if i % 2 == 0:
                taskstate.advance(repo, tid)  # TEST -> REVIEW
    assert st["state"] == "BLOCKED"
    assert st["fix_cycles"] <= st["limits"]["total_fix_cycles"] + 1


def test_skip_and_artifact(task):
    repo, tid = task
    taskstate.skip(repo, tid, "VISUAL_QA", "sin UI")
    with pytest.raises(taskstate.TransitionError):
        taskstate.skip(repo, tid, "TEST", "no quiero")
    _to(repo, tid, "ARTIFACT")
    st = taskstate.load(repo, tid)
    assert any("SKIPPED" in h["note"] for h in st["history"])
    assert st["verification"] == {"implemented": True, "tested": True, "verified": True}
    with pytest.raises(taskstate.TransitionError, match="report.md"):
        taskstate.advance(repo, tid)
    rp = artifacts.build(repo, tid)
    body = rp.read_text(encoding="utf-8")
    assert "gates técnicos: NO ejecutados" in body and "security scan: NO ejecutado" in body
    assert "UI review: omitido" in body
    assert taskstate.advance(repo, tid)["state"] == "DONE"


# ---------------------------------------------------------------- knowledge
def test_knowledge_dedup_and_search(task):
    repo, _ = task
    p, s1 = knowledge.learn(repo, "common", "ERR_MODULE_NOT_FOUND: Cannot find module 'x'", "ESM sin extensión", "añadir .js")
    _, s2 = knowledge.learn(repo, "common", "ERR_MODULE_NOT_FOUND: cannot find module 'x'", "otra", "otra")
    assert (s1, s2) == ("added", "duplicate")
    hits = knowledge.search(repo, "cannot find module")
    assert hits and "ESM" in hits[0]["entry"]


# ---------------------------------------------------------------- enforcement without agent cooperation
def test_direct_test_runner_limit():
    guard._direct_test_runs.clear()
    args = {"command": "npx vitest run"}
    results = [guard.check_direct_tests("s1", "terminal", args, task_open=True) for _ in range(5)]
    assert results[:3] == [None, None, None]
    assert results[3]["action"] == "block" and "agentic-dev gates" in results[3]["message"]
    assert guard.check_direct_tests("s2", "terminal", args, task_open=False) is None
    assert guard.check_direct_tests("s3", "terminal", {"command": "agentic-dev gates --task TASK-001"}, task_open=True) is None
    assert guard.check_direct_tests("s4", "terminal", {"command": "npm run build"}, task_open=True) is None


def test_gates_auto_fail_enforces_limits(task, monkeypatch, capsys):
    from agentic_dev import cli
    repo, tid = task
    _to(repo, tid, "TEST")
    cfg_p = repo / ".agent" / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    cfg["commands"] = {"test": 'python -c "import sys; print(\'Error: boom\'); sys.exit(1)"'}
    cfg_p.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.chdir(repo)
    codes = []
    for _ in range(3):
        codes.append(cli.main(["gates", "--task", tid]))
        if taskstate.load(repo, tid)["state"] == "FIX":
            taskstate.retest(repo, tid)
    st = taskstate.load(repo, tid)
    # same error signature 3 times -> BLOCKED without the agent ever calling `task fail`
    assert codes == [2, 2, 3] and st["state"] == "BLOCKED"
    # a gate run outside its own step does not touch the state machine
    assert cli.main(["gates"]) == 1


def test_artifact_html_is_publishable(task):
    repo, tid = task
    d = taskstate.task_dir(repo, tid)
    (d / "screenshots").mkdir(exist_ok=True)
    png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
    (d / "screenshots" / "after-desktop-home.png").write_bytes(png)
    (d / "spec.md").write_text("# Spec\n\n- criterio `a<b>`\n\n```\n<script>x</script>\n```\n", encoding="utf-8")
    artifacts.build(repo, tid)
    st = taskstate.load(repo, tid)
    page = Path(st["report_html"]).read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>") and "<title>" in page
    assert "data:image/png;base64," in page  # screenshots inline: one-file artifact
    assert "<script>" not in page and "&lt;script&gt;" in page  # report text escaped
    assert "<code>a&lt;b&gt;</code>" in page
    st["artifact_url"] = "https://claude.ai/artifact/xyz"
    taskstate.save(repo, st)
    body = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "https://claude.ai/artifact/xyz" in body


def test_block_external_and_resume(tmp_path):
    st = taskstate.new_task(tmp_path, "Voz", "regenerar frases")
    st = taskstate.block(tmp_path, st["id"], "cuota agotada")
    assert st["state"] == "BLOCKED" and st["blocked_reason"].startswith("externo:")
    assert st["fix_cycles"] == 0
    with pytest.raises(taskstate.TransitionError):
        taskstate.block(tmp_path, st["id"], "otra vez")
    st = taskstate.resume(tmp_path, st["id"], "DISCOVER", "cuota renovada")
    assert st["state"] == "DISCOVER"
