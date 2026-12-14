"""V2.1 quality helpers: ast-grep structural rules, mutation testing on changed files, Lighthouse scores.

Everything here is optional and driven by .agent/config.json; a missing tool or config means "skipped", never "passed".
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path

from .util import kill_tree, redact, which

AST_GREP_PIN = "0.51.3"     # @ast-grep/cli — pinned, >= 7 days old when chosen (2026-12)
LIGHTHOUSE_PIN = "13.7.0"
STRYKER_PIN = "10.1.1"

LIGHTHOUSE_CATEGORIES = ("performance", "accessibility", "best-practices", "seo")
LIGHTHOUSE_MIN = {"performance": 0.5, "accessibility": 0.9, "best-practices": 0.8, "seo": 0.8}
MUTATION_MIN_SCORE = 60.0


# ------------------------------------------------------------------ ast-grep (gate `structural`)
def ast_grep_cmd() -> str:
    """`ast-grep` if installed, else the pinned npm package. Not `sg`: on Linux that name is shadow-utils' setgid.
    `{changed}`: only the files the task changed (tests included) — legacy debt does not block a task; a full
    `ast-grep scan` lists it."""
    exe = "ast-grep" if which("ast-grep") else f"npx -y -p @ast-grep/cli@{AST_GREP_PIN} ast-grep"
    return f"{exe} scan {{changed}}"


def _js_rules(lang: str, suffix: str, jsx: bool) -> str:
    rules = [f"""id: focused-test-{suffix}
language: {lang}
severity: error
message: test enfocado (.only) — el resto de la suite deja de correr
note: borrar `.only` antes de commitear; los agentes lo dejan al depurar un test
rule:
  pattern: $T.only($$$)
  has:
    field: function
    has:
      field: object
      regex: ^(it|test|describe|context|suite)$""",
             f"""id: empty-catch-{suffix}
language: {lang}
severity: warning
message: catch vacío — el error se pierde sin rastro
note: loguear, relanzar o comentar por qué se ignora
rule:
  kind: catch_clause
  has:
    field: body
    not:
      has:
        any: [{{kind: expression_statement}}, {{kind: return_statement}}, {{kind: throw_statement}},
              {{kind: if_statement}}, {{kind: lexical_declaration}}, {{kind: comment}}]""",
             f"""id: no-eval-{suffix}
language: {lang}
severity: error
message: eval / new Function ejecutan texto como código
rule:
  any:
    - pattern: eval($$$)
    - pattern: new Function($$$)""",
             f"""id: ts-suppression-{suffix}
language: {lang}
severity: warning
message: '@ts-ignore / @ts-nocheck ocultan errores de tipos'
note: preferir @ts-expect-error con motivo, o arreglar el tipo
rule:
  kind: comment
  regex: '@ts-(ignore|nocheck)'"""]
    if jsx:
        rules.append(f"""id: dangerous-html-{suffix}
language: {lang}
severity: warning
message: dangerouslySetInnerHTML — XSS si el contenido no está sanitizado
rule:
  kind: jsx_attribute
  regex: ^dangerouslySetInnerHTML""")
    return "\n---\n".join(rules) + "\n"


PY_RULES = """id: py-swallowed-exception
language: Python
severity: warning
message: excepción tragada (except … pass)
note: loguear, relanzar o acotar la excepción; un except que solo hace pass esconde el fallo real
rule:
  kind: except_clause
  has:
    kind: block
    has:
      kind: pass_statement
    not:
      has:
        not:
          kind: pass_statement
---
id: py-shell-true
language: Python
severity: error
message: subprocess con shell=True — inyección de comandos si algún argumento viene de afuera
note: pasar una lista de argumentos sin shell
rule:
  pattern: subprocess.$F($$$ARGS)
  has:
    stopBy: end
    kind: keyword_argument
    regex: '^shell\\s*=\\s*True$'
---
id: py-tls-verify-false
language: Python
severity: error
message: verify=False desactiva la verificación TLS
rule:
  kind: keyword_argument
  regex: '^verify\\s*=\\s*False$'
---
id: py-eval
language: Python
severity: error
message: eval/exec ejecutan texto como código
rule:
  any:
    - pattern: eval($$$)
    - pattern: exec($$$)
"""

SGCONFIG = """# agentic-dev: reglas estructurales (ast-grep). Gate `structural` = `ast-grep scan {changed}`: solo los archivos
# que cambió la tarea; severity error falla, warning se reporta. Excepción puntual: comentario `ast-grep-ignore`.
# Agregar reglas propias del repo en .agent/rules/ (una por error que no debe repetirse).
ruleDirs:
  - .agent/rules
"""

_LANG_FILES = {
    "python": ("python.yml", lambda: PY_RULES),
    "typescript": ("typescript.yml", lambda: _js_rules("TypeScript", "ts", jsx=False)),
    "tsx": ("tsx.yml", lambda: _js_rules("Tsx", "tsx", jsx=True)),
    "javascript": ("javascript.yml", lambda: _js_rules("JavaScript", "js", jsx=True)),
}
_EXT_LANG = {".py": "python", ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
             ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript"}
_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "dist", "build", ".agent", "__pycache__", ".dart_tool", "target"}


def detect_rule_langs(root: Path, limit: int = 20000) -> set[str]:
    found: set[str] = set()
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            lang = _EXT_LANG.get(Path(f).suffix.lower())
            if lang:
                found.add(lang)
            n += 1
            if n > limit:
                return found
    return found


def _inside(root: Path, p: Path) -> bool:
    """No symlink on the way and the resolved path stays inside the repo (a hostile repo can't redirect writes)."""
    rel = p.relative_to(root)
    if any((root / Path(*rel.parts[:i + 1])).is_symlink() for i in range(len(rel.parts))):
        return False
    return p.resolve().is_relative_to(root.resolve())


def rules_init(root: Path, langs: set[str] | None = None) -> list[str]:
    """Create sgconfig.yml + .agent/rules/<lang>.yml. Never overwrites existing files (humans own them)."""
    langs = langs if langs is not None else detect_rule_langs(root)
    actions = []
    cfg = root / "sgconfig.yml"
    if not _inside(root, cfg):
        return ["sgconfig.yml es un symlink o apunta fuera del repo: no se tocó"]
    if cfg.exists():
        if ".agent/rules" not in cfg.read_text(encoding="utf-8", errors="replace"):
            actions.append("sgconfig.yml ya existe (sin .agent/rules en ruleDirs: agregarlo a mano)")
    else:
        cfg.write_text(SGCONFIG, encoding="utf-8")
        actions.append("creado sgconfig.yml")
    rules_dir = root / ".agent" / "rules"
    if not _inside(root, rules_dir):
        return actions + [".agent/rules es un symlink o apunta fuera del repo: no se tocó"]
    rules_dir.mkdir(parents=True, exist_ok=True)
    for lang in sorted(langs):
        name, body = _LANG_FILES[lang]
        p = rules_dir / name
        if not _inside(root, p):
            actions.append(f".agent/rules/{name} es un symlink: no se tocó")
        elif p.exists():
            actions.append(f"conservado .agent/rules/{name}")
        else:
            p.write_text(body(), encoding="utf-8")
            actions.append(f"creado .agent/rules/{name}")
    if not langs:
        actions.append("sin lenguajes con reglas iniciales (Python/JS/TS): agregar reglas propias en .agent/rules/")
    return actions


# ------------------------------------------------------------------ mutation testing (gate `mutation`)
SOURCE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".dart", ".go", ".rs", ".java",
              ".kt", ".cs", ".php", ".rb", ".vue", ".svelte"}
_TEST_RX = re.compile(r"(^|/)(tests?|__tests__|__mocks__|__fixtures__|specs?|e2e|cypress|integration_test|test_driver)/"
                      r"|[._-](test|spec|e2e|cy)\.[a-z]+$|(^|/)(tests?|specs?)\.[a-z]+$|(^|/)test_[^/]*\.py$"
                      r"|_test\.(py|go|dart)$|(^|/)conftest\.py$|[a-z0-9](Test|Tests|Spec|IT)\.(java|kt|cs|scala|swift)$",
                      re.I)
PLACEHOLDERS = ("{files}", "{files_csv}", "{modules}", "{changed}")
# generated by mutation tools themselves (mutated copies) — never task code
_GENERATED = (".agent/", "mutants/", ".stryker-tmp/", "reports/mutation/")
# Paths are spliced into a shell command line, always quoted ("…" on Windows, shlex on POSIX). Inside those quotes
# `$ # ' ( ) [ ] { }` are literal; what stays unsafe (cmd.exe: & | ^ % ! < > "; POSIX: ` ; newlines) is never spliced:
# the gate FAILS listing those files (unverified never counts as passed).
_SAFE_PATH = re.compile(r"^[\w./+@=,~()\[\]{}$#' -]+$")
_PLACEHOLDER_RX = re.compile(r"\{(files_csv|files|modules|changed)\}")
# a placeholder inside template quotes would put our quoted paths inside the user's quotes ("'$(x)'" runs on POSIX)
_QUOTED_PLACEHOLDER_RX = re.compile(r"\"[^\"]*\{(?:files_csv|files|modules|changed)\}[^\"]*\"|'[^']*\{(?:files_csv|files|modules|changed)\}[^']*'")


def template_problem(cmd: str) -> str | None:
    if _QUOTED_PLACEHOLDER_RX.search(cmd):
        return "placeholder entre comillas en el comando configurado: agentic-dev ya entrecomilla cada ruta; quitar las comillas"
    return None


def _git_paths(root: Path, *args: str) -> list[str] | None:
    """NUL-separated, unquoted paths (non-ASCII names intact). None when git fails."""
    p = subprocess.run(["git", "-c", "core.quotePath=false", *args, "-z"], cwd=root, capture_output=True)
    if p.returncode != 0:
        return None
    return [x.decode("utf-8", "replace") for x in p.stdout.split(b"\0") if x]


def resolve_base(root: Path, base: str | None) -> tuple[str | None, str | None]:
    """(usable ref, problem). Falls back to origin/<base> when only the remote branch exists."""
    if not base:
        return None, None
    if base.startswith("-"):
        return None, f"base inválida: `{base}`"
    for ref in (base, f"origin/{base}"):
        if subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root,
                          capture_output=True).returncode == 0:
            return ref, None
    return None, f"base inválida: `{base}` no existe (ni `origin/{base}`)"


def changed_files(root: Path, base: str | None) -> list[str]:
    """Every file changed vs `base` (committed) plus uncommitted and untracked ones, that still exists."""
    files: list[str] = []
    for args in ((["diff", "--name-only", "--diff-filter=ACMR", f"{base}...HEAD"] if base else None),
                 ["diff", "--name-only", "--diff-filter=ACMR", "HEAD"],
                 ["ls-files", "--others", "--exclude-standard"]):
        if args:
            files += _git_paths(root, *args) or []
    return [f for f in dict.fromkeys(f.replace("\\", "/") for f in files)
            if not f.startswith(_GENERATED) and (root / f).is_file()]


def changed_sources(root: Path, base: str | None) -> list[str]:
    """Changed source files, tests excluded (what mutation testing should mutate)."""
    return [f for f in changed_files(root, base) if Path(f).suffix.lower() in SOURCE_EXT and not _TEST_RX.search(f)]


def split_safe(paths: list[str]) -> tuple[list[str], list[str]]:
    safe = [x for x in paths if _SAFE_PATH.fullmatch(x)]
    return safe, [x for x in paths if x not in safe]


def _quote(s: str) -> str:
    """Only for allowlisted paths. Leading '-' gets './' so no tool reads it as a flag."""
    if s.startswith("-"):
        s = "./" + s
    return f'"{s}"' if os.name == "nt" else shlex.quote(s)


MAX_ARGS_CHARS = 6000  # cmd.exe caps a command line at 8191 chars


def _fit(paths: list[str], glob: bool = False) -> list[str]:
    """Paths as given, or — when the list would overflow the command line — their parent directories."""
    if sum(len(x) + 3 for x in paths) <= MAX_ARGS_CHARS:
        return paths
    dirs = sorted({str(Path(x).parent).replace("\\", "/") for x in paths})
    return [(d.rstrip("/") + "/**") if glob else d for d in dirs]


def expand_placeholders(cmd: str, files: list[str], changed: list[str] | None = None) -> str:
    """{files} → quoted, space-separated changed sources · {files_csv} → comma-joined (Stryker --mutate) ·
    {modules} → mutmut 3 mutant-name globs for changed .py files (pkg.mod.*) · {changed} → every changed file.
    One pass over the template: text already inserted is never re-scanned. Callers pass only `split_safe` paths."""
    mods = [f[:-3].replace("/", ".").removeprefix("src.") + ".*" for f in files if f.endswith(".py")]
    if sum(len(m) + 3 for m in mods) > MAX_ARGS_CHARS:
        mods = sorted({m.split(".")[0] + ".*" for m in mods})
    values = {"files_csv": _quote(",".join(_fit(files, glob=True))) if files else "",
              "files": " ".join(_quote(f) for f in _fit(files)),
              "modules": " ".join(_quote(m) for m in mods),
              "changed": " ".join(_quote(f) for f in _fit(changed or []))}
    return _PLACEHOLDER_RX.sub(lambda m: values[m.group(1)], cmd)


MUTATION_REPORTS = ("reports/mutation/mutation.json", "mutants/mutmut-cicd-stats.json")


def clear_mutation_reports(root: Path) -> None:
    """Before the gate runs: only a report this run writes can be scored."""
    for rel in MUTATION_REPORTS:
        (root / rel).unlink(missing_ok=True)


def mutation_score(root: Path, since: float = 0.0) -> dict | None:
    """Score from the newest report written after `since` (epoch): Stryker mutation.json or mutmut cicd stats."""
    stryker = root / "reports" / "mutation" / "mutation.json"
    now = time.time() + 5
    if stryker.exists() and since <= stryker.stat().st_mtime <= now:
        try:
            data = json.loads(stryker.read_text(encoding="utf-8"))
            counts: dict[str, int] = {}
            for f in (data.get("files") or {}).values():
                for m in f.get("mutants") or []:
                    counts[m.get("status", "?")] = counts.get(m.get("status", "?"), 0) + 1
            detected = counts.get("Killed", 0) + counts.get("Timeout", 0)
            valid = detected + counts.get("Survived", 0) + counts.get("NoCoverage", 0)
            return {"tool": "stryker", "score": round(100 * detected / valid, 1) if valid else None,
                    "killed": detected, "survived": counts.get("Survived", 0),
                    "no_coverage": counts.get("NoCoverage", 0), "total": valid, "report": "reports/mutation/mutation.json"}
        except (ValueError, OSError, AttributeError):
            return {"tool": "stryker", "score": None, "error": "mutation.json ilegible"}
    mutmut = root / "mutants" / "mutmut-cicd-stats.json"
    if mutmut.exists() and since <= mutmut.stat().st_mtime <= now:
        try:
            s = json.loads(mutmut.read_text(encoding="utf-8"))
            detected = int(s.get("killed", 0)) + int(s.get("timeout", 0))
            valid = detected + sum(int(s.get(k, 0)) for k in ("survived", "no_tests", "suspicious"))
            return {"tool": "mutmut", "score": round(100 * detected / valid, 1) if valid else None,
                    "killed": detected, "survived": int(s.get("survived", 0)), "no_coverage": int(s.get("no_tests", 0)),
                    "total": valid, "report": "mutants/mutmut-cicd-stats.json"}
        except (ValueError, OSError, TypeError):
            return {"tool": "mutmut", "score": None, "error": "mutmut-cicd-stats.json ilegible"}
    return None


# ------------------------------------------------------------------ Lighthouse (VISUAL_QA)
def chromium_path(visual_dir: Path) -> str | None:
    """Playwright's bundled Chromium, so Lighthouse needs no separate Chrome install."""
    try:
        p = subprocess.run(["node", "-e", "process.stdout.write(require('playwright').chromium.executablePath())"],
                           cwd=visual_dir, capture_output=True, text=True, timeout=60)
        path = p.stdout.strip()
        return path if p.returncode == 0 and path and Path(path).exists() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


# Chrome refuses to start sandboxed only as root (containers); everywhere else keep its sandbox on
_NO_SANDBOX = " --no-sandbox" if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0 else ""
_CMD_UNSAFE = re.compile(r'[&|^%!<>"\r\n]')


def _npx(arg: str = "") -> list[str]:
    """argv prefix for npx WITHOUT a shell. On Windows `npx` is a .cmd shim that cmd.exe re-parses (a URL with `&`
    would split the command): prefer npm's npx-cli.js run by node; fall back to the shim (Volta, scoop) only when
    `arg` has no cmd.exe metacharacter. [] when there is no safe way."""
    npx = which("npx")
    if os.name != "nt":
        return [npx] if npx else []
    node = which("node")
    if node and npx:
        cli = Path(npx).parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
        if cli.exists():
            return [node, str(cli)]
    return [npx] if npx and not _CMD_UNSAFE.search(arg) else []


def lighthouse_run(url: str, out_json: Path, desktop: bool, chrome: str | None, timeout: int = 240) -> dict:
    npx = _npx(f"{url} {out_json}")
    if not npx:
        return {"error": "npx no encontrado o URL con metacaracteres de cmd.exe sin npx-cli.js (instalar npm completo)"}
    out_json.unlink(missing_ok=True)  # never score a previous run's report
    marker = f"--agentic-dev-run={uuid.uuid4().hex}"  # ignored by Chrome; lets us find it if it escapes the tree
    cmd = [*npx, "-y", f"lighthouse@{LIGHTHOUSE_PIN}", url, "--output=json", f"--output-path={out_json}", "--quiet",
           "--only-categories=" + ",".join(LIGHTHOUSE_CATEGORIES),
           f"--chrome-flags=--headless=new --disable-gpu{_NO_SANDBOX} {marker}"]
    if desktop:
        cmd.append("--preset=desktop")
    env = {**os.environ, **({"CHROME_PATH": chrome} if chrome else {})}
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **kw)
    except OSError as e:
        return {"error": f"no se pudo lanzar lighthouse: {e.strerror or e}"}
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)  # node + Chrome are grandchildren: kill the whole tree or the pipes never close
        if os.name != "nt":  # chrome-launcher starts Chrome detached (own session): killpg misses it
            try:
                subprocess.run(["pkill", "-f", marker], capture_output=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass  # no procps: the timeout is still reported
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return {"error": f"lighthouse timeout {timeout}s"}
    text = (err or out or b"").decode("utf-8", "replace")
    if proc.returncode != 0 or not out_json.exists():
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("at ")]
        msg = next((ln for ln in lines if "error" in ln.lower()), lines[-1] if lines else f"exit {proc.returncode}")
        return {"error": redact(msg)[:300]}
    try:
        report = json.loads(out_json.read_text(encoding="utf-8"))
    except ValueError:
        return {"error": "reporte lighthouse ilegible"}
    scores = {c: (report.get("categories", {}).get(c) or {}).get("score") for c in LIGHTHOUSE_CATEGORIES}
    rerr = (report.get("runtimeError") or {}).get("message")
    return {"scores": scores, **({"error": rerr} if rerr else {})}


def lighthouse_failures(scores: dict, minimums: dict | None = None) -> list[str]:
    mins = {**LIGHTHOUSE_MIN, **(minimums or {})}
    return [f"{c} {scores.get(c)} < {mins[c]}" for c in LIGHTHOUSE_CATEGORIES
            if c in mins and (scores.get(c) is None or scores[c] < mins[c])]
