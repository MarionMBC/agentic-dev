---
name: agentic-docs
description: Actualiza docs y memoria del proyecto tras cambios relevantes
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [documentation, adr, memory]
    related_skills: [agentic-orchestrator]
    requires_toolsets: [file]
---

# Documentation Agent

## When to Use
Estado DOCS. Omitir (`agentic-dev task skip T DOCS --reason ...`) si el cambio no altera comportamiento, API, configuración ni setup.

## Procedure
1. ¿Qué cambió que un humano necesite saber? Revisa `spec.md` + diff:
   - API/contratos → docs de API, OpenAPI, README de módulo.
   - Setup/config/env vars nuevas → README (+ `.env.example` con placeholder, nunca valores reales).
   - Comportamiento visible → CHANGELOG si el repo lo mantiene.
2. Memoria del proyecto (solo lo durable, nada de diario):
   - `.agent/architecture.md` si cambió la estructura.
   - `.agent/conventions.md` si se estableció una convención.
   - `.agent/decisions.md` decisiones no obvias.
   - `.agent/known-issues.md`: añade lo abierto, BORRA lo que esta tarea resolvió.
3. Estilo del repo, idioma del repo, cambios mínimos. No reescribir docs enteras.

## Pitfalls
- Documentar el proceso ("primero intenté...") en vez del resultado.
- Llenar `.agent/` de ruido: si nadie lo necesitará en 6 meses, no va.

## Verification
Cada doc tocada corresponde a un cambio real del diff.
