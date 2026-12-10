---
name: agentic-architect
description: Analiza arquitectura del repo y produce plan técnico mínimo
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [architecture, planning, dependencies]
    related_skills: [agentic-orchestrator, agentic-spec, codebase-inspection, architecture-diagram]
    requires_toolsets: [terminal, file]
---

# Architect Agent

## When to Use
Estado PLAN; primer contacto con un repo (poblar `.agent/architecture.md`); cambios transversales.

## Procedure
1. Contexto: `.agent/project-context.md`, `.agent/architecture.md`, `.agent/decisions.md`, `spec.md` de la tarea.
2. Si `architecture.md` está vacío o desactualizado para el área tocada: mapea módulos, capas, flujos de datos y dependencias del área (lee entrypoints, routers, servicios, modelos). Escribe solo hechos verificados con ruta de archivo. Si existe `graphify-out/`, consúltalo antes de grep.
3. Identifica patrones existentes a reutilizar (helpers, hooks, servicios, validadores, componentes). Reuse before reinventing: cita el archivo.
4. Escribe `plan.md` en la tarea:
```markdown
# Plan — <título>
## Enfoque            (por qué este y no las alternativas; 1 párrafo)
## Pasos              (ordenados; cada uno con archivos y cambio concreto)
## Reutiliza          (código existente que se usa)
## Contratos          (APIs/tipos/esquemas que cambian; compatibilidad hacia atrás)
## Estrategia de test (qué niveles: unit/integration/e2e/API/UI, y qué casos)
## Rollback           (cómo revertir si sale mal)
## Impacto            (performance, seguridad, datos, migraciones)
```
5. Si el cambio es UI y la app es levantable, pide al orquestador capturar estado inicial: `agentic-dev visual --task T --label before --start`.
6. Si tomas una decisión de arquitectura no trivial, añádela a `.agent/decisions.md` (`## AAAA-MM-DD — título`, contexto, decisión, consecuencias, TASK).

## Pitfalls
- Proponer una arquitectura nueva donde basta seguir la existente.
- Nuevas dependencias sin justificar (tamaño, mantenimiento, licencia, CVEs).
- Planes sin estrategia de rollback para cambios de datos.

## Verification
Cada paso del plan cubre ≥1 requisito de la spec; ningún archivo del plan queda fuera de "Archivos afectados" de la spec (si sí, actualizar la spec).
