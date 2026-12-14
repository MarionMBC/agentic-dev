"""V2.1 quality: ast-grep rules init, mutation gate on changed files, mutation score parsing, Lighthouse wiring,
discovery of structural/mutation/Flutter e2e commands."""
import json
import shlex
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentic_dev import discover, gates, quality, visual  # noqa: E402


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("r\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


# ------------------------------------------------------------------ ast-grep rules
def test_rules_init_per_language_and_idempotent(tmp_path):
    (tmp_path / "app.py").write_text("", encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "x.tsx").write_text("", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("", encoding="utf-8")  # ignored dir: no javascript rules
    acts = quality.rules_init(tmp_path)
    assert "creado sgconfig.yml" in acts
    assert sorted(p.name for p in (tmp_path / ".agent" / "rules").iterdir()) == ["python.yml", "tsx.yml"]
    (tmp_path / ".agent" / "rules" / "python.yml").write_text("# mía\n", encoding="utf-8")
    again = quality.rules_init(tmp_path)
    assert "conservado .agent/rules/python.yml" in again and "creado sgconfig.yml" not in again
    assert (tmp_path / ".agent" / "rules" / "python.yml").read_text(encoding="utf-8") == "# mía\n"


def test_rules_init_warns_when_existing_sgconfig_lacks_agent_rules(tmp_path):
    (tmp_path / "sgconfig.yml").write_text("ruleDirs:\n  - rules\n", encoding="utf-8")
    acts = quality.rules_init(tmp_path, langs=set())
    assert any("agregarlo a mano" in a for a in acts)
    assert (tmp_path / "sgconfig.yml").read_text(encoding="utf-8") == "ruleDirs:\n  - rules\n"


def test_rule_bodies_have_unique_ids_and_language():
    import re
    ids = []
    for _, (name, body) in quality._LANG_FILES.items():
        text = body()
        for doc in text.split("\n---\n"):
            assert re.search(r"^language: \w+", doc, re.M) and re.search(r"^severity: (error|warning)", doc, re.M)
            ids.append(re.search(r"^id: (\S+)", doc, re.M).group(1))
    assert len(ids) == len(set(ids))


def test_ast_grep_cmd_prefers_local_binary_and_never_sg(monkeypatch):
    monkeypatch.setattr(quality, "which", lambda n: "/usr/bin/ast-grep" if n == "ast-grep" else None)
    assert quality.ast_grep_cmd() == "ast-grep scan {changed}"
    monkeypatch.setattr(quality, "which", lambda n: None)
    assert quality.ast_grep_cmd() == f"npx -y -p @ast-grep/cli@{quality.AST_GREP_PIN} ast-grep scan {{changed}}"


# ------------------------------------------------------------------ mutation: changed files + placeholders
def test_changed_sources_excludes_tests_and_non_source(repo):
    (repo / "src" / "a.py").write_text("x = 2\n", encoding="utf-8")                # modified, uncommitted
    (repo / "src" / "new.ts").write_text("export const y = 1\n", encoding="utf-8")  # untracked
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("", encoding="utf-8")
    (repo / "src" / "b.test.ts").write_text("", encoding="utf-8")
    (repo / "test.js").write_text("", encoding="utf-8")       # root-level test runner script
    (repo / "src" / "testing.py").write_text("", encoding="utf-8")  # a module merely named like a test: source
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    assert sorted(quality.changed_sources(repo, "main")) == ["src/a.py", "src/new.ts", "src/testing.py"]


def test_changed_sources_includes_committed_since_base(repo):
    _git(repo, "checkout", "-q", "-b", "feat")
    (repo / "src" / "c.py").write_text("c = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c")
    assert quality.changed_sources(repo, "main") == ["src/c.py"]
    assert quality.changed_sources(repo, "no-such-ref") == []  # bad base: nothing, never an exception


def test_expand_placeholders_quotes_paths():
    files = ["src/a b.ts", "src/c.py", "-weird.ts"]
    out = quality.expand_placeholders("x {files} | y --mutate {files_csv} | z {modules}", files)
    q = (lambda s: f'"{s}"') if os.name == "nt" else shlex.quote  # shlex leaves already-safe words bare
    assert q("src/a b.ts") in out and q("./-weird.ts") in out  # leading '-' never reads as a flag
    assert "--mutate " + q("src/a b.ts,src/c.py,-weird.ts") in out
    assert out.endswith(q("c.*"))  # src. prefix dropped: mutmut names modules from the package root


def _gates_cfg(root: Path, cmds: dict, quality_cfg: dict | None = None) -> None:
    (root / ".agent").mkdir(exist_ok=True)
    cfg = {"commands": cmds, **({"quality": quality_cfg} if quality_cfg else {})}
    (root / ".agent" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_mutation_gate_skipped_without_changed_files(repo):
    _gates_cfg(repo, {"mutation": "python -c \"print(1)\" {files}"})
    res = gates.run_gates(repo, only=["mutation"], base="main")
    assert res["gates"]["mutation"]["status"] == "skipped" and "sin archivos" in res["gates"]["mutation"]["reason"]
    assert res["passed"]


def test_mutation_gate_runs_on_changed_files_and_reads_stryker_score(repo):
    (repo / "src" / "a.py").write_text("x = 3\n", encoding="utf-8")
    script = repo.parent / f"fake_stryker_{repo.name}.py"  # outside the repo: it would count as a changed source
    report = {"files": {"src/a.py": {"mutants": [{"status": "Killed"}, {"status": "Killed"}, {"status": "Survived"},
                                                   {"status": "NoCoverage"}, {"status": "CompileError"}]}}}
    script.write_text(
        "import json, os, sys\n"
        "assert sys.argv[1:] == ['src/a.py'], sys.argv\n"
        "os.makedirs('reports/mutation', exist_ok=True)\n"
        f"json.dump({report!r}, open('reports/mutation/mutation.json', 'w'))\n", encoding="utf-8")
    _gates_cfg(repo, {"mutation": f'"{sys.executable}" "{script}" {{files}}'})
    res = gates.run_gates(repo, only=["mutation"], base="main")
    g = res["gates"]["mutation"]
    assert g["status"] == "passed", g
    assert g["mutation"]["tool"] == "stryker" and g["mutation"]["score"] == 50.0 and g["mutation"]["total"] == 4
    assert "Mutation score (stryker)" in gates.gates_markdown(res)


def test_mutation_strict_fails_below_threshold_and_without_report(repo):
    (repo / "src" / "a.py").write_text("x = 4\n", encoding="utf-8")
    (repo / "mutants").mkdir()
    stats = repo / "mutants" / "mutmut-cicd-stats.json"
    write = f'"{sys.executable}" -c "import json; json.dump({{\'killed\': 3, \'survived\': 7}}, open(\'mutants/mutmut-cicd-stats.json\', \'w\'))"'
    _gates_cfg(repo, {"mutation": write + " {files}"}, {"mutation": "strict", "mutation_min_score": 60})
    g = gates.run_gates(repo, only=["mutation"], base="main")["gates"]["mutation"]
    assert g["status"] == "failed" and g["mutation"]["score"] == 30.0 and "30.0 < 60" in g["reason"]
    stats.unlink()
    _gates_cfg(repo, {"mutation": f'"{sys.executable}" -c "pass" {{files}}'}, {"mutation": "strict"})
    g = gates.run_gates(repo, only=["mutation"], base="main")["gates"]["mutation"]
    assert g["status"] == "failed" and "no se encontró" in g["reason"]


def test_mutation_score_ignores_stale_reports(tmp_path):
    p = tmp_path / "reports" / "mutation"
    p.mkdir(parents=True)
    (p / "mutation.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
    assert quality.mutation_score(tmp_path, since=time.time() + 60) is None
    assert quality.mutation_score(tmp_path)["score"] is None  # no valid mutants: no score, no division by zero


def test_modules_placeholder_skips_when_no_python_changed(repo):
    (repo / "src" / "only.ts").write_text("export {}\n", encoding="utf-8")
    _gates_cfg(repo, {"mutation": "mutmut run {modules}"})
    assert gates.run_gates(repo, only=["mutation"], base="main")["gates"]["mutation"]["status"] == "skipped"


def test_changed_placeholder_includes_tests_and_skips_when_clean(repo):
    script = repo.parent / f"echo_args_{repo.name}.py"
    script.write_text("import sys, json; print(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    _gates_cfg(repo, {"structural": f'"{sys.executable}" "{script}" {{changed}}'})
    assert gates.run_gates(repo, only=["structural"], base="main")["gates"]["structural"]["status"] == "skipped"
    (repo / "src" / "x.test.ts").write_text("", encoding="utf-8")
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    g = gates.run_gates(repo, only=["structural"], base="main")["gates"]["structural"]
    assert g["status"] == "passed" and json.loads(g["output_tail"].splitlines()[-1]) == ["README.md", "src/x.test.ts"]


def test_long_file_lists_collapse_to_directories(monkeypatch):
    monkeypatch.setattr(quality, "MAX_ARGS_CHARS", 50)
    files = [f"src/feature/file_{i}.ts" for i in range(10)] + ["lib/a.ts"]
    out = quality.expand_placeholders("x {files} | y {files_csv}", files)
    assert "file_3" not in out and "src/feature" in out and "src/feature/**" in out and "lib/**" in out
    mods = quality.expand_placeholders("m {modules}", [f"pkg/sub/mod_{i}.py" for i in range(10)])
    assert mods == "m " + ('"pkg.*"' if os.name == "nt" else "'pkg.*'")  # quoted: no shell glob expansion


def test_gate_order_has_structural_and_mutation():
    assert gates.GATE_ORDER.index("structural") < gates.GATE_ORDER.index("test") < gates.GATE_ORDER.index("mutation")


# ------------------------------------------------------------------ discovery
def test_discovery_structural_and_stryker(tmp_path):
    (tmp_path / "sgconfig.yml").write_text(quality.SGCONFIG, encoding="utf-8")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"},
                                                       "devDependencies": {"@stryker-mutator/core": "^10"}}), encoding="utf-8")
    cmds = discover.discover(tmp_path)["commands"]
    assert cmds["structural"].endswith("scan {changed}")
    assert cmds["mutation"] == "npx stryker run --mutate {files_csv} --reporters json,clear-text"


def test_discovery_stryker_config_without_dependency_is_pinned(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {}}), encoding="utf-8")
    (tmp_path / "stryker.config.mjs").write_text("export default {}", encoding="utf-8")
    assert f"@stryker-mutator/core@{quality.STRYKER_PIN}" in discover.discover(tmp_path)["commands"]["mutation"]


def test_discovery_mutmut(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\n\n[tool.mutmut]\npaths_to_mutate=["src/"]\n', encoding="utf-8")
    assert discover.discover(tmp_path)["commands"]["mutation"] == "mutmut run {modules} && mutmut export-cicd-stats"


@pytest.mark.parametrize("setup,expected", [
    (lambda r: (r / "pubspec.yaml").write_text("name: a\ndev_dependencies:\n  patrol: ^3.0.0\nflutter:\n", encoding="utf-8"),
     "patrol test"),
    (lambda r: ((r / "pubspec.yaml").write_text("name: a\nflutter:\n", encoding="utf-8"), (r / ".maestro").mkdir()),
     "maestro test .maestro"),
    (lambda r: ((r / "pubspec.yaml").write_text("name: a\nflutter:\n", encoding="utf-8"), (r / "integration_test").mkdir()),
     "flutter test integration_test"),
])
def test_discovery_flutter_e2e(tmp_path, setup, expected):
    setup(tmp_path)
    assert discover.discover(tmp_path)["commands"]["e2e"] == expected


# ------------------------------------------------------------------ Lighthouse
def test_lighthouse_failures_thresholds():
    ok = {"performance": 0.9, "accessibility": 0.95, "best-practices": 0.9, "seo": 0.9}
    assert quality.lighthouse_failures(ok) == []
    bad = {**ok, "accessibility": 0.7, "seo": None}
    assert quality.lighthouse_failures(bad) == ["accessibility 0.7 < 0.9", "seo None < 0.8"]
    assert quality.lighthouse_failures({**ok, "performance": 0.3}, {"performance": 0.2}) == []


def test_visual_lighthouse_strict_marks_pages_and_dedupes(monkeypatch, tmp_path):
    calls = []

    def fake_run(url, out_json, desktop, chrome, timeout=240):
        calls.append((url, desktop))
        return {"scores": {"performance": 0.4 if desktop else 0.9, "accessibility": 1, "best-practices": 1, "seo": 1}}
    monkeypatch.setattr(quality, "lighthouse_run", fake_run)
    monkeypatch.setattr(quality, "chromium_path", lambda d: None)
    summary = {"ok": True, "pages": [{"vp": "desktop", "path": "/", "ok": True}, {"vp": "mobile", "path": "/", "ok": True},
                                     {"vp": "tablet", "path": "/", "ok": True}]}
    visual._lighthouse("http://x:1/", tmp_path, "after", summary, "strict", None)
    assert calls == [("http://x:1/", True), ("http://x:1/", False)]  # tablet reuses the mobile run
    assert summary["ok"] is False and summary["pages"][0]["lighthouseFail"] == ["performance 0.4 < 0.5"]
    assert summary["pages"][1]["ok"] is True
    md = visual.visual_markdown([{"label": "after", "ok": False, "url": "u", "pages": [
        {**summary["pages"][0], "consoleErrors": 0, "pageErrors": 0, "httpErrors": 0, "overflow": False, "shot": "a.png"}]}])
    assert "Lighthouse P/A/BP/SEO" in md and "| 40/100/100/100 |" in md and "performance 0.4 < 0.5" in md


def test_visual_markdown_without_lighthouse_keeps_columns():
    md = visual.visual_markdown([{"label": "after", "ok": True, "url": "u", "pages": [
        {"vp": "desktop", "path": "/", "ok": True, "consoleErrors": 0, "pageErrors": 0, "httpErrors": 0,
         "overflow": False, "shot": "a.png", "a11ySerious": 0, "a11yTotal": 0}]}])
    assert "Lighthouse P/A/BP/SEO" not in md and "| 0/0 | a.png |" in md


# ------------------------------------------------------------------ review round 1 regressions (no mocks)
def test_shell_metacharacter_file_names_fail_the_gate_and_are_never_run(repo, tmp_path_factory):
    marker = tmp_path_factory.mktemp("m") / "pwned"
    evil = ["x&whoami&.py", "x&echo PWN>marker&.py", "y%USERNAME%.py", "z|w.py", "q;echo `id`.py"]
    made = []
    for name in evil:
        try:
            (repo / "src" / name).write_text("", encoding="utf-8")
            made.append(name)
        except OSError:
            pass  # name not allowed by this filesystem
    assert made
    (repo / "src" / "ok.py").write_text("", encoding="utf-8")
    script = repo.parent / f"echo_{repo.name}.py"
    script.write_text("import sys, json; print(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    _gates_cfg(repo, {"structural": f'"{sys.executable}" "{script}" {{changed}}'})
    res = gates.run_gates(repo, only=["structural"], base="main")
    g = res["gates"]["structural"]
    assert g["status"] == "failed" and not res["passed"]  # unverified files never count as passed
    assert "renombrarlos" in g["reason"] and all(f"src/{n}" in g["reason"] for n in made)
    assert not marker.exists() and not (repo / "src" / "marker").exists()


def test_framework_route_names_with_dollar_and_hash_are_passed_literally(repo):
    names = ["app/routes/posts.$postId.tsx", "src/routes/$id.tsx", "docs/C#/x.cs", "src/it's.py", "src/{changed}.py"]
    for n in names:
        (repo / n).parent.mkdir(parents=True, exist_ok=True)
        (repo / n).write_text("", encoding="utf-8")
    script = repo.parent / f"echo2_{repo.name}.py"
    script.write_text("import sys, json; print(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    _gates_cfg(repo, {"structural": f'"{sys.executable}" "{script}" {{changed}}'})
    g = gates.run_gates(repo, only=["structural"], base="main")["gates"]["structural"]
    assert g["status"] == "passed"
    assert sorted(json.loads(g["output_tail"].splitlines()[-1])) == sorted(names)  # $ # ' {} reach the tool intact


def test_placeholders_expand_in_a_single_pass():
    out = quality.expand_placeholders("x {files} {changed}", ["src/{changed}.py", "b.py"], ["c.py"])
    q = (lambda s: f'"{s}"') if os.name == "nt" else shlex.quote
    assert out == f"x {q('src/{changed}.py')} {q('b.py')} {q('c.py')}"


def test_non_ascii_paths_are_kept(repo):
    (repo / "pruebas").mkdir()
    (repo / "pruebas" / "señal.test.ts").write_text("", encoding="utf-8")
    (repo / "src" / "módulo café.py").write_text("", encoding="utf-8")
    assert sorted(quality.changed_files(repo, "main")) == ["pruebas/señal.test.ts", "src/módulo café.py"]
    assert quality.changed_sources(repo, "main") == ["src/módulo café.py"]


def test_invalid_base_is_reported_not_treated_as_clean(repo):
    (repo / "src" / "a.py").write_text("x = 9\n", encoding="utf-8")
    _gates_cfg(repo, {"mutation": "echo {files}"})
    g = gates.run_gates(repo, only=["mutation"], base="develop")["gates"]["mutation"]
    assert g["status"] == "skipped" and "base inválida" in g["reason"]
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")  # only the remote branch exists
    assert quality.resolve_base(repo, "develop") == ("origin/develop", None)


def test_mutation_tool_output_is_not_task_code(repo):
    for d in ("mutants/src", ".stryker-tmp/x", "reports/mutation"):
        (repo / d).mkdir(parents=True)
        (repo / d / "m.py").write_text("", encoding="utf-8")
    assert quality.changed_files(repo, "main") == []


@pytest.mark.parametrize("path,is_test", [
    ("Tests/UnitTests/FooTests.cs", True), ("src/main/java/FooTest.java", True), ("app/login.cy.ts", True),
    ("src/__fixtures__/data.ts", True), ("src/Testing.cs", False), ("src/latest.ts", False), ("src/contest.py", False),
])
def test_test_file_detection(path, is_test):
    assert bool(quality._TEST_RX.search(path)) is is_test


def _fake_npx(tmp_path, body: str) -> list[str]:
    script = tmp_path / "fake_lighthouse.py"
    script.write_text("import sys, json, time\n"
                      "out = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--output-path='))\n" + body,
                      encoding="utf-8")
    return [sys.executable, str(script)]


def test_lighthouse_never_scores_a_stale_report(tmp_path, monkeypatch):
    out = tmp_path / "lh.json"
    out.write_text(json.dumps({"categories": {c: {"score": 1} for c in quality.LIGHTHOUSE_CATEGORIES}}), encoding="utf-8")
    monkeypatch.setattr(quality, "_npx", lambda arg="": _fake_npx(tmp_path, "print('Error: Chrome not found', file=sys.stderr); sys.exit(1)\n"))
    r = quality.lighthouse_run("http://x/?a=1&b=2", out, False, None)
    assert "scores" not in r and "Chrome not found" in r["error"] and not out.exists()


def test_lighthouse_nonzero_exit_with_report_is_an_error(tmp_path, monkeypatch):
    body = "json.dump({'categories': {}}, open(out, 'w')); sys.exit(2)\n"
    monkeypatch.setattr(quality, "_npx", lambda arg="": _fake_npx(tmp_path, body))
    assert "scores" not in quality.lighthouse_run("http://x/", tmp_path / "lh.json", True, None)


def test_lighthouse_url_with_ampersand_reaches_the_tool_intact(tmp_path, monkeypatch):
    body = ("url = sys.argv[3]\n"
            "json.dump({'categories': {c: {'score': 0.5} for c in ['performance','accessibility','best-practices','seo']},"
            " 'finalUrl': url}, open(out, 'w'))\n")
    monkeypatch.setattr(quality, "_npx", lambda arg="": _fake_npx(tmp_path, body))
    out = tmp_path / "lh.json"
    r = quality.lighthouse_run("http://x/buscar?a=1&b=2", out, False, None)
    assert r["scores"]["seo"] == 0.5 and json.loads(out.read_text(encoding="utf-8"))["finalUrl"] == "http://x/buscar?a=1&b=2"


def test_lighthouse_timeout_kills_the_process_tree(tmp_path, monkeypatch):
    body = "import subprocess; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)\n"
    monkeypatch.setattr(quality, "_npx", lambda arg="": _fake_npx(tmp_path, body))
    t = time.time()
    r = quality.lighthouse_run("http://x/", tmp_path / "lh.json", False, None, timeout=3)
    assert "timeout" in r["error"] and time.time() - t < 30  # grandchild holding the pipes must not block us


@pytest.mark.skipif(os.name != "nt", reason="npx.cmd shim + cmd.exe only exist on Windows")
def test_npx_shim_fallback_only_without_cmd_metacharacters(monkeypatch, tmp_path):
    shim = tmp_path / "volta" / "npx.cmd"  # Volta/scoop: no node_modules/npm next to the shim
    shim.parent.mkdir()
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(quality, "which", lambda n: str(shim) if n == "npx" else str(tmp_path / "node.exe"))
    assert quality._npx("http://x/a") == [str(shim)]
    assert quality._npx("http://x/?a=1&b=2") == []  # cmd.exe would split it: refuse
    cli = shim.parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("", encoding="utf-8")
    assert quality._npx("http://x/?a=1&b=2") == [str(tmp_path / "node.exe"), str(cli)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX branch")
def test_npx_on_posix_is_the_binary_on_path(monkeypatch):
    monkeypatch.setattr(quality, "which", lambda n: "/usr/bin/npx" if n == "npx" else None)
    assert quality._npx("http://x/?a=1&b=2") == ["/usr/bin/npx"]  # no shell involved: & is just a byte
    monkeypatch.setattr(quality, "which", lambda n: None)
    assert quality._npx() == []


def test_lighthouse_launch_failure_is_an_error_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(quality, "_npx", lambda arg="": [str(tmp_path / "missing-npx")])
    r = quality.lighthouse_run("http://x/", tmp_path / "lh.json", False, None)
    assert "no se pudo lanzar" in r["error"]


def test_non_code_files_with_unsafe_names_are_only_noted_for_changed(repo):
    try:
        (repo / "docs").mkdir()
        (repo / "docs" / "Q&A.md").write_text("", encoding="utf-8")
    except OSError:
        pytest.skip("filesystem rejects the name")
    (repo / "src" / "ok.py").write_text("", encoding="utf-8")
    _gates_cfg(repo, {"structural": "echo {changed}", "mutation": "echo {files}"})
    gs = gates.run_gates(repo, only=["structural", "mutation"], base="main")["gates"]
    assert gs["structural"]["status"] == "passed" and "docs/Q&A.md" in gs["structural"]["note"]
    assert "Q&A" not in gs["structural"]["cmd"]


@pytest.mark.parametrize("tpl", ['tool "{files}"', "tool '{changed}'", 'tool --x="a {files_csv}"'])
def test_placeholder_inside_template_quotes_fails(repo, tpl):
    (repo / "src" / "a.py").write_text("", encoding="utf-8")
    _gates_cfg(repo, {"structural": tpl})
    g = gates.run_gates(repo, only=["structural"], base="main")["gates"]["structural"]
    assert g["status"] == "failed" and "entre comillas" in g["reason"]


def test_rules_init_never_writes_through_symlinks(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.yml"
    try:
        (root / "sgconfig.yml").symlink_to(outside)  # dangling: exists() is False
    except OSError:
        pytest.skip("symlinks not permitted here")
    assert "symlink" in quality.rules_init(root, {"python"})[0]
    assert not outside.exists()
    (root / "sgconfig.yml").unlink()
    (root / ".agent").mkdir()
    (root / ".agent" / "rules").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert any("symlink" in a for a in quality.rules_init(root, {"python"}))
    assert not (tmp_path / "elsewhere").exists()


def test_mutation_reports_from_the_future_or_before_the_run_are_ignored(repo):
    rep = repo / "reports" / "mutation"
    rep.mkdir(parents=True)
    f = rep / "mutation.json"
    f.write_text(json.dumps({"files": {"a": {"mutants": [{"status": "Killed"}]}}}), encoding="utf-8")
    future = time.time() + 3600
    os.utime(f, (future, future))
    assert quality.mutation_score(repo, since=time.time() - 10) is None


def test_mutation_gate_clears_planted_reports_before_running(repo):
    rep = repo / "reports" / "mutation"
    rep.mkdir(parents=True)
    (rep / "mutation.json").write_text(json.dumps({"files": {"a": {"mutants": [{"status": "Killed"}]}}}), encoding="utf-8")
    (repo / "src" / "planted.py").write_text("x = 2\n", encoding="utf-8")
    _gates_cfg(repo, {"mutation": "echo {files}"}, {"mutation": "strict"})
    g = gates.run_gates(repo, only=["mutation"], base="main")["gates"]["mutation"]
    assert g["status"] == "failed" and not (rep / "mutation.json").exists()


def test_base_that_looks_like_an_option_is_rejected(repo):
    assert quality.resolve_base(repo, "--output=x")[1].startswith("base inválida")


def test_visual_refuses_msys_mangled_paths_without_recording_a_failure(tmp_path, monkeypatch, capsys):
    from agentic_dev import cli
    monkeypatch.setattr(cli, "find_root", lambda: tmp_path)
    monkeypatch.setattr(cli.visual, "capture", lambda *a, **k: pytest.fail("must not capture"))
    monkeypatch.setattr(cli, "_auto_fail", lambda *a, **k: pytest.fail("must not record a failure"))
    assert cli.main(["visual", "--paths", "C:/Program Files/Git/", "--url", "http://x"]) == 2
    assert "MSYS_NO_PATHCONV" in capsys.readouterr().out
