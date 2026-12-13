"""Quality gates: run the project's own build/lint/typecheck/test commands and record results.

Commands come from .agent/config.json (seeded by discovery, editable by humans).
A gate with no command is reported as SKIPPED (never as passed).
"""
from __future__ import annotations

import json
from pathlib import Path

from .util import now_iso, run

# V2: `deadcode` (knip / vulture / dart_code_linter) y `diff_coverage` (diff-cover sobre las líneas cambiadas) son
# opcionales: sin comando en .agent/config.json quedan "skipped", nunca "passed".
GATE_ORDER = ["build", "lint", "typecheck", "format_check", "deadcode", "test", "diff_coverage", "e2e"]
STATUS_ICON = {"passed": "✓", "failed": "✗", "skipped": "–", "not_run": "?"}


def load_config(root: Path) -> dict:
    p = root / ".agent" / "config.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def run_gates(root: Path, only: list[str] | None = None, timeout: int = 1200) -> dict:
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
        r = run(cmd, root, timeout=timeout)
        r["status"] = "passed" if r["ok"] else "failed"
        results["gates"][gate] = r
    results["passed"] = all(g["status"] != "failed" for g in results["gates"].values())
    return results


def gates_markdown(res: dict) -> str:
    lines = ["# Quality gates", "", f"Ejecutado: {res['ran_at']}", "", "| Gate | Estado | Comando | Seg |", "|---|---|---|---|"]
    for name, g in res["gates"].items():
        lines.append(f"| {name} | {STATUS_ICON[g['status']]} {g['status']} | `{g.get('cmd', '')}` | {g.get('seconds', '')} |")
    for name, g in res["gates"].items():
        if g["status"] == "failed":
            lines += ["", f"## {name} — salida (últimas líneas, redactada)", "", "```", g["output_tail"], "```"]
    return "\n".join(lines) + "\n"
