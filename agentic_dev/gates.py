"""Quality gates: run the project's own build/lint/typecheck/test commands and record results.

Commands come from .agent/config.json (seeded by discovery, editable by humans).
A gate with no command is reported as SKIPPED (never as passed).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import quality
from .util import now_iso, run

# V2: `deadcode` (knip / vulture / dart_code_linter) y `diff_coverage` (diff-cover sobre las líneas cambiadas) son
# opcionales: sin comando en .agent/config.json quedan "skipped", nunca "passed".
# V2.1: `structural` (ast-grep, reglas en .agent/rules) y `mutation` (Stryker/mutmut solo sobre archivos cambiados:
# `{files}`, `{files_csv}`, `{modules}` en el comando).
GATE_ORDER = ["build", "lint", "structural", "typecheck", "format_check", "deadcode", "test", "diff_coverage",
              "mutation", "e2e"]
STATUS_ICON = {"passed": "✓", "failed": "✗", "skipped": "–", "not_run": "?"}


def load_config(root: Path) -> dict:
    p = root / ".agent" / "config.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _expand(root: Path, cmd: str, base: str | None) -> tuple[str | None, str | None]:
    """Fill {files}/{files_csv}/{modules}/{changed} with the changed files. (None, reason) when there is nothing to
    run (skipped); ("", reason) when changed files cannot be passed safely (failed: they would go unverified)."""
    if not any(ph in cmd for ph in quality.PLACEHOLDERS):
        return cmd, None
    ref, problem = quality.resolve_base(root, base)
    if problem:
        return None, problem
    if "{changed}" in cmd:
        paths = quality.changed_files(root, ref)
    else:
        paths = quality.changed_sources(root, ref)
        if "{modules}" in cmd:
            paths = [f for f in paths if f.endswith(".py")]
    safe, unsafe = quality.split_safe(paths)
    if unsafe:  # never verified ⇒ never passed
        return "", ("archivos con metacaracteres de shell en el nombre (& | ^ % ! < > \" ` ;), no se pueden pasar "
                    f"al comando sin riesgo: {', '.join(unsafe)} — renombrarlos")
    if not safe:
        return None, f"sin archivos cambiados respecto de {ref or 'HEAD'}"
    if "{changed}" in cmd:
        return quality.expand_placeholders(cmd, [], safe), None
    return quality.expand_placeholders(cmd, safe), None


def _mutation_verdict(root: Path, r: dict, cfg: dict, started: float) -> None:
    q = cfg.get("quality") or {}
    mode = q.get("mutation", "report")
    r["mutation"] = score = quality.mutation_score(root, since=started)
    if mode != "strict":
        return
    minimum = float(q.get("mutation_min_score", quality.MUTATION_MIN_SCORE))
    if not score or score.get("score") is None:
        r["status"], r["reason"] = "failed", "modo strict: no se encontró el reporte de mutation score"
    elif score["score"] < minimum:
        r["status"], r["reason"] = "failed", f"mutation score {score['score']} < {minimum}"


def run_gates(root: Path, only: list[str] | None = None, timeout: int = 1200, base: str | None = None) -> dict:
    cfg = load_config(root)
    cmds = cfg.get("commands", {})
    results = {"ran_at": now_iso(), "gates": {}}
    for gate in GATE_ORDER:
        if only and gate not in only:
            continue
        cmd = cmds.get(gate)
        if not cmd:
            results["gates"][gate] = {"status": "skipped", "reason": "sin comando configurado"}
            continue
        cmd, why = _expand(root, cmd, base)
        if cmd is None:
            results["gates"][gate] = {"status": "skipped", "reason": why}
            continue
        if why:  # files that cannot be passed safely: not verified ⇒ failed
            results["gates"][gate] = {"status": "failed", "ok": False, "reason": why, "cmd": "", "output_tail": ""}
            continue
        started = time.time()
        r = run(cmd, root, timeout=timeout)
        r["status"] = "passed" if r["ok"] else "failed"
        if gate == "mutation":
            _mutation_verdict(root, r, cfg, started)
        results["gates"][gate] = r
    results["passed"] = all(g["status"] != "failed" for g in results["gates"].values())
    return results


def gates_markdown(res: dict) -> str:
    lines = ["# Quality gates", "", f"Ejecutado: {res['ran_at']}", "", "| Gate | Estado | Comando | Seg |", "|---|---|---|---|"]
    for name, g in res["gates"].items():
        cmd = f"`{g['cmd']}`" if g.get("cmd") else g.get("reason", "")
        lines.append(f"| {name} | {STATUS_ICON[g['status']]} {g['status']} | {cmd} | {g.get('seconds', '')} |")
    for name, g in res["gates"].items():
        m = g.get("mutation")
        if m:
            lines += ["", f"**Mutation score ({m['tool']})**: {m.get('score')}% · detectados {m.get('killed')} · "
                          f"sobrevivientes {m.get('survived')} · sin cobertura {m.get('no_coverage')} · total {m.get('total')}"
                          + (f" · reporte `{m['report']}`" if m.get("report") else "")]
        if g.get("reason") and g["status"] == "failed":
            lines += ["", f"**{name}**: {g['reason']}"]
    for name, g in res["gates"].items():
        if g["status"] == "failed":
            lines += ["", f"## {name} — salida (últimas líneas, redactada)", "", "```", g["output_tail"], "```"]
    return "\n".join(lines) + "\n"
