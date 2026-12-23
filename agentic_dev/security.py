"""Security scanning: secrets (gitleaks), dependencies (osv-scanner), SAST (semgrep), IaC/config (trivy),
GitHub Actions workflows (zizmor).

Each scanner is optional: local binary first, Docker image as fallback, otherwise reported
as NOT RUN (never as clean). Findings are normalized; secret values are never stored.
"""
from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .util import now_iso, redact, run, which

# semgrep (Python) revienta con la consola cp1252 de Windows y el reporte sale "sast: error"
# con 0 hallazgos, que se lee como limpio. UTF-8 para los escáneres hijos (lo heredan).
os.environ.setdefault("PYTHONUTF8", "1")

SEV_ORDER = ["critical", "high", "medium", "low", "info", "unknown"]
# V2: fallback images pinned by tag AND digest, never `:latest`. In March 2026 the trivy `latest` image and the
# trivy-action tags were replaced with malicious builds; references by digest were not affected
# (GHSA-69fq-xp46-6x23). Bump = `docker buildx imagetools inspect <img>:<tag>` and paste the new digest.
DOCKER_IMAGES = {
    "gitleaks": "zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f",
    "osv-scanner": "ghcr.io/google/osv-scanner:v2.7.1@sha256:a70ffffc2bfd33482953e5d6b64c6fcdb30239717a07b0f0d3ab2859ce3e4cde",
    "semgrep": "semgrep/semgrep:1.189.0@sha256:2408c330d17e5454690bb878ecbe48161ca20dca131c763128f0dc4b01e27d40",
    "trivy": "aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36",
}
# Scanners that work fully offline run their container without network (a compromised image can't exfiltrate).
DOCKER_OFFLINE = {"gitleaks"}
ZIZMOR_VERSION = "1.33.1"


def _docker_ok() -> bool:
    if not which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


def _runner(tool: str, root: Path, args_local: list[str], args_docker: list[str], timeout: int = 900):
    exe = which(tool)
    if exe:
        return run([exe, *args_local], root, timeout=timeout), "local"
    if _docker_ok():
        net = ["--network", "none"] if tool in DOCKER_OFFLINE else []
        # repo read-only; reports go to a separate writable mount (/out = <repo>/.agent/reports/_tmp)
        out = root / ".agent" / "reports" / "_tmp"
        out.mkdir(parents=True, exist_ok=True)
        cmd = ["docker", "run", "--rm", *net, "-v", f"{root}:/src:ro", "-v", f"{out}:/out", "-w", "/src",
               DOCKER_IMAGES[tool], *[a.replace("/src/.agent/reports/_tmp/", "/out/") for a in args_docker]]
        return run(cmd, root, timeout=timeout), "docker"
    return None, "missing"


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _rel(root: Path, f: str | None) -> str:
    f = (f or "").replace("\\", "/")
    base = root.as_posix().rstrip("/") + "/"
    return f[len(base):] if f.lower().startswith(base.lower()) else f.removeprefix("/src/")


def scan_secrets(root: Path, out: Path) -> dict:
    rep = out / "gitleaks.json"
    r, how = _runner("gitleaks", root,
                     ["dir", str(root), "--report-format", "json", "--report-path", str(rep), "--redact", "--no-banner", "--exit-code", "0"],
                     ["dir", "/src", "--report-format", "json", "--report-path", "/src/.agent/reports/_tmp/gitleaks.json", "--redact", "--no-banner", "--exit-code", "0"])
    if r is None:
        return {"tool": "gitleaks", "status": "not_run", "reason": "gitleaks no instalado y Docker no disponible", "findings": []}
    if how == "docker":
        rep = root / ".agent" / "reports" / "_tmp" / "gitleaks.json"
    data = _load(rep) or []
    findings = [{"tool": "gitleaks", "category": "secret", "severity": "high", "id": f.get("RuleID"),
                 "title": f"Posible secreto ({f.get('RuleID')})", "file": _rel(root, f.get("File")), "line": f.get("StartLine")}
                for f in data if not _rel(root, f.get("File")).startswith(".agent/")]
    rep.unlink(missing_ok=True)  # even redacted, do not keep raw scanner output with matches
    return {"tool": "gitleaks", "status": "ran" if r["exit_code"] in (0, 1) else "error", "via": how,
            "findings": findings, "error": None if r["exit_code"] in (0, 1) else r["output_tail"]}


def scan_deps(root: Path, out: Path) -> dict:
    rep = out / "osv.json"
    r, how = _runner("osv-scanner", root,
                     ["scan", "source", "-r", "--format", "json", "--output", str(rep), str(root)],
                     ["scan", "source", "-r", "--format", "json", "--output", "/src/.agent/reports/_tmp/osv.json", "/src"])
    if r is None:
        return {"tool": "osv-scanner", "status": "not_run", "reason": "osv-scanner no instalado y Docker no disponible", "findings": []}
    if how == "docker":
        rep = root / ".agent" / "reports" / "_tmp" / "osv.json"
    data = _load(rep) or {}
    findings = []
    for res in data.get("results", []):
        src = res.get("source", {}).get("path", "")
        for pkg in res.get("packages", []):
            name = pkg.get("package", {}).get("name")
            ver = pkg.get("package", {}).get("version")
            groups = {g.get("ids", [""])[0]: g for g in pkg.get("groups", [])}
            for v in pkg.get("vulnerabilities", []):
                sev = "unknown"
                g = groups.get(v.get("id"))
                ms = (g or {}).get("max_severity")
                if ms:
                    try:
                        s = float(ms)
                        sev = "critical" if s >= 9 else "high" if s >= 7 else "medium" if s >= 4 else "low"
                    except ValueError:
                        pass
                dbsev = (v.get("database_specific") or {}).get("severity")
                if sev == "unknown" and isinstance(dbsev, str):
                    sev = {"moderate": "medium"}.get(dbsev.lower(), dbsev.lower())
                findings.append({"tool": "osv-scanner", "category": "dependency", "severity": sev, "id": v.get("id"),
                                 "title": f"{name}@{ver}: {v.get('summary') or v.get('id')}", "file": Path(src).name,
                                 "path": _rel(root, src), "line": None})
    ok = r["exit_code"] in (0, 1, 128)  # 128 = no packages found
    return {"tool": "osv-scanner", "status": "ran" if ok else "error", "via": how, "findings": findings,
            "error": None if ok else r["output_tail"]}


def scan_sast(root: Path, out: Path) -> dict:
    rep = out / "semgrep.json"
    base = ["scan", "--config", "p/default", "--config", "p/owasp-top-ten", "--metrics", "off", "--json", "--quiet",
            "--exclude", ".agent", "--exclude", "node_modules", "--exclude", "dist", "--exclude", "build"]
    r, how = _runner("semgrep", root, [*base, "--output", str(rep), str(root)],
                     [*base, "--output", "/src/.agent/reports/_tmp/semgrep.json", "/src"], timeout=1800)
    if r is None:
        return {"tool": "semgrep", "status": "not_run", "reason": "semgrep no instalado y Docker no disponible", "findings": []}
    if how == "docker":
        rep = root / ".agent" / "reports" / "_tmp" / "semgrep.json"
    data = _load(rep) or {}
    sevmap = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}
    findings = [{"tool": "semgrep", "category": "sast",
                 "severity": ((f.get("extra", {}).get("metadata", {}) or {}).get("impact", "") or "").lower()
                 or sevmap.get(f.get("extra", {}).get("severity"), "unknown"),
                 "id": f.get("check_id", "").split(".")[-1], "title": redact(f.get("extra", {}).get("message", ""))[:200],
                 "file": _rel(root, f.get("path", "")), "line": f.get("start", {}).get("line")}
                for f in data.get("results", [])]
    ok = r["exit_code"] in (0, 1) and data
    return {"tool": "semgrep", "status": "ran" if ok else "error", "via": how, "findings": findings,
            "error": None if ok else r["output_tail"]}


def scan_config(root: Path, out: Path) -> dict:
    rep = out / "trivy.json"
    base = ["fs", "--scanners", "misconfig", "--format", "json", "--quiet", "--skip-dirs", "node_modules", "--skip-dirs", ".agent"]
    r, how = _runner("trivy", root, [*base, "--output", str(rep), str(root)],
                     [*base, "--output", "/src/.agent/reports/_tmp/trivy.json", "/src"])
    if r is None:
        return {"tool": "trivy", "status": "not_run", "reason": "trivy no instalado y Docker no disponible", "findings": []}
    if how == "docker":
        rep = root / ".agent" / "reports" / "_tmp" / "trivy.json"
    data = _load(rep) or {}
    findings = []
    for res in data.get("Results", []) or []:
        for m in res.get("Misconfigurations", []) or []:
            findings.append({"tool": "trivy", "category": "config", "severity": (m.get("Severity") or "unknown").lower(),
                             "id": m.get("ID"), "title": m.get("Title"), "file": _rel(root, res.get("Target")),
                             "line": (m.get("CauseMetadata") or {}).get("StartLine")})
    ok = r["exit_code"] == 0
    return {"tool": "trivy", "status": "ran" if ok else "error", "via": how, "findings": findings,
            "error": None if ok else r["output_tail"]}


_ZIZMOR_SEV = {"high": "high", "medium": "medium", "low": "low", "informational": "info", "unknown": "unknown"}


def scan_actions(root: Path, out: Path) -> dict:
    """zizmor over .github/workflows: template injection, unpinned actions, credential persistence, dangerous
    triggers (the trivy-action incident pattern). Local `zizmor`, else `uvx zizmor@<pinned>`; offline audits only."""
    wf = root / ".github" / "workflows"
    if not wf.is_dir():
        return {"tool": "zizmor", "status": "ran", "via": "-", "findings": [], "note": "sin .github/workflows"}
    args = ["--format", "json", "--offline", "--no-progress", str(wf)]
    if which("zizmor"):
        cmd, how = [which("zizmor"), *args], "local"
    elif which("uvx"):
        cmd, how = [which("uvx"), f"zizmor@{ZIZMOR_VERSION}", *args], "uvx"
    else:
        return {"tool": "zizmor", "status": "not_run", "reason": "zizmor no instalado y uvx no disponible", "findings": []}
    try:  # full stdout (util.run keeps only a tail, which truncates the JSON)
        p = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        code, stdout, err = p.returncode, p.stdout or "", p.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        code, stdout, err = 124, "", str(e)
    # 0 = clean, 10-14 = findings by max severity; anything else is a tool error
    ok = code == 0 or 10 <= code <= 14
    try:
        data = json.loads(stdout[stdout.find("["):]) if "[" in stdout else []
    except json.JSONDecodeError:
        data, ok = [], False
    findings = []
    for f in data if isinstance(data, list) else []:
        if f.get("ignored"):  # suppressed in the workflow with `# zizmor: ignore[...]`
            continue
        loc = next((l for l in f.get("locations", []) if (l.get("symbolic") or {}).get("kind") == "Primary"),
                   (f.get("locations") or [{}])[0])
        key = ((loc.get("symbolic") or {}).get("key") or {}).get("Local") or {}
        row = (((loc.get("concrete") or {}).get("location") or {}).get("start_point") or {}).get("row")
        sev = str((f.get("determinations") or {}).get("severity") or "unknown").lower()
        findings.append({"tool": "zizmor", "category": "ci", "severity": _ZIZMOR_SEV.get(sev, "unknown"),
                         "id": f.get("ident"), "title": redact(str(f.get("desc") or ""))[:200],
                         "file": _rel(root, str(key.get("verbatim_path") or key.get("given_path") or "")),
                         "line": row + 1 if isinstance(row, int) else None})
    if ok and not data and code != 0:
        ok = False
    return {"tool": "zizmor", "status": "ran" if ok else "error", "via": how, "findings": findings,
            "error": None if ok else redact(err[-1500:])}


SCANNERS = {"secrets": scan_secrets, "deps": scan_deps, "sast": scan_sast, "config": scan_config, "actions": scan_actions}


def _git_out(root: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout if p.returncode == 0 else ""


def _finding_key(f: dict) -> tuple:
    return (f.get("tool"), f.get("id"), f.get("file"))


_LOCKFILE_NAMES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
    "poetry.lock", "Pipfile.lock", "requirements.txt", "uv.lock", "go.sum", "Cargo.lock",
    "composer.lock", "Gemfile.lock", "pubspec.lock", "packages.lock.json",
}


def new_since(root: Path, base: str, res: dict, only: list[str] | None, fail_on: str) -> tuple[list[dict], list[str]]:
    """Findings in files changed since `base` that are not already present in those same files at `base`.

    The base versions of the changed files are materialized in a temp dir and scanned with the same scanners;
    findings are matched by (tool, rule id, file) with multiplicity, so line shifts don't create false "new"s.
    Dependency findings are keyed by the lockfile's basename, the same way `scan_deps` reports them.
    """
    changed = [f for f in _git_out(root, "diff", "--name-only", base, "HEAD").splitlines()
               if f and not f.startswith(".agent/")]
    if not changed:
        return [], []
    names = set(changed) | {Path(f).name for f in changed}
    current = [f for s in res["scanners"].values() for f in s["findings"] if f.get("file") in names]
    # Dependency findings are keyed by the lockfile's BASENAME, so the current scan of a changed
    # `package-lock.json` also counts every other tracked `package-lock.json` (e.g. functions/).
    # Materialize those same-named siblings at base too, or their pre-existing advisories show up as
    # "new" (repo web TASK-042, 2026-11-02: version-line bump → 3 false new findings).
    changed_names = {Path(f).name for f in changed}
    siblings = [f for f in _git_out(root, "ls-files").splitlines()
                if f and f not in changed and Path(f).name in changed_names and Path(f).name in _LOCKFILE_NAMES]
    tmp = Path(tempfile.mkdtemp(prefix="agentic-sec-base-"))
    try:
        for rel in changed + siblings:
            blob = subprocess.run(["git", "show", f"{base}:{rel}"], cwd=root, capture_output=True)
            if blob.returncode == 0:
                dst = tmp / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(blob.stdout)
        base_res = run_security(tmp, only=only, fail_on=fail_on)
        apply_exclude(base_res, (res.get("excluded") or {}).get("patterns"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    pool: dict[tuple, int] = {}
    for f in (f for s in base_res["scanners"].values() for f in s["findings"]):
        pool[_finding_key(f)] = pool.get(_finding_key(f), 0) + 1
    new = []
    for f in current:
        k = _finding_key(f)
        if pool.get(k, 0) > 0:
            pool[k] -= 1
        else:
            new.append(f)
    return new, changed


_WILD = re.compile(r"[*?\[]")


def validate_exclude(exclude) -> list[str]:
    """`security.exclude`: lista de globs por segmentos (`vendor/**`, `**/node_modules/**`, `third_party/*.js`).
    Cada patrón debe anclarse en un segmento LITERAL (el primero, o el que sigue a un `**/` inicial): así
    ningún patrón puede excluir todo el repo (`*`, `**/**`, `?*`, `*.*` se rechazan). Un string suelto o un
    patrón inválido es un error de config, no se aplica."""
    if exclude in (None, []):
        return []
    if not isinstance(exclude, list) or not all(isinstance(p, str) for p in exclude):
        raise ValueError("security.exclude debe ser una lista de strings (globs), p. ej. [\"vendor/**\"]")
    out = []
    for raw in exclude:
        p = raw.strip().replace("\\", "/").removeprefix("./").strip("/")
        segs = [x for x in p.split("/") if x]
        while segs and segs[0] == "**":
            segs = segs[1:]
        if not segs or _WILD.search(segs[0]) or segs[0] in (".", "..") or ":" in segs[0] or ".." in segs:
            raise ValueError(f"security.exclude: {raw!r} no se ancla en una carpeta o archivo literal "
                             "(p. ej. 'vendor/**' o '**/node_modules/**'): excluiría demasiado")
        collapsed = []
        for x in [y for y in p.split("/") if y]:
            if not (x == "**" and collapsed and collapsed[-1] == "**"):
                collapsed.append(x)
        out.append("/".join(collapsed))
    return out


def _glob_match(path_segs: list[str], pat_segs: list[str]) -> bool:
    """Glob por segmentos: `*`/`?`/`[..]` dentro de un segmento (no cruzan `/`), `**` = cero o más segmentos.
    Programación dinámica sobre índices: O(len(path) * len(pat)), sin backtracking exponencial."""
    import fnmatch
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def m(i: int, j: int) -> bool:
        if j == len(pat_segs):
            return i == len(path_segs)
        if pat_segs[j] == "**":
            return m(i, j + 1) or (i < len(path_segs) and m(i + 1, j))
        return i < len(path_segs) and fnmatch.fnmatchcase(path_segs[i], pat_segs[j]) and m(i + 1, j + 1)

    return m(0, 0)


def _excluded(path: str, pat: str) -> bool:
    ps = [x for x in path.lower().split("/") if x]
    pt = [x for x in pat.lower().split("/") if x]
    # un patrón sin comodín final excluye también todo lo que cuelga de esa carpeta
    return _glob_match(ps, pt) or (pt[-1] != "**" and _glob_match(ps, [*pt, "**"]))


def apply_exclude(results: dict, exclude: list[str] | None) -> int:
    """Quita hallazgos en rutas excluidas (código de terceros copiado tal cual). Los SECRETOS nunca se excluyen:
    una clave commiteada en vendor/ sigue siendo una fuga. Devuelve cuántos se quitaron (el reporte lo muestra)."""
    pats = validate_exclude(exclude)
    if not pats:
        return 0

    def hit(f: dict) -> bool:
        if f.get("category") == "secret":
            return False
        path = (f.get("path") or f.get("file") or "").replace("\\", "/").removeprefix("./")
        return bool(path) and any(_excluded(path, p) for p in pats)

    removed = 0
    for sc in results["scanners"].values():
        keep = [f for f in sc["findings"] if not hit(f)]
        removed += len(sc["findings"]) - len(keep)
        sc["findings"] = keep
    return removed


def run_security(root: Path, only: list[str] | None = None, fail_on: str = "high", baseline: str | None = None,
                 exclude: list[str] | None = None) -> dict:
    """Run the scanners. With `baseline` (a git ref, normally the task's base commit) only findings that are
    NEW in the files changed since that ref block: pre-existing debt (secrets in history, vulnerable
    lockfiles, third-party scripts) is still listed, but it doesn't send an unrelated task to FIX."""
    out = Path(tempfile.mkdtemp(prefix="agentic-sec-"))
    (root / ".agent" / "reports" / "_tmp").mkdir(parents=True, exist_ok=True)
    results = {"ran_at": now_iso(), "fail_on": fail_on, "scanners": {}}
    try:
        for name, fn in SCANNERS.items():
            if only and name not in only:
                continue
            try:
                results["scanners"][name] = fn(root, out)
            except Exception as e:  # a broken scanner must not look like a clean one
                results["scanners"][name] = {"tool": name, "status": "error", "error": str(e), "findings": []}
    finally:  # the scanners' raw output is parsed above: their scratch dir is never needed again
        shutil.rmtree(out, ignore_errors=True)
    results["excluded"] = {"patterns": list(exclude or []), "findings": apply_exclude(results, exclude)}
    all_f = [f for s in results["scanners"].values() for f in s["findings"]]
    counts = {s: sum(1 for f in all_f if f["severity"] == s) for s in SEV_ORDER}
    threshold = SEV_ORDER[: SEV_ORDER.index(fail_on) + 1]
    blocking = [f for f in all_f if f["severity"] in threshold or f["category"] == "secret"]
    results["counts"] = counts
    results["not_run"] = [n for n, s in results["scanners"].items() if s["status"] != "ran"]
    if baseline:
        new, changed = new_since(root, baseline, results, only, fail_on)
        results["baseline"] = {"ref": baseline, "changed_files": len(changed), "new_findings": new,
                               "preexisting_blocking": len(blocking)}
        blocking = [f for f in new if f["severity"] in threshold or f["category"] == "secret"]
    results["blocking"] = len(blocking)
    results["status"] = "failed" if blocking else ("incomplete" if results["not_run"] else "passed")
    for f in (root / ".agent" / "reports" / "_tmp").glob("*"):
        f.unlink(missing_ok=True)
    return results


def _short(t: str, n: int = 140) -> str:
    t = " ".join(t.split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def security_markdown(res: dict) -> str:
    c = res["counts"]
    lines = ["# Security review (automático)", "", f"Ejecutado: {res['ran_at']} · umbral bloqueante: `{res['fail_on']}` · estado: **{res['status']}**", "",
             *([f"Excluidos por `security.exclude` ({', '.join(res['excluded']['patterns'])}): "
                f"{res['excluded']['findings']} hallazgos.", ""] if (res.get("excluded") or {}).get("patterns") else []),
             "| Scanner | Herramienta | Estado | Vía | Hallazgos |", "|---|---|---|---|---|"]
    for name, s in res["scanners"].items():
        lines.append(f"| {name} | {s['tool']} | {s['status']} | {s.get('via', '-')} | {len(s['findings'])} |")
    lines += ["", "Severidades: " + " · ".join(f"{k}: {v}" for k, v in c.items() if v), ""]
    if res.get("baseline"):
        b = res["baseline"]
        lines += [f"**Modo diff contra `{b['ref']}`**: {b['changed_files']} archivos cambiados · "
                  f"**{len(b['new_findings'])} hallazgos nuevos** · {b['preexisting_blocking']} bloqueantes del repo completo "
                  "(deuda preexistente: se listan, no bloquean la tarea). `--full` para bloquear por el repo completo.", ""]
        if b["new_findings"]:
            lines += ["### Hallazgos nuevos (bloquean según umbral)", "", "| Sev | Tipo | ID | Archivo:línea |", "|---|---|---|---|"]
            lines += [f"| {f['severity']} | {f['category']} | {f['id']} | {f['file']}:{f['line'] or ''} |" for f in b["new_findings"]]
            lines.append("")
    if res["not_run"]:
        lines += [f"**No ejecutados (NO equivale a limpio):** {', '.join(res['not_run'])}", ""]
        for n in res["not_run"]:
            s = res["scanners"][n]
            lines.append(f"- {n}: {s.get('reason') or (s.get('error') or '')[:300]}")
        lines.append("")
    all_f = sorted((f for s in res["scanners"].values() for f in s["findings"]),
                   key=lambda f: SEV_ORDER.index(f["severity"]) if f["severity"] in SEV_ORDER else 9)
    if all_f:
        lines += ["## Hallazgos", "", "| Sev | Tipo | ID | Archivo:línea | Detalle |", "|---|---|---|---|---|"]
        for f in all_f[:200]:
            lines.append(f"| {f['severity']} | {f['category']} | {f['id']} | {f['file']}:{f['line'] or ''} | {_short(str(f['title']).replace('|', '/'))} |")
        if len(all_f) > 200:
            lines.append(f"\n… {len(all_f) - 200} hallazgos más omitidos.")
    lines += ["", "## Revisión manual (Security Agent)", "",
              "Checklist OWASP a completar por el agente sobre el diff: authn, authz, validación de inputs, XSS, CSRF, SQLi, SSRF, "
              "command injection, path traversal, deserialización insegura, configuración insegura, permisos excesivos, exposición de datos.", ""]
    return "\n".join(lines)
