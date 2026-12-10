---
name: agentic-self-improve
description: Tras cada tarea, analizar qué frenó al pipeline y mejorar el propio framework (skills, guard, CLI)
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [self-improvement, retrospective, meta]
    related_skills: [agentic-orchestrator, agentic-skill-scout, agentic-claude-worker]
    requires_toolsets: [terminal, file]
---

# Self-improve

El framework vive en `<AGENTIC_DEV_HOME>` (el clon del repo agentic-dev, instalación editable: los cambios aplican al instante).
Cada tarea terminada deja evidencia de qué funcionó y qué no; esta skill la convierte en mejoras.

## When to Use
Al cerrar cualquier tarea (DONE o BLOCKED final), y cuando un mismo tipo de fricción aparece dos veces.

## Procedure
1. **Analiza** la tarea: `state.json` (fix_cycles, error_signatures, auto_resumes, BLOCKED), los `claude-*.md`,
   `report.md`, y `~/.agentic-dev/audit.log`. Pregunta: ¿qué paso costó más ciclos? ¿qué instrucción faltó o engañó?
   ¿qué comando se repitió a mano y debería ser del CLI? ¿qué worker/modelo rindió mejor por costo?
2. **Decide** una mejora concreta y pequeña (o ninguna — "sin mejora" es un resultado válido; anótalo):
   - error reutilizable → `agentic-dev learn ...`
   - instrucción de skill incorrecta/faltante → editar `hermes/skills/agentic-dev/<skill>/SKILL.md`
   - automatización repetida → código en `agentic_dev/` con test en `tests/`
   - convención del repo de trabajo → `.agent/conventions.md` de ese repo
3. **Aplica** en rama propia del framework:
   ```
   cd <AGENTIC_DEV_HOME>
   git switch -c self-improve/<fecha>-<slug> main
   # cambios + test
   uv run --with pytest --with pyyaml python -m pytest -q      # debe quedar verde
   git add <archivos explícitos> && git commit -m "feat(self-improve): <qué y por qué>"
   git switch main && git merge --no-ff self-improve/<fecha>-<slug> && git push origin main
   agentic-dev install-hermes                                   # solo si cambió el plugin o la lista de skills
   ```
   Si los tests fallan y no lo resuelves en 2 intentos: `git switch main`, deja la rama sin mergear y anótalo.
4. Cambios grandes (nuevo agente, cambio de la máquina de estados) → pídele el diseño a un worker Opus
   (`agentic-dev claude --model opus --label architect`) antes de tocar código.

## Límites (no negociables)
- Nunca debilitar `HARD_DENY` del guard (borrar BD completa / repo, force-push a ramas protegidas, secretos) ni
  subir límites de reintento para "que pase". Nunca borrar tests para ponerlos en verde.
- Una mejora por tarea. El historial de `main` del framework aparece en el panel como "auto-mejoras".
