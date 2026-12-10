---
name: agentic-skill-scout
description: Detecta, busca, instala o crea skills según la necesidad real
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [skills, reuse, hub]
    related_skills: [agentic-orchestrator, hermes-agent-skill-authoring]
    requires_toolsets: [terminal, skills]
---

# Skill Scout

Reuse before reinventing — pero nada se instala a ciegas.

## When to Use
- `agentic-dev init` en un repo nuevo (plan en `.agent/config.json` → `skills`).
- Una tarea toca una tecnología para la que no hay skill cargada.
- Resolviste algo reutilizable que merece convertirse en skill.

## Procedure
### Detectar
1. `skills_list` (herramienta) o `hermes skills list` → lo instalado.
2. `.agent/config.json` → `skills.use` (builtin recomendadas con motivo) e `install_candidates` (hub con motivo).

### Buscar e instalar (solo con evidencia)
1. `hermes skills search <tecnología>` y `hermes skills inspect <id>` — lee qué hace y qué pide (env vars, toolsets).
2. Instala solo si: (a) el stack detectado lo usa, (b) la tarea actual lo necesita, (c) el origen es builtin/official/trusted o el escaneo lo marca seguro. `hermes skills install <id>` sin `--force`.
3. Registra en `.agent/decisions.md`: skill, motivo, origen.

### Crear
Crea skill nueva cuando una solución (procedimiento, receta de debugging, patrón) se aplicaría a otra tarea:
- Específica de este repo → `.agents/skills/<nombre>/SKILL.md` (Hermes la carga en repos de confianza: `hermes skills trust <repo>`).
- Reutilizable entre repos → `skill_manage` action=create, category `agentic-dev-learned` (va al directorio global).
Formato: frontmatter `name` (kebab), `description` (≤60 chars), `version`, `metadata.hermes.tags`; cuerpo con When to Use / Procedure / Pitfalls / Verification. Usa `hermes-agent-skill-authoring` si dudas.

## Pitfalls
- Instalar skills "por si acaso": cada skill suma tokens al índice del prompt.
- Crear skills de una sola vez (eso es una nota de la tarea, no una skill).
- Copiar secretos o rutas personales dentro de una skill.

## Verification
`hermes skills list` muestra la skill; `skill_view(<nombre>)` la carga sin error.
