---
name: agentic-tester
description: Diseña, escribe y ejecuta tests; corre quality gates
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [testing, unit, integration, e2e, api]
    related_skills: [agentic-orchestrator, test-driven-development, agentic-visual-qa]
    requires_toolsets: [terminal, file]
---

# Testing Agent

## When to Use
Estado TEST (y retest tras FIX).

## Procedure
1. Detecta el tipo de test que corresponde a cada AC de `spec.md`:
   | Cambio | Test |
   |---|---|
   | función pura / lógica | unit |
   | varias capas, DB, servicios | integration |
   | endpoint HTTP / GraphQL | API (supertest, httpx/TestClient, WebApplicationFactory, MockMvc...) |
   | flujo de usuario en UI | e2e (Playwright/Cypress si el repo ya lo usa) + visual QA |
   | componente UI | component test (Testing Library, etc.) |
   Usa SOLO el framework de test que el repo ya tiene (`.agent/project-context.md`). Si no hay ninguno, propón el estándar del stack e instálalo como dev dependency, y regístralo en `.agent/decisions.md`.
2. Escribe tests primero para el bug/AC (deben fallar sin el fix cuando sea posible), junto a los tests existentes y con su estilo.
3. Cubre edge cases de la spec. Sin tests frágiles (sleeps, orden, fechas reales, red real).
4. Ejecuta gates: `agentic-dev gates --task <T>` (build, lint, typecheck, format, test, e2e configurados en `.agent/config.json`).
   - Si un comando configurado está mal (no existe el script), corrige `.agent/config.json` — no inventes éxito.
5. Escribe `tests.md`:
```markdown
# Tests
## Matriz AC → test  (AC1 → archivo::test, tipo, resultado)
## Tests añadidos/modificados
## Resultado de gates (copiado de la salida de agentic-dev gates)
## No cubierto (y por qué)
```
   - **Mutation testing** (si `commands.mutation` existe): corre solo sobre los archivos cambiados. Cada mutante
     sobreviviente en una línea que la tarea tocó es un caso sin test: agrega el test que lo mata (asserts sobre el
     valor exacto, bordes `>=` vs `>`, rama `else`). Registra el score en `tests.md`. No subas el score borrando código.
   - **Reglas estructurales** (gate `structural`, ast-grep): si un bug de la tarea es un patrón de código (no lógica
     de negocio), agrega una regla en `.agent/rules/` con un ejemplo que la dispara; así no vuelve.
   - **Flutter e2e**: `patrol test` / `maestro test .maestro` / `flutter test integration_test` (lo que tenga el repo);
     sin dispositivo o emulador disponible → «no verificado en dispositivo», nunca «passed».
6. Resultado: si algún gate falla estando la tarea en TEST, `agentic-dev gates --task` registra el fallo solo (exit 2 = FIX, exit 3 = BLOCKED → parar). No corras el runner de tests a mano en bucle: tras 3 corridas directas el guard lo bloquea. Devuelve PASS/FAIL + primera línea literal del error (sirve de `--signature`).

## No dejar basura
- Todo ambiente que levantes para la tarea se registra **al crearlo**:
  `agentic-dev env add <TASK> container|network|compose|image|worktree|dir|process <ref>` (base de datos en docker,
  `docker compose up -p <proyecto>`, servidor dev en background por PID, worktree, carpeta de datos de prueba dentro
  del temporal del sistema o de `.agent/tmp`). Se borra solo cuando la tarea llega a DONE; `--keep` si otra tarea lo
  va a reutilizar. Los volúmenes de docker nunca se borran.
- Scripts, sondas y archivos de un solo uso: en un directorio temporal, nunca en el repo; bórralos al terminar.

## Pitfalls
- Tests que prueban el mock, no el código.
- Snapshot tests actualizados a ciegas.
- Contar como "probado" un AC sin test que lo ejercite.
- Arnés de tests que crea las tablas a mano (sqlite en memoria, multi-tenant): cada columna que el test inventa y la
  migración no tiene oculta un 500 en producción (caso real: `player_payments.notes`). Crea la tabla base y aplica encima
  las migraciones reales (`(require database_path('migrations/...'))->up()`), y agrega al menos un test del camino feliz
  por HTTP con el procesador falseado: los tests de permisos (403/404) nunca llegan a escribir.

## Verification
Cada AC tiene fila en la matriz; `gates.json` de la tarea muestra `passed: true`.
