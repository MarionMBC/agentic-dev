# Changelog

## 2.6.0 — 2026-12-22

### Verificación visual que no se puede declarar sin hacerla (TASK-009)
- **Contrato visual** (`visual-spec.json`): cómo debe verse cada pantalla, escrito antes de programar y sellado al salir de
  PLAN. `visual --init | --verify | --judge | --reseal --reason`.
- `task advance` no sale de VISUAL_QA sin evidencia que cumpla el contrato, hecha con el código actual, con las capturas
  intactas y PASS de un juez independiente. Antes salía sin una sola captura.
- `--verify` compara con la imagen de referencia (pixelmatch: total y por zonas de 48 px, así un botón faltante no se pierde en
  el promedio) y revisa la geometría: texto cortado, tapado o encimado, imagen rota o deformada, página en blanco,
  `undefined`/`NaN`, desborde, 4xx/5xx, redirección al login, pantalla inestable, servidor ajeno.
- El juez demuestra que abrió cada captura con códigos de un solo uso. `visual.judge: "off"` lo desactiva y el reporte lo dice.
- `task skip VISUAL_QA` se rechaza si el diff toca UI. Con `--no-visible-change` se omite, sin nivel VERIFICADO.
- Las capturas sueltas fallan con 4xx y avisan si la página terminó en otra ruta.
- La evidencia debe seguir vigente al cerrar: un cambio de código en DOCS o ARTIFACT obliga a verificar otra vez, y volver a un
  paso anterior baja el nivel alcanzado.
- El reporte publicado muestra tablas de verdad (antes salían como texto con barras) y se lee en el teléfono.
- Las tareas creadas antes de 2.6 conservan las reglas anteriores.
- **Límites**: no impide que un agente falsifique archivos en disco a propósito, y sin imagen de referencia solo se comprueba
  lo que el contrato enumera más lo que vea el juez.
- Actualizar: `cd visual && npm ci` (nuevas: pixelmatch, pngjs).

## 2.5.0 — 2026-12-14

### Sin ambientes basura (TASK-008)
- `agentic-dev env add T <tipo> <ref> [--keep]` registra lo que un agente levanta para una tarea: `container`,
  `network`, `compose`, `image`, `worktree`, `dir`, `process`. Al llegar a DONE se borra solo (modo `full`; en
  `guarded` se lista con el comando para hacerlo con autorización); BLOCKED lo conserva para retomar; `--keep` lo
  deja (base de desarrollo compartida). `env list` y `env clean T`.
- Los volúmenes de docker no se borran nunca (regla `docker-volume-loss` del guard, en todo modo): un compose se baja
  sin borrar sus volúmenes y el aviso los nombra, para borrarlos a mano si sobran.
- Nunca borra lo que no reconoce. Una carpeta solo se registra si está dentro del temporal del sistema (raíces fijas,
  no TEMP/TMP) o de `.agent/tmp`, sin enlaces en la ruta y sin ningún repositorio adentro, ni `.git` ni bare (se comprueba al registrar y otra vez al borrar).
  Todo ambiente guarda su identidad (hora de arranque, id docker, carpeta de trabajo del compose, id de archivo) y no se toca si cambió (PID reciclado,
  contenedor recreado con el mismo nombre). Un proceso se baja con todo su árbol. El árbol principal no es un
  worktree borrable.
- `agentic-dev security` borra su carpeta temporal (había 1117 `agentic-sec-*` acumuladas en `%TEMP%`).
- Construir una imagen nueva del worker borra las viejas de más de 7 días (1,15 GB cada una); `clean --yes`, todas.
- La cuarentena de los workers aislados se purga a los 14 días (`policy.json` → `quarantine_days`).
- `task merge` borra la rama `agentic/TASK-*` (local y remota) tras mergear, en modo `full` y solo si el push de la
  base salió bien; su cabeza queda en el ledger.
- `agentic-dev clean` lista la basura (temporales del escáner, cuarentena vencida, imágenes viejas, ramas mergeadas
  de tareas DONE, carpetas huérfanas de workers aislados, ambientes sin bajar, carpetas `tmp*` sueltas en el repo);
  `clean --yes` la borra. El guard pide
  autorización a un agente en modo guarded antes de `clean --yes` o `env clean`.
- Skills y subagentes revisores: registrar cada ambiente al crearlo; scripts y sondas fuera del repo, borrados al
  terminar.

## 2.4.0 — 2026-12-13

### Workers aislados (TASK-007)
- **`agentic-dev claude … --isolation docker|wsl`** (o `AGENTIC_DEV_WORKER_ISOLATION` / `workers.isolation`).
- **docker**: imagen `agentic-dev-worker:2.1.337` (`docker/worker.Dockerfile`, Node 22 por digest, claude-code
  2.1.337), que se construye sola. **El worker trabaja sobre una copia del repo**, sin archivos ignorados, secretos,
  symlinks ni `.git`. El `.git` del host y las dependencias ignoradas conocidas entran en solo lectura. Al terminar, el
  host aplica en Python solo los archivos regulares cambiados. Deja fuera, en cuarentena y con alerta:
  - symlinks;
  - nombres equivalentes a `.git`;
  - rutas que el host ejecuta (`.claude/`, `.mcp.json`, `.vscode/`, `.gitmodules`, hooks…);
  - nombres que Windows no conserva (punto o espacio final, 8.3, dispositivos);
  - `.gitignore`/`.gitattributes` a cualquier profundidad, `mise.toml`, `.cursor/`, `.zed/`;
  - todo `.agent/` salvo notas e imágenes de la tarea en curso (la copia tampoco lleva las otras tareas);
  - archivos nuevos ignorados por git, `__pycache__`/`*.pyc`/`*.pth` y dependencias;
  - renombres solo de mayúsculas, y escrituras a través de symlinks o junctions del host;
  - el estado de las tareas;
  - los archivos que el host cambió durante la corrida.

  Las alertas quedan en `workers.jsonl` y en el reporte del worker. Además: credenciales en una carpeta descartable, el
  framework en solo lectura, sin conectores de claude.ai (`--strict-mcp-config`), `--cap-drop ALL`,
  `no-new-privileges` y límites de memoria, CPU y procesos. Hay `timeout` dentro del contenedor y `docker rm -f` como
  respaldo. Todo se borra siempre, y los restos de corridas caídas se limpian.
- **wsl**: `claude` dentro de una distro WSL2 (`AGENTIC_DEV_WSL_DISTRO` / `workers.wsl_distro`), con los tokens
  reenviados por `WSLENV`. La distro se valida y se rechaza `docker-desktop`. Aísla las herramientas y los procesos,
  no los archivos.
- El guard corre dentro del sandbox con la misma configuración que en el host: las variables `AGENTIC_DEV_*` del guard
  se pasan por nombre (o por `WSLENV`). Verificado en vivo: bloquea leer la copia de credenciales.
- El contenedor recibe solo el access token, sin refresh token, y nunca se copia nada de vuelta al host. Un token que
  vence antes del `--timeout` se rechaza con instrucciones.
- Endurecimiento: `--read-only` con tmpfs. El framework se monta como copia propia y su settings de hooks va en solo
  lectura. El guard corre con `/usr/bin/python3 -I`, así que no se puede reemplazar plantando un paquete. Los reportes
  del worker no se escriben a través de symlinks (`util.safe_write`).
- Reporte HTML: los links escapan comillas, así que un texto del worker no puede inyectar atributos (`onmouseover`).
- Reporte HTML: solo embebe imágenes de `screenshots/` de la propia tarea; otra ruta (`../../.claude/.credentials.json`)
  o una URL externa se muestran como texto.
- Una corrida aislada se rechaza si `.git/config` (o la config de un submódulo) tiene credenciales: `extraheader`,
  `usuario:clave@` o un token como usuario (`ghp_…@`).
- Reporte HTML: las imágenes se arman después de los links y las negritas, así que un link dentro del texto
  alternativo ya no puede inyectar atributos (`onerror`). Los encabezados de cada sección bajan un nivel, para que una
  nota no se haga pasar por una sección del reporte. Un link no puede contener una imagen en su URL (el
  HTML de la figura cerraría el `href`). Una sección que deja un bloque de código abierto se cierra
  sola, así que no se traga el encabezado de la siguiente.
- Alerta también cuando el worker cambia `security.md` o `verdict.md` de la tarea. `.git/config` con un token clásico
  de 40 hex o de Azure DevOps como usuario rechaza la corrida.
- La imagen base declara Node 22.24.0, que incluye el fix de CVE-2026-111497.
- WSL exige `python3` >= 3.11 en la distro (sin él el guard no correría).
- El tag de la imagen incluye un hash del Dockerfile.
- Guard: la lectura de secretos se detecta aunque vaya detrás de envoltorios (`sudo`, `env`, `xargs`, `$(…)`) y en
  código inline (`python -c`, `node -e`), y cubre más verbos (base64, jq, tar, curl `@.env`, sort, source…). Las
  credenciales de Claude están bloqueadas con cualquier verbo, al igual que la carpeta de config (con Bash, `cd`, `cp`
  o Grep/Glob). Siguen permitidos `cp .env.example .env` y las redirecciones `> .env`.
- `security-ai` respeta `workers.isolation`, y una `.agent/config.json` inválida da un error claro en vez de un traceback.
- `workers.jsonl` y la salida de `agentic-dev claude` dicen en qué aislamiento corrió el worker.
- Guard: todas las comprobaciones de lectura de secretos son lineales (un comando de 200 KB se analiza en menos de 0,4 s).

## 2.3.0 — 2026-12-13

### Plugin de Claude Code (TASK-006)
- `claude/` se empaqueta como plugin (`.claude-plugin/plugin.json`, `hooks/hooks.json`), con marketplace en la raíz:
  `/plugin install agentic-dev --marketplace MarionMBC/agentic-dev`. `claude plugin validate` pasa, y un test lo
  comprueba cuando está el CLI de Claude.
- Evals con `claude plugin eval` (`claude/evals/`): orden de fases del pipeline y delegación al
  `agentic-dev:agentic-reviewer`. Con haiku, una corrida por caso y ablación: con plugin 1/2, sin plugin 0/2 ($0.15).
  `pipeline-phases` pasó en una corrida aparte: con 1 corrida la señal es inestable, así que conviene `--runs 3`.
- Comandos, agentes y el hook de autonomía ya no tienen rutas de una máquina: usan `agentic-dev where [--skill rol]`,
  `AGENTIC_DEV_ROOT` y `AGENTIC_DEV_V1_ROOT`. Un test impide que vuelvan a aparecer.
- `cc-hook autonomy`: corre el hook de autonomía con el intérprete del CLI. En el plugin, un fallo (CLI viejo o
  ausente) nunca bloquea el prompt: antes, un error de argparse salía con código 2 y Claude Code descartaba el prompt.
- `install-claude` detecta el plugin habilitado e instalado para el usuario. En ese perfil quita los hooks clásicos de
  agentic-dev (deja intactos los del usuario) y aparta las copias de comandos y agentes como `*.pre-plugin.bak`:
  si quedaran, tapan el `/agentic-dev` del plugin y cada hook se dispara dos veces. Si el plugin está habilitado pero
  no instalado, avisa y mantiene la instalación clásica.
- El hook de autonomía reconoce también la forma namespaced `/agentic-dev:agentic-dev`.
- `install-claude --mcp playwright,context7,firebase`: agrega MCP con versión fijada en cada perfil, sin reemplazar
  los existentes.
- Los shims de V1 pasan de `claude/bin/` a `bin/` (claude.ai rechaza plugins con `bin/`) y son portables
  (`AGENTIC_DEV_V1_ROOT`, `%USERPROFILE%`).
- `/agentic-dev-v1`: la descripción tenía YAML inválido (una lista implícita) y Claude Code descartaba la metadata en
  silencio. Ya está corregida.

## 2.2.0 — 2026-12-13

### Costos (TASK-005)
- **`agentic-dev costs`**: costo de Claude Code por día, modelo y sesión desde los transcripts locales de todos los
  perfiles (`~/.claude*`), con ccusage 20.1.2 en modo `--offline` (no sale nada a la red). Muestra cuánto de ese total
  fue de los workers de agentic-dev. Deja una caché que el panel muestra sin correr npx.
- **`costs --task T`** y sección «Costo» en el artifact: costo de los workers de la tarea por etiqueta, más las sesiones
  interactivas de Claude Code donde una llamada a herramienta nombró la tarea dentro del repo (incluye subagentes), sin
  contar dos veces las sesiones de los workers. El costo de una sesión es una cota superior: la sesión puede haber
  trabajado otras tareas. Lee todos los perfiles `~/.claude*` aun dentro de Claude Code (`AGENTIC_DEV_COSTS_DIRS` acota).
- ccusage corre con versión fija, `--offline`, sin telemetría, con un entorno mínimo (sin los tokens del usuario) y
  fuera del repo (un `node_modules` del proyecto no lo reemplaza).
- Los workers registran `task` en `workers.jsonl`. El panel suma todas las corridas, no solo las últimas 40.
- **`install-claude --otel <endpoint>|off`**: export OpenTelemetry nativo de Claude Code (OTLP http/protobuf) en el
  `settings.json` de usuario de cada perfil, con un marcador para que `off` quite solo lo que agregó agentic-dev.
  `http://` solo hacia un collector local; uno remoto exige `https://`.

### Corregido
- `visual` rechaza `--paths` reescritas por Git Bash (`/` → `C:/Program Files/Git/`) antes de capturar, en vez de
  registrar un fallo falso de VISUAL_QA.
- Panel: las tablas con scroll se pueden enfocar con el teclado (axe `scrollable-region-focusable`).

### Mejorado
- `task merge` deja el ledger en el mensaje del merge (hash de la rama, base previa, cómo revertir y re-aplicar,
  artifact) y en una git note propia (`refs/notes/agentic-ledger`, se ve con `git log --notes=agentic-ledger`) con el
  comando `git revert -m 1 <hash>` exacto; solo esa ref se pushea con el merge, nunca otras notes.

## 2.1.0 — 2026-12-13

### Calidad (TASK-004)
- **Reglas estructurales ast-grep**: `agentic-dev rules init` crea `sgconfig.yml` + `.agent/rules/<lenguaje>.yml`
  (Python, TypeScript, TSX, JavaScript) contra errores típicos de agentes: `.only` olvidado, catch vacío,
  `except … pass`, `shell=True`, `verify=False`, `eval`/`exec`/`new Function`, `@ts-ignore`, `dangerouslySetInnerHTML`.
  Gate `structural` (`ast-grep scan`, `@ast-grep/cli@0.51.3` vía npx si no está instalado). No pisa reglas existentes.
- **Mutation testing solo sobre lo cambiado**: gate `mutation` con `{files}`, `{files_csv}` (Stryker `--mutate`) y
  `{modules}` (mutmut 3) reemplazados por los archivos fuente cambiados contra la base de la tarea (sin tests); sin
  cambios = skipped. Lee el score de Stryker (`reports/mutation/mutation.json`) y mutmut
  (`mutants/mutmut-cicd-stats.json`), ignorando reportes viejos. `quality.mutation` report | strict
  (`quality.mutation_min_score`, 60). Discovery lo propone si hay Stryker o mutmut. `gates --base ref`.
- **Lighthouse en VISUAL_QA**: `visual --lighthouse report|strict` (lighthouse 13.7.0 con el Chromium de Playwright,
  mobile y desktop según viewport, una corrida por ruta y factor de forma). Columna P/A/BP/SEO en `visual.md`;
  `strict` falla por debajo de `visual.lighthouse_min`.
- **e2e Flutter**: discovery propone `patrol test`, `maestro test .maestro` o `flutter test integration_test`.
- **Rutas seguras en los comandos**: las rutas cambiadas se leen sin escapar (`core.quotePath=false -z`, nombres con
  tildes incluidos), van siempre entre comillas y se insertan en una sola pasada. Un archivo de código cuyo nombre trae
  metacaracteres de shell (`& | ^ % ! < > " \` ;`) hace **fallar** el gate (no se verificó: no cuenta como passed); `$`,
  `#`, `'` y `()[]{}` (rutas de Remix/TanStack) se pasan literales. Un placeholder entre comillas en el comando
  configurado también falla. Base inválida: se intenta `origin/<base>` y si no existe se informa.
- Lighthouse corre sin shell (`node npx-cli.js`), borra el reporte anterior antes de correr, trata exit ≠ 0 como error
  y mata el árbol de procesos al vencer el timeout. Reportes con hash de la ruta en el nombre.
- El gate `mutation` borra los reportes previos antes de correr; `mutants/`, `.stryker-tmp/` y `reports/mutation/`
  nunca cuentan como código de la tarea.

### Corregido
- Guard: la detección de borrado de repo miraba todo el resto del comando después de `rm -r…` (`rm -rf build; git add .`
  dentro de un repo se leía como borrar `.`). Ahora analiza cada segmento de la cadena por separado y reconoce el flag
  recursivo en cualquier posición (`rm -f -r`, `--recursive`, `Remove-Item <ruta> -Recurse`, `-LiteralPath`, `rd /s`).
- `rules init` nunca escribe a través de symlinks ni fuera del repo.

## 2.0.0 — 2026-12-13

V1.0 queda congelada en el tag `v1.0.0` (worktree `~/agentic-dev-v1`, CLI `agentic-dev-v1`, comando Claude Code
`/agentic-dev-v1`). El formato de `.agent/` no cambia: una tarea empezada en V1 sigue en V2 y viceversa.

### Reglas que pasan del prompt al código (Claude Code)
- `agentic-dev cc-hook pretool`: hook PreToolUse de la sesión orquestadora con el mismo `hard_deny` que el guard de
  Hermes y los workers (antes solo los workers lo tenían).
- `agentic-dev cc-hook stop`: hook Stop que no deja cerrar el turno con tareas tocadas en la sesión fuera de
  DONE/BLOCKED o sin artifact publicado (acotado a 3 avisos por sesión).
- Hook de autonomía (`claude/hooks/agentic-autonomy.py`): se activa solo por mensajes del usuario (V1 escaneaba el
  transcript completo y se activaba si una herramienta imprimía el marcador); distingue V1/V2 y guarda
  `{"flow","since"}` en el flag de sesión.
- `agentic-dev install-claude [--check]`: instala comandos, subagentes y hooks en `~/.claude` y `~/.claude-otros`,
  idempotente, con backup `settings.json.bak-agentic-dev`.

### Review y workers
- Subagentes `agentic-reviewer` y `agentic-security-reviewer` (solo lectura, contexto limpio, veredicto JSON).
- `agentic-dev claude --verdict`: salida validada por JSON Schema (`verdict`, `summary`, `findings[]`),
  `verdict-<label>.json` en la tarea, exit 3 = FAIL; sin veredicto válido = error.
- `--max-budget-usd` para acotar el gasto de un worker.
- Modelos al día: `claude-sonnet-5-5`, `claude-haiku-5-5`.

### Seguridad
- Scanner `actions` (zizmor 1.33.1) sobre `.github/workflows`; se suma automáticamente a configs de V1.
- Imágenes Docker de fallback fijadas por tag + digest (gitleaks 8.30.1, osv-scanner 2.7.1, semgrep 1.189.0,
  trivy 0.77.0); gitleaks corre sin red.
- CI: actions fijadas a checkout v7.0.1 / setup-python v7.1.0 por SHA, `persist-credentials: false`, job zizmor,
  Dependabot (actions, npm, pip), matriz Python 3.11–3.14.
- Hook del orquestador: los argumentos de herramientas MCP pasan por las mismas reglas irreversibles que la terminal
  (paridad con el hook de workers). `git -c k=v push`, `git -C dir push` y `git --opt push` ya no esquivan las
  reglas de push/force-push/borrado de rama. Guard no disponible = error visible (exit 1), no un pase silencioso.
- `install-claude`: escritura atómica de `settings.json`, conserva el primer backup con sus permisos, no persiste
  ejecutables del directorio actual ni rutas con `$`, comillas o `%`.
- Workers: label saneado para nombres de archivo; `verdict-<label>.json` redactado. Títulos de tareas inyectados en
  el contexto marcados como dato. Fallback Docker monta el repo en solo lectura.

### Calidad
- Gates opcionales `deadcode` y `diff_coverage` (sin comando = skipped).
- Visual QA: Playwright 1.66.0 + axe-core 4.14.1 (WCAG 2.1 AA) por captura; `visual.a11y` report|strict|off.
