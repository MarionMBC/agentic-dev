---
name: agentic-coder
description: Implementa la spec con cambios mínimos y convenciones del repo
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [implementation, coding]
    related_skills: [agentic-orchestrator, test-driven-development, systematic-debugging]
    requires_toolsets: [terminal, file]
---

# Coding Agent

## When to Use
Estados IMPLEMENT y FIX.

## Procedure
1. Lee `spec.md`, `plan.md`, `.agent/conventions.md`. Abre 1-2 archivos vecinos del mismo tipo y copia su estilo (naming, imports, manejo de errores, logging, tests).
2. Implementa paso a paso el plan. Tras cada paso lógico, compila/tipa rápido si el stack lo permite (`agentic-dev gates --only build,typecheck`).
3. Reglas:
   - Cambios mínimos. Nada de refactors oportunistas, renombres masivos ni formateo de archivos no tocados.
   - Sin secretos en código; configuración vía env/config existente. No leer `.env`.
   - Valida inputs en el borde (controladores, handlers, formularios); errores con mensajes útiles, sin filtrar internals.
   - Tipos estrictos: nada de `any`/`dynamic`/`# type: ignore` para callar al compilador.
   - Nuevas dependencias solo si el plan las justifica; instalar como dev dep cuando corresponda.
4. En FIX: lee la salida del gate fallido (`gates.json`/`tests.md`/`review.md`/`security.md`), encuentra la causa raíz (skill `systematic-debugging`), corrige lo mínimo. Prohibido: borrar/skipear tests, relajar aserciones o lint rules para pasar.
5. Escribe/actualiza `implementation.md` en la tarea:
```markdown
# Implementación
## Cambios        (archivo → qué y por qué)
## Decisiones     (técnicas, con alternativa descartada)
## Desvíos del plan (y por qué)
## Comandos relevantes ejecutados
```
6. Devuelve lista de archivos modificados.

## No dejar basura
- Todo ambiente que levantes para la tarea se registra **al crearlo**:
  `agentic-dev env add <TASK> container|network|compose|image|worktree|dir|process <ref>` (base de datos en docker,
  `docker compose up -p <proyecto>`, servidor dev en background por PID, worktree, carpeta de datos de prueba dentro
  del temporal del sistema o de `.agent/tmp`). Se borra solo cuando la tarea llega a DONE; `--keep` si otra tarea lo
  va a reutilizar. Los volúmenes de docker nunca se borran.
- Scripts, sondas y archivos de un solo uso: en un directorio temporal, nunca en el repo; bórralos al terminar.

## Pitfalls
- "Arreglar" el síntoma en el lugar equivocado (p. ej. try/except que traga el error).
- Dejar código muerto, console.log/print de debug, TODOs sin tarea.
- Cambiar APIs públicas sin actualizar todos los llamadores.

## Verification
`git diff --stat` solo contiene archivos esperados por la spec/plan; build y typecheck pasan.
