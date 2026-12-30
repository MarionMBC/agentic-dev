---
name: agentic-visual-qa
description: QA visual: comprueba el contrato visual sellado, con evidencia y juez independiente
version: 0.2.0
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

## Contrato visual (V2.6) — lo que decide si pasa
Mirar una captura no alcanza: los modelos de visión fallan la mayoría de los textos desbordados y solapes (UI-Lens,
CVPR 2026). Por eso `task advance` solo sale de VISUAL_QA con evidencia comprobada por la herramienta.

1. **En SPEC/PLAN, antes de programar**: `agentic-dev visual --task T --init` crea `visual-spec.json`. Escríbelo desde lo
   que pidió el usuario, no desde el código. Por pantalla:
   - `path`, `viewports`, `ac`, `steps` para llegar al estado (click, fill, press, select, hover, check, goto, wait_for, wait_url);
   - `expect`: `text`, `visible`, `hidden`, `count`, `css`, `box`, `value`, `url`. Textos, colores y medidas exactos si
     el usuario los dio. Un caso por estado: vacío, error, cargando, con datos;
   - `reference`: `{"desktop": "references/x.png"}` si hay mockup, captura aprobada o el `before` de algo que no debe
     cambiar. Se compara píxel a píxel (`max_diff` 0.01) y por zonas de 48 px (`max_local_diff` 0.2). Un mockup con otro
     ancho: declara `viewport_sizes`. Sin referencia: `design_source: "sin referencia: <motivo>"`, y el reporte lo dice.
   - Sesión: `setup` (pasos de login, clave con `{"fill": {"selector": "#clave", "env": "E2E_CLAVE"}}`) o `storage_state`.
   - Flutter, PDF, correo: `{"id": "x", "kind": "image", "file": "test/goldens/x.png", "command": "flutter test --update-goldens …"}`.
     El comando debe generar el PNG en esa corrida.
   Al escribir el contrato por primera vez, repasa qué otros estados pide la spec: teléfono y tableta (una columna que
   solo existe en ancho va en una pantalla aparte), papel, archivos que se descargan, edición, comparativos, datos
   mixtos y vacío. Lo que falte lo va a pedir el juez, y cada ronda vuelve a mirar todas las capturas.
   Al salir de PLAN queda sellado (contrato + bytes de las referencias).
2. **En VISUAL_QA**: `agentic-dev visual --task T --verify --start`. Falla con expectativa incumplida, diferencia con la
   referencia, texto cortado/tapado/encimado, imagen rota o deformada, página en blanco, `undefined`/`NaN`, desborde
   horizontal, 4xx/5xx, excepción o error de consola, redirección (login) o pantalla que no se queda quieta. Un servidor ya
   levantado se rechaza salvo `--existing "<cómo sabes que sirve este código>"`.
3. `agentic-dev visual --task T --judge`: un worker que no vio la implementación abre cada captura (lo prueba con códigos
   de control) y busca en qué no coincide con lo pedido. FAIL → FIX.
4. `task advance T`. La evidencia tiene que seguir vigente al cerrar: cualquier cambio de código posterior
   obliga a verificar y juzgar otra vez. Por eso, antes de VISUAL_QA: subir la versión, integrar la rama base y terminar los
   arreglos de review. README, CHANGELOG y `docs/` no la invalidan (salvo que el repo sea un sitio de documentación).

Prohibido para pasar: aflojar tolerancias, agregar `mask`/`layout_ignore`/`allow` para tapar un fallo, reemplazar la
referencia por una captura del resultado, o `--reseal` porque el código no llega. `--reseal --reason` es para cuando
**cambió lo pedido** o el contrato estaba mal escrito; queda en el reporte. `skip VISUAL_QA --no-visible-change` deja la
tarea sin nivel VERIFICADO.

## Procedure (exploración y capturas sueltas, además del contrato)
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
6. Escribe/completa `visual.md` (el comando reescribe su bloque entre marcadores; tus notas van fuera de él): por AC visual → verificado / fallo / no verificable (por qué).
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
`agentic-dev task advance T` sale de VISUAL_QA (exige contrato, evidencia y juez). Capturas sueltas: `*-visual-report.json` con `ok: true` o fallos triados.
