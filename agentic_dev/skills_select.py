"""Skill selection: decide which skills a repo actually needs, from evidence, before installing anything.

Sources, in preference order (reuse before reinventing):
  1. agentic-dev pack (role skills, always available via skills.external_dirs)
  2. Hermes builtin skills (already installed)
  3. Hermes official optional skills (`hermes skills install official/<cat>/<name>`) — only when justified
  4. project-local skills in .agents/skills/ (created when knowledge is repo-specific)
Nothing is installed blindly: every entry carries the detection evidence that justifies it.
"""
from __future__ import annotations

import re
import subprocess

ROLE_SKILLS = ["agentic-orchestrator", "agentic-architect", "agentic-spec", "agentic-coder", "agentic-reviewer",
               "agentic-tester", "agentic-security", "agentic-visual-qa", "agentic-docs", "agentic-skill-scout"]

# (condition over discovery) -> skills. Each rule: name, predicate, builtin skills, optional hub skills.
RULES = [
    ("siempre", lambda d: True, ["systematic-debugging", "requesting-code-review", "codebase-inspection"], []),
    ("repo git con remoto GitHub", lambda d: d.get("git", {}).get("github"), ["github"], []),
    ("tests existentes o testeables", lambda d: bool(d["stack"].get("test")) or "test" in d["commands"], ["test-driven-development"], []),
    ("frontend web", lambda d: "web-frontend" in d["app_kind"], ["dogfood"], ["dogfood/adversarial-ux-test"]),
    ("Node.js", lambda d: "package.json" in d["manifests"], ["node-inspect-debugger"], []),
    ("Python", lambda d: "Python" in d["languages"], ["python-debugpy"], []),
    ("API REST/GraphQL", lambda d: bool(d["stack"].get("api")) or "backend" in d["app_kind"], [], ["software-development/rest-graphql-debug"]),
    ("Docker en el repo", lambda d: bool(d["docker"]["dockerfiles"] or d["docker"]["compose"]), [], ["devops/docker-management"]),
    ("repo grande (>1500 archivos de código)", lambda d: sum(d["languages"].values()) > 1500, [], ["software-development/ast-grep"]),
    ("backend expuesto a red", lambda d: "backend" in d["app_kind"] and "web-frontend" in d["app_kind"], [], ["security/web-pentest"]),
]


def installed_skills() -> set[str]:
    try:
        out = subprocess.run(["hermes", "skills", "list"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60).stdout
    except Exception:
        return set()
    return {m.group(1) for m in re.finditer(r"│ ([a-z0-9][a-z0-9_-]*…?)\s+│", out)}


def plan(disc: dict) -> dict:
    have = installed_skills()
    have_prefixes = {h.rstrip("…") for h in have}

    def is_installed(name: str) -> bool:
        return name in have or any(name.startswith(p) for p in have_prefixes if len(p) > 12)

    use, install = [], []
    for reason, pred, builtin, optional in RULES:
        try:
            ok = pred(disc)
        except Exception:
            ok = False
        if not ok:
            continue
        for s in builtin:
            use.append({"skill": s, "source": "builtin", "installed": is_installed(s), "reason": reason})
        for s in optional:
            short = s.split("/")[-1]
            install.append({"skill": f"official/{s}", "name": short, "installed": is_installed(short), "reason": reason})
    stack_notes = []
    for cat in ("framework", "backend", "database", "test"):
        for label in disc["stack"].get(cat, []):
            stack_notes.append(label)
    return {
        "roles": ROLE_SKILLS,
        "use": use,
        "install_candidates": install,
        "project_skill_candidates": [
            f"{label}: si el agente resuelve algo específico de {label} en este repo, crear skill en .agents/skills/"
            for label in stack_notes[:8]
        ],
        "policy": "Instalar solo candidatos con evidencia; inspeccionar (`hermes skills inspect`) antes; nunca --force.",
    }
