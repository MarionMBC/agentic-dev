"""Create/refresh the per-repo .agent/ workspace. Idempotent: never overwrites human-edited files."""
from __future__ import annotations

import json
from pathlib import Path

from .discover import summarize
from .util import now_iso

MARK_BEGIN = "<!-- agentic-dev:begin -->"
MARK_END = "<!-- agentic-dev:end -->"

FILES = {
    "architecture.md": "# Arquitectura\n\n_Mantenido por el Architect Agent. Solo hechos verificados en el código: capas, módulos, flujos de datos, límites. Sin especulación._\n\n## Módulos\n\n## Flujos principales\n\n## Integraciones externas\n",
    "conventions.md": "# Convenciones\n\n_Reglas observadas en el repo (naming, estructura, estilo, commits). Cada regla con un archivo de ejemplo._\n",
    "decisions.md": "# Decisiones (ADR ligero)\n\n_Formato: `## AAAA-MM-DD — título` · Contexto · Decisión · Consecuencias · Tarea. Solo decisiones que alguien necesitará entender en 6 meses._\n",
    "known-issues.md": "# Problemas conocidos\n\n_Bugs, deuda o limitaciones abiertas que afectan al trabajo futuro. Borrar la entrada cuando se resuelva._\n",
    "knowledge/common-errors.md": "# Errores comunes (este repo)\n\n_Formato por entrada: **Síntoma** (mensaje exacto) · **Causa raíz** · **Fix** · **Prevención**. Solo errores que pueden repetirse._\n",
    "knowledge/framework-errors.md": "# Errores de framework\n\n_Errores ligados a versiones/herramientas del stack. Incluir versión._\n",
    "knowledge/security-patterns.md": "# Patrones de seguridad\n\n_Patrones seguros adoptados en este repo (cómo se valida input, cómo se autoriza, dónde viven los secretos) y anti-patrones encontrados._\n",
    "knowledge/debugging-patterns.md": "# Patrones de debugging\n\n_Técnicas que funcionaron para diagnosticar problemas de este repo (comandos, logs, flags)._\n",
    "skills/README.md": "# Skills del proyecto\n\nSkills específicas de este repo (formato SKILL.md de Hermes / agentskills.io). Las genéricas y reutilizables van al pack global de agentic-dev, no aquí.\n",
    "specs/README.md": "# Specs\n\nEspecificaciones vigentes de features. Las specs por tarea viven en `artifacts/TASK-*/spec.md`; las que describen comportamiento permanente se promueven aquí.\n",
    "reports/.gitkeep": "",
}

GITIGNORE = """# agentic-dev: evidencia local pesada / transitoria
reports/_tmp/
artifacts/*/screenshots/*.png
!artifacts/*/screenshots/.keep
"""

AGENTS_BLOCK = """{begin}
## Agentic Dev Framework

Este repo usa **agentic-dev** (framework agéntico sobre Hermes). Contexto persistente en `.agent/`:
`project-context.md` (stack detectado), `architecture.md`, `conventions.md`, `decisions.md`,
`known-issues.md`, `knowledge/` (errores y patrones reutilizables), `artifacts/TASK-*` (evidencia por tarea).

Reglas no negociables:
1. **Entender antes de cambiar**: leer `.agent/project-context.md` y `.agent/conventions.md` antes de tocar código.
2. **Spec antes de implementar**: toda tarea no trivial pasa por `agentic-dev task new` y `spec.md`.
3. **Estado de la tarea lo decide `agentic-dev task`**, no el modelo: los loops de fix están acotados; si devuelve `BLOCKED`, cambiar de hipótesis (modo autónomo: `task resume --auto`, acotado) o reportar.
4. **No declarar éxito sin evidencia**: `agentic-dev gates`, `agentic-dev security`, y `agentic-dev visual` para UI. Distinguir implementado / probado / verificado / no verificado.
5. **Autonomía** (`~/.agentic-dev/policy.json`): en modo `full` los agentes deciden todo — rama propia `agentic/TASK-*`, commits, merge a la rama de integración, push, deploy, modelo (Opus 5.5 vía `agentic-dev claude`; nunca Fable). En modo `guarded`, push/merge/rebase/deploy/borrar datos o ramas requieren autorización explícita.
6. **Prohibido en cualquier modo**: borrar una base de datos completa, borrar un repositorio, force-push a main/master/dev_qa/develop, imprimir secretos o copiar `.env` a artifacts.
7. Cambios mínimos, respetando la arquitectura existente. Git status antes de empezar; no pisar cambios ajenos.

Skill de entrada: `/agentic-orchestrator` (Hermes). Comandos: `agentic-dev --help`.
{end}
""".format(begin=MARK_BEGIN, end=MARK_END)


def write_if_absent(p: Path, content: str) -> bool:
    if p.exists():
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return True


def upsert_block(p: Path, block: str) -> str:
    """Insert or replace the managed block in a markdown file, preserving everything else."""
    if not p.exists():
        p.write_text(block, encoding="utf-8")
        return "created"
    text = p.read_text(encoding="utf-8")
    if MARK_BEGIN in text and MARK_END in text:
        pre, rest = text.split(MARK_BEGIN, 1)
        post = rest.split(MARK_END, 1)[1]
        new = pre + block.strip() + post
        if new == text:
            return "unchanged"
        p.write_text(new, encoding="utf-8")
        return "updated"
    p.write_text(text.rstrip() + "\n\n" + block, encoding="utf-8")
    return "appended"


def scaffold(root: Path, disc: dict, skills_plan: dict, agents_md: bool = True) -> dict:
    a = root / ".agent"
    created = []
    for rel, content in FILES.items():
        if write_if_absent(a / rel, content):
            created.append(f".agent/{rel}")
    if write_if_absent(a / ".gitignore", GITIGNORE):
        created.append(".agent/.gitignore")
    # project-context.md and discovery.json are machine-owned: refreshed every run
    (a / "project-context.md").write_text(summarize(disc), encoding="utf-8")
    (a / "discovery.json").write_text(json.dumps(disc, indent=2, ensure_ascii=False), encoding="utf-8")
    # config.json: seeded once, then human-owned (commands may be corrected by hand)
    cfg_p = a / "config.json"
    if cfg_p.exists():
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        for k, v in disc["commands"].items():  # only fill gaps, never override human edits
            cfg.setdefault("commands", {}).setdefault(k, v)
    else:
        cfg = {"version": 1, "created": now_iso(), "commands": disc["commands"],
               "security": {"fail_on": "high", "scanners": ["secrets", "deps", "sast", "config", "actions"]},
               "visual": {"enabled": "web-frontend" in disc["app_kind"], "base_url": None, "dev_command": disc["commands"].get("dev"),
                          "paths": ["/"], "viewports": ["desktop", "mobile"]},
               "limits": {"TEST": 3, "REVIEW": 2, "SECURITY": 2, "VISUAL_QA": 2, "total_fix_cycles": 6, "same_error_repeats": 2},
               "high_impact_requires_approval": ["deploy", "push", "force-push", "merge", "rebase", "drop-database",
                                                 "delete-branch", "rotate-credentials", "cloud-infra", "payments", "mass-delete"]}
        created.append(".agent/config.json")
    cfg["skills"] = skills_plan
    cfg["last_discovery"] = now_iso()
    cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    # Hermes loads only ONE project context type: .hermes.md/HERMES.md wins over AGENTS.md.
    target = next((root / n for n in (".hermes.md", "HERMES.md") if (root / n).exists()), root / "AGENTS.md")
    agents_state = f"{target.name}: {upsert_block(target, AGENTS_BLOCK)}" if agents_md else "skipped"
    return {"created": created, "agents_md": agents_state}
