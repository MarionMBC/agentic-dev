import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agentic_dev import artifacts, formal, taskstate  # noqa: E402


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".agent" / "artifacts").mkdir(parents=True)
    return tmp_path


def _write(repo, tid, name, text):
    p = taskstate.task_dir(repo, tid) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _to_verdict(repo):
    st = taskstate.new_task(repo, "P vs NP", "resolver", kind="research")
    tid = st["id"]
    taskstate.advance(repo, tid)  # DISCOVER -> SURVEY
    for state, fname in [("SURVEY", "survey.md"), ("ROUTES", "routes.md"), ("ATTACK", "attack-gct.md"),
                         ("VERIFY", "verify.md")]:
        with pytest.raises(taskstate.TransitionError):
            taskstate.advance(repo, tid)
        _write(repo, tid, fname, f"# {state}\nok\n")
        assert taskstate.advance(repo, tid)["state"] != state
    taskstate.skip(repo, tid, "COMPUTE", "sin experimento")
    st = taskstate.load(repo, tid)
    assert st["state"] == "COMPUTE"
    return tid


def test_research_pipeline_requires_files_and_reaches_verdict(repo):
    tid = _to_verdict(repo)
    st = taskstate.advance(repo, tid)
    assert st["state"] == "VERDICT"
    assert st["verification"] == {"implemented": True, "tested": True, "verified": False}


def test_verdict_line_required(repo):
    tid = _to_verdict(repo)
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", "# Veredicto\nsin línea\n")
    with pytest.raises(taskstate.TransitionError, match="Resultado"):
        taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", "**Resultado:** OBSTRUCCIÓN\n")
    assert taskstate.advance(repo, tid)["state"] == "ARTIFACT"


@pytest.mark.parametrize("verdict", ["PRUEBA", "REFUTACIÓN"])
def test_resolving_verdict_needs_formal_check(repo, verdict, tmp_path):
    tid = _to_verdict(repo)
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", f"Resultado: {verdict}\n")
    with pytest.raises(taskstate.TransitionError, match="verificada por máquina"):
        taskstate.advance(repo, tid)
    proj = tmp_path / "lean"
    proj.mkdir()
    (proj / "Main.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
    good = {"status": "passed", "sorry": 0, "extra_axioms": [], "theorem": "t", "project": str(proj),
            "sources_sha256": formal.sources_hash(proj)}
    for bad in ({"status": "passed"}, [], {**good, "sorry": None}, {**good, "extra_axioms": ["X"]},
                {**good, "sources_sha256": "0" * 64}):
        _write(repo, tid, "formal/formal-check.json", json.dumps(bad))
        with pytest.raises(taskstate.TransitionError):
            taskstate.advance(repo, tid)
    _write(repo, tid, "formal/formal-check.json", json.dumps(good))
    (proj / "Main.lean").write_text("theorem t : True := sorry\n", encoding="utf-8")  # proof edited afterwards
    with pytest.raises(taskstate.TransitionError):
        taskstate.advance(repo, tid)
    (proj / "Main.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
    assert taskstate.advance(repo, tid)["state"] == "ARTIFACT"


@pytest.mark.parametrize("text", ["Resultado: PRUEBA\nResultado: ABIERTO\n", "nada\n", "Resultado: QUIZÁS\n"])
def test_bad_verdict_lines(repo, text):
    tid = _to_verdict(repo)
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", text)
    with pytest.raises(taskstate.TransitionError):
        taskstate.advance(repo, tid)


def test_scan_sources_ignores_comments(tmp_path):
    (tmp_path / "A.lean").write_text("-- sorry here\n/- admit -/\ntheorem a : True := sorry\naxiom foo : False\n",
                                     encoding="utf-8")
    r = formal.scan_sources(tmp_path)
    assert r["sorry"] == 1 and r["declared_axioms"] == ["A.lean:foo"]


def test_research_fail_retest_returns_to_failed_gate(repo):
    tid = _to_verdict(repo)
    st = taskstate.load(repo, tid)
    st["state"] = "VERIFY"
    taskstate.save(repo, st)
    taskstate.fail(repo, tid, "hueco")
    assert taskstate.retest(repo, tid)["state"] == "VERIFY"


def test_report_flags_resolving_verdict_without_proof(repo):
    tid = _to_verdict(repo)
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", "Resultado: OBSTRUCCIÓN\n")
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", "Resultado: PRUEBA\n")  # edited after the gate
    text = artifacts.build(repo, tid).read_text(encoding="utf-8")
    assert "NO VÁLIDO" in text



def test_research_gates_fail_and_code_gates_rejected(repo):
    st = taskstate.new_task(repo, "x", "y", kind="research")
    tid = st["id"]
    with pytest.raises(taskstate.TransitionError):
        taskstate.skip(repo, tid, "VISUAL_QA", "no aplica")
    with pytest.raises(taskstate.TransitionError):
        taskstate.resume(repo, tid, "TEST", "n")
    tid = _to_verdict(repo)
    st = taskstate.load(repo, tid)
    st["state"] = "VERIFY"
    taskstate.save(repo, st)
    assert taskstate.fail(repo, tid, "hueco en lema 3")["state"] == "FIX"


def test_code_task_unchanged(repo):
    st = taskstate.new_task(repo, "feat", "req")
    assert "kind" not in st  # panel.py classifies code tasks by title
    with pytest.raises(taskstate.TransitionError):
        taskstate.skip(repo, st["id"], "COMPUTE", "x")


def test_research_report(repo):
    tid = _to_verdict(repo)
    taskstate.advance(repo, tid)
    _write(repo, tid, "verdict.md", "Resultado: ABIERTO\n")
    taskstate.advance(repo, tid)
    rp = artifacts.build(repo, tid)
    text = rp.read_text(encoding="utf-8")
    assert "veredicto: **ABIERTO**" in text
    assert "Ataque: gct" in text
    assert "security scan" not in text and "Sugerencia git" not in text
