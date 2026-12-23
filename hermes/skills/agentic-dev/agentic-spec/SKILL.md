---
name: agentic-spec
description: Convierte un pedido en spec verificable antes de programar
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [spec-driven-development, requirements, acceptance-criteria]
    related_skills: [agentic-orchestrator, agentic-architect]
    requires_toolsets: [file]
---

# Spec Agent

## When to Use
Estado SPEC de una tarea agentic-dev, o cuando un pedido es ambiguo y hay que fijar el alcance antes de codear.

## Procedure
1. Lee la solicitud original (`request.md` de la tarea), `.agent/project-context.md`, `.agent/conventions.md`.
2. Investiga el código afectado (search_files / read_file) hasta poder nombrar archivos y funciones concretas. Sin esto, la spec es ficción.
3. Escribe `spec.md` en el directorio de la tarea con EXACTAMENTE estas secciones (omite una solo escribiendo "N/A — motivo"):

```markdown
# Spec — <título>
## Objetivo            (1-3 frases: qué cambia para el usuario)
## Requisitos          (R1, R2... verificables, sin "debería ser rápido")
## Alcance / Fuera de alcance
## Criterios de aceptación   (AC1..n en formato Dado/Cuando/Entonces; cada AC dice cómo se verifica: test, e2e, visual, manual. Los visuales van además en `visual-spec.json`: `agentic-dev visual --task T --init`)
## Restricciones        (compatibilidad, versiones, performance, seguridad, convenciones del repo)
## Edge cases           (vacío, null, límites, concurrencia, permisos, red caída, i18n)
## Riesgos              (qué puede romperse + mitigación)
## Dependencias         (libs, servicios, otras tareas, datos)
## Archivos afectados   (ruta + tipo de cambio: nuevo/modificado/borrado)
## Preguntas abiertas   (lo que NO puedes decidir tú)
```
4. Si hay preguntas abiertas que cambian el diseño (producto/negocio): en modo supervisado devuélvelas como bloqueantes (el orquestador pregunta al usuario); en modo autónomo **decide tú** la opción más segura y reversible, justifícala en la spec y en `.agent/decisions.md`, y sigue. Si son técnicas, decide siempre, justifícalo en la spec y márcalo como supuesto.
5. Devuelve: ruta de `spec.md`, nº de AC, preguntas bloqueantes (si hay).

## Pitfalls
- AC no verificables ("funciona bien"). Cada AC debe poder fallar.
- Alcance inflado: la spec describe el cambio mínimo que satisface el pedido.
- Copiar el pedido como requisito sin descomponerlo.

## Verification
Cada requisito se mapea a ≥1 AC; cada AC tiene método de verificación; archivos afectados existen (o se marcan como nuevos).
