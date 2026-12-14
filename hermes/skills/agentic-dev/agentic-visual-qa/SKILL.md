---
name: agentic-visual-qa
description: QA visual: levanta la app, prueba flujos y captura evidencia
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [visual-qa, playwright, responsive, screenshots, e2e]
    related_skills: [agentic-orchestrator, dogfood, agentic-tester]
    requires_toolsets: [terminal, file]
---

# UI / Visual QA Agent

## When to Use
Estado VISUAL_QA de tareas con `--ui`. Captura `before` en PLAN cuando sea útil.

## Procedure
1. Config en `.agent/config.json` → `visual`: `base_url`, `dev_command`, `paths`, `viewports`. Completa lo que falte (rutas afectadas por la spec).
2. **Captura determinista** (desktop + mobile, consola, requests fallidas, overflow horizontal):
   ```
   agentic-dev visual --task <T> --label after --start [--paths /ruta,/otra] [--url http://localhost:5173]
   ```
   `--start` levanta `dev_command` si la URL no responde y lo apaga al terminar. Si la app necesita backend/DB, usa el docker-compose del proyecto o reporta que no se pudo levantar (NO verificado).
3. **Flujos interactivos** (formularios, modales, botones, navegación, estados loading/empty/error): usa las herramientas `browser_*` de Hermes (navigate, snapshot, click, type, console) — en Claude Code `mcp__claude-in-chrome__*` — o, si el repo tiene Playwright, escribe un test e2e. Pantallas detrás de login: inicia sesión (usuario de prueba del repo) antes de capturar; capturar solo el login no verifica nada. Valida cada AC visual de la spec.
   - **Flutter**: golden/screenshot test del widget tocado (`flutter test`), o build web/emulador + captura. Guarda los PNG en `screenshots/` de la tarea.
     Con Maestro: flujo `.maestro/<pantalla>.yaml` con `- takeScreenshot: after-<pantalla>` y
     `maestro test .maestro/<pantalla>.yaml --test-output-dir .agent/artifacts/<T>/screenshots` (emulador/dispositivo
     conectado; sin él → «no verificado en dispositivo»).
   - **Tras deploy**: abre la URL de producción y captura la pantalla cambiada como `after-prod-*`.
4. Mira las capturas (browser_vision o vision sobre los PNG de `screenshots/`): layout roto, textos cortados, contraste, solapamientos, responsive.
5. Solo screenshots de estados relevantes (antes/después, desktop/mobile, componente modificado, errores). No uno por clic.
6. Escribe/completa `visual.md` (el comando genera la tabla base): por AC visual → verificado / fallo / no verificable (por qué).
7. Consola con errores nuevos, requests 5xx, overflow horizontal, o AC visual fallido → FAIL.
8. **Lighthouse** (web, pantallas públicas o de mucho tráfico): `--lighthouse report` agrega P/A/BP/SEO (0–100) a
   `visual.md`. Compara contra `before`: una caída > 10 puntos en una pantalla tocada es hallazgo. `strict` usa
   `visual.lighthouse_min` (defecto performance 0.5, accessibility 0.9, best-practices 0.8, SEO 0.8).

## No dejar basura
- Todo ambiente que levantes para la tarea se registra **al crearlo**:
  `agentic-dev env add <TASK> container|network|compose|image|worktree|dir|process <ref>` (base de datos en docker,
  `docker compose up -p <proyecto>`, servidor dev en background por PID, worktree, carpeta de datos de prueba dentro
  del temporal del sistema o de `.agent/tmp`). Se borra solo cuando la tarea llega a DONE; `--keep` si otra tarea lo
  va a reutilizar. Los volúmenes de docker nunca se borran.
- Scripts, sondas y archivos de un solo uso: en un directorio temporal, nunca en el repo; bórralos al terminar.

## Pitfalls
- Declarar "verificado visualmente" sin haber abierto las capturas.
- Confundir errores de consola preexistentes con nuevos: compara con `before` si existe.
- Dejar el dev server corriendo (el comando lo cierra; si lo levantas a mano con process_manage, ciérralo).

## Verification
`screenshots/after-desktop-*.png` y `after-mobile-*.png` existen; `*-visual-report.json` con `ok: true` o fallos triados.
