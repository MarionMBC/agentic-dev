"""Artifact assembly: turn a task directory into an honest, evidence-backed report.md."""
from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

from . import htmlreport, visual_contract
from .gates import STATUS_ICON
from .taskstate import load, save, task_dir
from .util import now_iso, redact

SECTIONS = [
    ("request.md", "Solicitud original"), ("spec.md", "Especificación"), ("plan.md", "Plan ejecutado"),
    ("implementation.md", "Implementación y decisiones técnicas"), ("tests.md", "Tests"),
    ("review.md", "Code review"), ("security.md", "Seguridad"), ("visual.md", "Visual QA"), ("costs.md", "Costo"),
]
RESEARCH_SECTIONS = [
    ("request.md", "Solicitud original"), ("verdict.md", "Veredicto"), ("survey.md", "Estado del arte"),
    ("routes.md", "Rutas de ataque"), ("attack-*.md", "Ataque"), ("verify.md", "Verificación adversarial"),
    ("compute.md", "Experimentos computacionales"), ("formal.md", "Formalización (Lean)"),
]



def _demote(body: str) -> str:
    """A section body, worker-written notes included, cannot pose as a top-level section of the report: outside code
    blocks, h1 lines are dropped and other headings go one level down; a code block left open is closed here, so it
    cannot swallow the next section's heading or expose a fake one."""
    out, fence = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence:
            if re.match(r"^\s*#\s", line):
                continue
            line = re.sub(r"^\s*(#{1,5})\s+", r"#\1 ", line)
        out.append(line)
    if fence:
        out.append("```")
    return "\n".join(out)

def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30).stdout.rstrip()
    except Exception:
        return ""


def build(root: Path, task_id: str) -> Path:
    st = load(root, task_id)
    d = task_dir(root, task_id)
    base = st.get("git_base")
    changed = _git(root, "status", "--porcelain")
    diffstat = _git(root, "diff", "--stat=48", base) if base else _git(root, "diff", "--stat=48", "HEAD")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    head = _git(root, "rev-parse", "--short", "HEAD")
    v = st["verification"]

    gates = json.loads((d / "gates.json").read_text(encoding="utf-8")) if (d / "gates.json").exists() else None
    sec = json.loads((d / "security.json").read_text(encoding="utf-8")) if (d / "security.json").exists() else None
    shots = sorted(p.name for p in (d / "screenshots").glob("*.png")) if (d / "screenshots").exists() else []

    unproven = False  # past VISUAL_QA, but the gate would not accept its evidence today
    if st.get("visual_gate") and (st.get("visual_contract") or (d / visual_contract.EVIDENCE).is_file()):  # says what holds now, not what held when it was verified
        visual_contract.write_markdown(root, st, d)
        if visual_contract.outdated_shots(root, st, d):
            shots = [s for s in shots if not s.startswith(("verify-", "diff-"))]

    if v["verified"] and not visual_contract.proven(root, st, d):
        unproven, v = True, {**v, "verified": False}

    research = st.get("kind") == "research"
    qg = []
    if research:
        from .taskstate import RESOLVING_VERDICTS, formal_check_passed, verdict_of
        for step, label in [("VERIFY", "verificación adversarial"), ("COMPUTE", "experimentos reproducibles")]:
            passed = any(h["from"] == step and h["to"] not in ("FIX", "BLOCKED", step) for h in st["history"])
            if step in st["skipped"]:
                qg.append(f"- – {label}: omitido — {st['skipped'][step]}")
            else:
                qg.append(f"- {'✓' if passed else '?'} {label}: {'pasó' if passed else 'no completado'}")
        fc = d / "formal" / "formal-check.json"
        if formal_check_passed(d):
            info = json.loads(fc.read_text(encoding="utf-8"))
            qg.append(f"- ✓ prueba formal verificada por máquina del teorema `{info['theorem']}` "
                      f"(enunciado: `{info.get('statement', '')[:300]}`). Solo cuenta como prueba del problema si "
                      "VERIFY confirmó que ese enunciado ES el enunciado oficial")
        else:
            qg.append("- – prueba formal verificada por máquina: no hay")
        vd = verdict_of(d) or "sin veredicto (falta o hay más de una línea `Resultado:`)"
        if vd in RESOLVING_VERDICTS and not formal_check_passed(d):
            vd += " — NO VÁLIDO: sin prueba formal vigente (el veredicto honesto es OBSTRUCCIÓN/PARCIAL/ABIERTO)"
        qg.append(f"- veredicto: **{vd}**")
    elif gates:
        for name, g in gates["gates"].items():
            qg.append(f"- {STATUS_ICON[g['status']]} {name}: {g['status']}" + (f" — {g.get('reason')}" if g.get("reason") else ""))
    else:
        qg.append("- ? gates técnicos: NO ejecutados")
    if not research and sec:
        qg.append(f"- {'✓' if sec['status'] == 'passed' else '✗' if sec['status'] == 'failed' else '?'} security scan: {sec['status']}"
                  + (f" (no ejecutados: {', '.join(sec['not_run'])})" if sec["not_run"] else ""))
    elif not research:
        qg.append("- ? security scan: NO ejecutado")
    for step, label in ([] if research else [("REVIEW", "code review"), ("VISUAL_QA", "UI review"), ("DOCS", "documentación")]):
        passed = any(h["from"] == step and h["to"] not in ("FIX", "BLOCKED") for h in st["history"])
        if step in st["skipped"]:
            unseen = step == "VISUAL_QA" and v["tested"] and not v["verified"]
            qg.append(f"- – {label}: omitido — {st['skipped'][step]}"
                      + (" — el cambio se ve y NO se verificó en pantalla" if unseen else ""))
        elif step == "VISUAL_QA" and unproven:
            qg.append(f"- ? {label}: sin evidencia vigente")
        else:
            qg.append(f"- {'✓' if passed else '?'} {label}: {'completado' if passed else 'no completado'}")
    qg.append(f"- ✓ artifact generado: {now_iso()}")

    names = (("ATACADO", "VERIFICADO ADVERSARIALMENTE", "VERIFICADO + EXPERIMENTOS", "SIN ATAQUE") if research
             else ("IMPLEMENTADO", "PROBADO", "VERIFICADO", "NO IMPLEMENTADO"))
    level = (names[2] if v["verified"] else names[1] if v["tested"] else names[0] if v["implemented"] else names[3])
    out = [f"# {st['id']} — {st['title']}", "",
           f"- Estado: **{st['state']}** · Nivel de evidencia: **{level}**",
           f"- Creada: {st['created']} · Reporte: {now_iso()}",
           f"- Git: rama `{branch}` · HEAD `{head}`" + (f" · base `{base}`" if base else ""),
           f"- Ciclos de fix: {st['fix_cycles']} · intentos por gate: {', '.join(f'{k} {n}' for k, n in st['attempts'].items()) or 'ninguno'}", "",
           ("> Atacado = rutas intentadas · Verificado adversarialmente = un verificador independiente revisó cada "
            "afirmación · + Experimentos = cálculos reproducibles. Solo una prueba formal verificada por máquina "
            "permite afirmar que el problema quedó resuelto." if research else
            "> Implementado = código escrito · Probado = tests ejecutados y pasan · Verificado = comportamiento comprobado "
           "(UI/manual/e2e). Lo que no figura como verificado NO se afirma como funcionando."), "",
           "## Quality gates", "", *qg, ""]
    for fname, title in (RESEARCH_SECTIONS if research else SECTIONS):
        for p in sorted(d.glob(fname)):
            body = redact(p.read_text(encoding="utf-8", errors="replace"))
            body = _demote(body)
            label = f"{title}: {p.stem.split('-', 1)[1]}" if "*" in fname else title
            out += [f"## {label}", "", body.strip(), ""]
    out += ["## Archivos modificados", "", "```", redact(changed) or "(sin cambios en working tree)", "```", ""]
    if diffstat:
        out += ["```", diffstat, "```", ""]
    if shots:
        inner = [s for s in shots if re.match(r"verify-.*-panel\d+-\d+\.png$", s)]  # slices of scrolling zones, for the judge
        out += ["## Evidencia visual", "", *[f"![{s}](screenshots/{s})" for s in shots if s not in inner], ""]
        if inner:
            out += [f"Además, {len(inner)} capturas de zonas con desplazamiento propio en `screenshots/`: las revisa el juez.", ""]
    fixes = [h for h in st["history"] if h["to"] in ("FIX", "BLOCKED")]
    if fixes:
        out += ["## Errores encontrados", "", *[f"- {h['at']} · {h['from']} → {h['to']}: {redact(h['note'])}" for h in fixes], ""]
    if st["commands"]:
        runs = Counter((redact(c["cmd"]), c["exit_code"]) for c in st["commands"][-40:])
        out += ["## Comandos relevantes", "", *[f"- `{cmd}` → exit {code}" + (f" ({n} veces)" if n > 1 else "") for (cmd, code), n in runs.items()], ""]
    out += ["## Timeline", "", *[f"- {h['at']} {h['from'] or '·'} → {h['to']} {redact(h['note'])}" for h in st["history"]], ""]
    for fname, title in [("pending.md", "Pendientes"), ("risks.md", "Riesgos conocidos")]:
        if (d / fname).exists():
            out += [f"## {title}", "", _demote(redact((d / fname).read_text(encoding="utf-8"))).strip(), ""]
    if not research:
        out += ["## Sugerencia git (no ejecutado)", "", f"- Rama: `{st.get('branch') or st.get('suggested_branch') or 'feat/' + st['dir'].split('-', 3)[-1][:40]}`",
                f"- Commit: `{st.get('suggested_commit') or st['title']}`", ""]
    if st.get("artifact_url"):
        out += ["## Artifact publicado", "", f"- {st['artifact_url']}", ""]
    rp = d / "report.md"
    rp.write_text("\n".join(out), encoding="utf-8")
    index, extra = htmlreport.build_html(d, f"{st['id']} — {st['title']}")
    st["report_built"] = now_iso()
    st["report_verified"] = bool(v["verified"])
    st["report_html"] = str(index)
    st["report_html_extra"] = [str(p) for p in extra]
    save(root, st)
    return rp
