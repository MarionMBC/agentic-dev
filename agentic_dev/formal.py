"""Machine-checked proof gate for research tasks (Lean 4 / lake).

`agentic-dev formal check` is the only writer of formal/formal-check.json: it builds the Lean project, rejects
`sorry`/`admit`/new `axiom` declarations, asks Lean which axioms the target theorem depends on, and records the
theorem's statement plus a hash of every source file. The research VERDICT gate re-hashes the sources, so editing
the proof or hand-writing the JSON afterwards invalidates it.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from .util import now_iso

STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
_SKIP_DIRS = {".lake", "lake-packages", "build", ".git"}


def _sources(project: Path) -> list[Path]:
    files = [p for p in project.rglob("*.lean") if not (_SKIP_DIRS & set(p.relative_to(project).parts))]
    files += [p for p in (project / "lakefile.lean", project / "lakefile.toml", project / "lean-toolchain") if p.exists()]
    return sorted(set(files))


def sources_hash(project: Path) -> str:
    h = hashlib.sha256()
    for p in _sources(project):
        h.update(p.relative_to(project).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _strip_comments(src: str) -> str:
    src = re.sub(r"/-.*?-/", "", src, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", src)


def scan_sources(project: Path) -> dict:
    sorry, axioms = 0, []
    for p in _sources(project):
        if p.suffix != ".lean":
            continue
        code = _strip_comments(p.read_text(encoding="utf-8", errors="replace"))
        sorry += len(re.findall(r"\b(sorry|admit)\b", code))
        axioms += [f"{p.name}:{m}" for m in re.findall(r"^\s*(?:private\s+)?axiom\s+([^\s:]+)", code, re.MULTILINE)]
    return {"sorry": sorry, "declared_axioms": axioms}


def _run(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout + r.stderr)


def check(project: Path, module: str, theorem: str, out_dir: Path, timeout: int = 3600) -> dict:
    lake = shutil.which("lake") or str(Path.home() / ".elan" / "bin" / "lake")
    res = {"at": now_iso(), "project": str(project), "module": module, "theorem": theorem, "status": "failed"}
    code, out = _run([lake, "build"], project, timeout)
    res["build_exit"] = code
    res.update(scan_sources(project))
    probe = project / "AgenticFormalProbe.lean"
    probe.write_text(f"import {module}\n#check @{theorem}\n#print axioms {theorem}\n", encoding="utf-8")
    try:
        pcode, pout = _run([lake, "env", "lean", probe.name], project, timeout)
    finally:
        probe.unlink(missing_ok=True)
    res["probe_exit"] = pcode
    m = re.search(r"depends on axioms:\s*\[([^\]]*)\]", pout)
    used = [a.strip() for a in m.group(1).split(",") if a.strip()] if m else []
    no_axioms = "does not depend on any axioms" in pout
    res["axioms_used"] = used
    res["extra_axioms"] = sorted(set(used) - STANDARD_AXIOMS) + res["declared_axioms"]
    res["statement"] = pout.split("depends on")[0].split("'" + theorem + "'")[0].strip()[:4000]
    res["sources_sha256"] = sources_hash(project)
    ok = (code == 0 and pcode == 0 and (m or no_axioms) and res["sorry"] == 0 and not res["extra_axioms"]
          and "sorryAx" not in used)
    res["status"] = "passed" if ok else "failed"
    if not ok:
        res["log_tail"] = (out + "\n" + pout)[-3000:]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "formal-check.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


def passed(d: Path) -> bool:
    """Valid only if written by `check`, clean, and the Lean sources are unchanged since."""
    p = d / "formal" / "formal-check.json"
    if not p.exists():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return False
    if not isinstance(data, dict) or data.get("status") != "passed":
        return False
    if data.get("sorry") != 0 or data.get("extra_axioms") != [] or not data.get("theorem"):
        return False
    project = Path(data.get("project") or "")
    return project.is_dir() and data.get("sources_sha256") == sources_hash(project)
