# agentic-dev

[![CI](https://github.com/MarionMBC/agentic-dev/actions/workflows/ci.yml/badge.svg)](https://github.com/MarionMBC/agentic-dev/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **agentic-dev** is an open-source (MIT) framework for agentic software development on top of
> [Hermes Agent](https://github.com/NousResearch/hermes-agent) and Claude Code. The LLM decides what to do; a
> deterministic CLI decides whether it may proceed: task state machine with bounded fix loops, quality gates,
> security scanners (gitleaks, osv-scanner, semgrep, trivy), visual QA with Playwright and honest evidence reports.
> Documentation below is in Spanish; contributions in English or Spanish are welcome.

> **V2 (2.0.0, 2026-12-13)** — hooks deterministas en Claude Code, veredictos JSON, zizmor, imágenes por digest,
> accesibilidad en Visual QA. Ver [CHANGELOG.md](CHANGELOG.md). **V1.0** congelada en el tag `v1.0.0`:
> `git worktree add ../agentic-dev-v1 v1.0.0` + shim `agentic-dev-v1` (`PYTHONPATH=<worktree> python -m agentic_dev`).
> Claude Code: `agentic-dev install-claude` instala `/agentic-dev` (V2) y `/agentic-dev-v1`.

Framework de desarrollo agéntico sobre **Hermes Agent v0.21.4** (Nous Research): modular,
reutilizable entre repos y persistente por proyecto.

**División de responsabilidades**
- **Hermes (LLM)** decide qué hacer: razona, delega, escribe código.
- **`agentic-dev` (CLI determinista)** decide si se puede seguir y guarda la evidencia: discovery, máquina de estados con loops acotados, quality gates, scanners de seguridad, captura visual, artifacts y conocimiento.

Un modelo puede equivocarse sobre si "ya pasó". Un exit code no.

## Arquitectura

```
                        ┌──────────────────── Hermes Agent ────────────────────┐
 pedido ──► /agentic-orchestrator (skill)                                       │
            │  delegate_task(goal="skill_view('agentic-<rol>') …")              │
            ├─► agentic-spec ─► agentic-architect ─► agentic-coder            │
            ├─► agentic-tester ─► agentic-reviewer* ─► agentic-security*       │  * en paralelo, contexto limpio
            ├─► agentic-visual-qa ─► agentic-docs ─► agentic-skill-scout      │
            │  plugin agentic-dev: guard pre_tool_call + estado de tarea en el prompt
            └───────────────┬───────────────────────────────────────────────────┘
                            │ terminal
                ┌───────────▼──────────── agentic-dev CLI ────────────────────┐
                │ task (máquina de estados) · gates · security · visual       │
                │ artifact · learn · discover · init · doctor                 │
                └───────────┬─────────────────────────────────────────────────┘
                            ▼
      repo/.agent/  (contexto, decisiones, conocimiento, artifacts por tarea)
```

### Qué aporta Hermes y qué construye agentic-dev

| Necesidad | Mecanismo real en Hermes | Qué construye agentic-dev |
|---|---|---|
| Agentes especializados | Las skills (`SKILL.md`) + `delegate_task`, que **no** acepta persona, skills ni toolsets por tarea | 10 skills de rol. El rol se pasa en el `goal` («`skill_view('agentic-X')` primero») |
| Punto de entrada | Slash command por skill y bundles | Bundle `/agentic-dev` + skill `/agentic-orchestrator` |
| Skills compartidas entre repos | `skills.external_dirs` | Este repo registrado como directorio externo: `git pull` actualiza todas las máquinas |
| Skills propias del proyecto | `<repo>/.agents/skills` (sólo si el repo es de confianza) | Scout que crea skills y `hermes skills trust` en `init` |
| Contexto por repo | `AGENTS.md` o `.hermes.md` (Hermes carga sólo el primero que exista) | Bloque gestionado e idempotente en el archivo que corresponda |
| Memoria de proyecto | No existe (la memoria de Hermes es global y ocupa ~2 KB) | `.agent/` con contexto, decisiones y conocimiento |
| Loops acotados | Guardrails de herramientas, pero no un pipeline | `agentic-dev task`: límites por gate, total y por error repetido |
| Seguridad de acciones | Aprobaciones, que `hermes -z` desactiva (fuerza YOLO); tirith no existe en Windows | Plugin guard `pre_tool_call`: pide aprobación en modo interactivo y **bloquea** en modo desatendido |
| SAST y secretos | `hermes security audit` sólo revisa el propio venv de Hermes | gitleaks + osv-scanner + semgrep + trivy, normalizados |
| QA visual | Herramientas `browser_*` (interactivo) | Captura determinista con `visual/shot.mjs` (Playwright): desktop y mobile, consola, red y overflow |
| Evidencia | — | `artifacts/TASK-NNN-fecha-slug/` con `report.md` honesto |

## Pipeline (state machine)

```
DISCOVER → SPEC → PLAN → IMPLEMENT → TEST → REVIEW → SECURITY → VISUAL_QA → DOCS → ARTIFACT → DONE
                             ▲          │       │         │           │
                             └── FIX ◄──┴───────┴─────────┴───────────┘   retest vuelve a TEST (regresiones)
cualquier gate ─► BLOCKED (límite alcanzado) ─► resume (sólo un humano)
```

Estas reglas se hacen cumplir en código, no dependen del prompt:

- `SPEC → PLAN` exige `spec.md`, y `ARTIFACT → DONE` exige `report.md`.
- Límites por defecto:
  - intentos de fix por gate: TEST 3, REVIEW 2, SECURITY 2, VISUAL_QA 2;
  - total de ciclos de fix: 6;
  - el mismo error (misma firma) más de 2 veces pasa a `BLOCKED` con el motivo «el enfoque no converge».
- Una tarea `--ui` no sale de PLAN sin contrato visual (`visual-spec.json`) ni de VISUAL_QA sin evidencia del código actual
  y juez independiente PASS. Omitir VISUAL_QA con UI en el diff se rechaza; con `--no-visible-change` la tarea no llega a VERIFICADO.
- Sólo se pueden omitir `VISUAL_QA` y `DOCS`, y siempre con motivo. El motivo queda en el timeline y en el reporte.
- Los niveles de evidencia (implementado, probado, verificado) los marca la máquina de estados, no el modelo.

Los límites se configuran en `.agent/config.json` → `limits`.

## Requisitos

- Python ≥ 3.11 y git.
- Hermes Agent (v0.21+) o Claude Code como agente.
- Opcionales: gitleaks, osv-scanner, semgrep y trivy (gate de seguridad); Node.js + Playwright (QA visual).

## Instalación (una vez por máquina)

```bash
git clone https://github.com/MarionMBC/agentic-dev.git ~/agentic-dev   # o la ruta que prefieras
cd ~/agentic-dev
uv tool install --editable .               # o: pip install -e .   (instala el CLI `agentic-dev`)
(cd visual && npm install && npx playwright install chromium)   # opcional: QA visual
agentic-dev install-hermes                 # external_dirs + plugin + bundle + delegation
agentic-dev install-claude                 # Claude Code: /agentic-dev, /agentic-dev-v1, subagentes y hooks
agentic-dev doctor
```

### Claude Code como plugin (alternativa a `install-claude`)

El mismo `/agentic-dev`, los subagentes y los hooks vienen empaquetados como plugin en `claude/` (marketplace en
`.claude-plugin/marketplace.json`). El plugin necesita igual el CLI `agentic-dev` en el PATH (paso `uv tool install`):

```
/plugin install agentic-dev --marketplace MarionMBC/agentic-dev
```

Dentro del plugin, los subagentes se llaman `agentic-dev:agentic-reviewer` y `agentic-dev:agentic-security-reviewer`.
Una vez habilitado e instalado el plugin, corre `agentic-dev install-claude`. En ese perfil quita los hooks clásicos
de agentic-dev, deja los tuyos y aparta los comandos y agentes copiados como `*.pre-plugin.bak`. Así no tapan al
plugin ni se disparan dos veces. `--check` muestra antes lo que va a hacer. Si el CLI es más viejo que el plugin, el hook de autonomía termina en 0
y nunca bloquea el prompt. El guard y el Stop sí siguen bloqueando lo que corresponde.

Evals del plugin, con `claude plugin eval` (ver `claude plugin eval --help`): `claude/evals/` (fases del pipeline y
delegación al reviewer). Cada corrida usa tus credenciales; en haiku, con una corrida por caso y con y sin plugin, cuesta ~$0.15:

```bash
claude plugin eval ./claude --runs 1 --model haiku --max-cost-usd 2 --trust-plugin
```

### Servidores MCP opcionales

`agentic-dev install-claude --mcp playwright,context7,firebase` los agrega con `claude mcp add --scope user` en cada
perfil (`~/.claude*`), con versiones fijadas con al menos 7 días de antigüedad: `@playwright/mcp@0.0.86`,
`@upstash/context7-mcp@4.9.6` y `firebase-tools@15.38.1 mcp`. Firebase usa la cuenta de `firebase login`. Nunca reemplaza un servidor que
ya exista con ese nombre, y `--check` solo reporta los que faltan. Cada MCP suma herramientas al contexto de todas las
sesiones: conviene agregar solo los que se usan. Riesgos: `npx -y` fija solo el paquete principal, no sus
dependencias. El MCP de Firebase le da al agente **toda** la cuenta de `firebase login`, con todos sus proyectos; el
guard bloquea los borrados, pero no limita qué se lee. Por eso no viene por defecto: hay que pedirlo por nombre.

Scanners, instalados en local (si faltan, el runner cae a la imagen Docker equivalente; si tampoco hay Docker, el scanner queda como `not_run`, que **nunca** cuenta como limpio):

```bash
go install github.com/zricethezav/gitleaks/v8@latest
go install github.com/google/osv-scanner/v2/cmd/osv-scanner@latest
uv tool install semgrep
winget install AquaSecurity.Trivy          # o brew/apt
```

Hermes necesita un provider:

- Con `hermes model` configuras uno de forma persistente.
- También puedes elegirlo por ejecución, p. ej. `--provider copilot`, que usa la credencial de `gh`.

## Configuración por variables de entorno

| Variable | Para qué |
|---|---|
| `AGENTIC_DEV_ALLOW` | Categorías de alto impacto autorizadas en una ejecución desatendida (p. ej. `push,deploy`) |
| `AGENTIC_DEV_AUTONOMY` | Nivel de autonomía (`guarded` por defecto; también `.agent/config.json` o `~/.agentic-dev/policy.json`) |
| `AGENTIC_DEV_PROTECTED_BRANCHES` | Ramas extra protegidas contra force-push (separadas por coma) |
| `AGENTIC_DEV_RUNNER` | `1` activa el modo runner (agente desatendido sin push, deploy, secretos ni clientes SQL) |
| `AGENTIC_DEV_RUNNER_DENY_HOSTS` | Hosts (IPs o nombres) que el agente en modo runner no puede nombrar, separados por coma. Sin valores por defecto |
| `AGENTIC_DEV_CLAUDE_CONFIG_DIR` | Directorio de configuración de Claude Code para los workers (`CLAUDE_CONFIG_DIR`); por defecto `~/.claude-otros` |
| `AGENTIC_DEV_CLAUDE_PROFILE` | `claude` usa el perfil estándar (`~/.claude`) en lugar del anterior |
| `YOUTRACK_TOKEN` | Token de YouTrack (nunca se guarda en archivos) |

## Uso por repo

```bash
cd mi-repo
agentic-dev init --security-baseline         # discovery + .agent/ + contexto Hermes + docker + skills
hermes                                       # sesión interactiva; el plugin inyecta el estado
> /agentic-orchestrator agrega paginación al listado de usuarios
# o sin interacción:
agentic-dev run --oneshot --provider copilot --model claude-sonnet-5 "agrega paginación al listado"
```

En modo `--oneshot` el guard **bloquea** las acciones de alto impacto. Para autorizarlas explícitamente en una ejecución: `AGENTIC_DEV_ALLOW=push,deploy`.

### Comandos

| Comando | Qué hace |
|---|---|
| `agentic-dev init [path] [--install-skills] [--propose-docker] [--security-baseline] [--no-agents-md]` | Instalador por repo |
| `agentic-dev discover [--json]` | Detecta el stack sin escribir nada |
| `agentic-dev task new "título" --request "..." [--ui]` | Crea `TASK-NNN` |
| `agentic-dev task advance\|fail\|retest\|skip\|resume\|status T` | Transiciones de estado (exit 2 = FIX, 3 = BLOCKED, 4 = transición inválida) |
| `agentic-dev gates [--task T] [--only build,test] [--base ref]` | Ejecuta build, lint, structural (ast-grep), typecheck, format, deadcode, test, diff_coverage, mutation (solo archivos cambiados) y e2e; los que no tienen comando quedan «skipped» |
| `agentic-dev rules init` | Reglas estructurales ast-grep (`sgconfig.yml` + `.agent/rules/`) contra errores típicos de agentes; activa el gate `structural` |
| `agentic-dev security [--task T] [--only secrets,deps,sast,config,actions]` | Scanners (exit 0 = passed, 1 = failed, 5 = incompleto) Código de terceros copiado tal cual: `"security": {"exclude": ["vendor/**"]}` en `.agent/config.json` (globs por segmento: `*` no cruza `/`, `**` = cualquier profundidad; cada patrón debe anclarse en una carpeta literal; los secretos nunca se excluyen; config inválida = exit 2; el reporte muestra cuántos hallazgos se excluyeron) |
| `agentic-dev visual --task T --init \| --verify --start \| --judge \| --reseal --reason "…"` | Contrato visual: cómo debe verse (antes de programar), comprobación contra él y contra las referencias, juez independiente |
| `agentic-dev visual --task T --label before\|after --start [--paths /a,/b] [--a11y report\|strict] [--lighthouse report\|strict]` | Screenshots, consola, red, axe-core WCAG 2.1 AA y scores Lighthouse |
| `agentic-dev artifact build T` | Genera `report.md` (con la sección «Costo» de la tarea; `"costs": {"auto": false}` la apaga) |
| `agentic-dev costs [--days 7] [--task T] [--json]` | Costo de Claude Code por día, modelo y sesión (ccusage 20.1.2, offline, todos los perfiles `~/.claude*`) y de los workers; con `--task`, lo atribuido a la tarea (`costs.md`) |
| `agentic-dev where [--skill <rol>]` | Ruta del framework o de la SKILL.md de un rol (comandos y agentes del plugin la usan en vez de rutas fijas) |
| `agentic-dev install-claude --mcp playwright,context7,firebase` | Agrega servidores MCP con versión fijada en todos los perfiles; nunca reemplaza uno existente |
| `agentic-dev install-claude --otel http://localhost:4318\|off` | Activa (u apaga) el export OpenTelemetry nativo de Claude Code (métricas `claude_code.cost.usage`/`token.usage`) en los perfiles; nunca pisa una telemetría configurada a mano; `http://` solo hacia un collector local (remoto: `https://`) |
| `agentic-dev learn --search "..."` / `learn --kind common --symptom ... --cause ... --fix ...` | Base de conocimiento de errores (`--global` la comparte entre repos) |
| `agentic-dev run "pedido" [--oneshot]` | Lanza Hermes con el orquestador precargado |
| `agentic-dev install-hermes` / `doctor` | Integración con Hermes y diagnóstico |

## YouTrack (opcional, por repo)

```bash
agentic-dev youtrack setup --url https://example.youtrack.cloud --project DEMO   # detecta estados reales del proyecto
agentic-dev youtrack status | search "texto" | link TASK-001 DEMO-12 | sync | off
```

- **Token:** sólo se lee de la variable de entorno (`YOUTRACK_TOKEN` por defecto). Nunca queda en `config.json`, en los reportes ni en la imagen Docker (`compose.agent.yml` lo pasa desde el host).
- **Buscar antes de crear:** `task new` busca issues relacionadas con varios juegos de palabras clave.
  - Si encuentra alguna, **no crea nada** (exit 7) y las lista, con id, estado y link.
  - Para retomar una existente: `--issue ID`. Para crear una nueva igualmente: `--youtrack-create`.
- **Sincronización automática** con la issue:

  | Evento de la tarea | Qué hace en YouTrack |
  |---|---|
  | inicio | pasa a *In Progress* |
  | spec aprobada | comenta la spec |
  | implementado | comenta los archivos tocados |
  | cada fallo (FIX) | comenta el fallo |
  | BLOCKED | comenta el motivo |
  | cierre | pasa a *To Verify* (o se queda en *In Progress* si el proyecto no tiene esa columna) y comenta nivel de evidencia, gates, seguridad, rama/HEAD, «sin desplegar» y el punto de rollback |

- *Done* lo pone siempre un humano.
- Si YouTrack no responde, la tarea local sigue avanzando: los eventos se encolan y se reenvían con `agentic-dev youtrack sync`.

## Estructura por repo

```
AGENTS.md                (bloque agentic-dev; se respeta el resto del archivo)
.agents/skills/          skills propias del repo (Hermes las carga si el repo es de confianza)
.agent/
  config.json            comandos de gates, límites, seguridad, visual y plan de skills (editable)
  project-context.md     generado por discovery (se regenera)
  discovery.json
  architecture.md  conventions.md  decisions.md  known-issues.md
  knowledge/             common-errors · framework-errors · security-patterns · debugging-patterns
  skills/  specs/  reports/
  docker/compose.agent.yml   servicio de herramientas; no reemplaza el Docker del proyecto
  artifacts/TASK-001-2026-09-22-slug/
     request.md spec.md plan.md implementation.md tests.md review.md
     security.md security.json gates.json visual.md visual.json
     screenshots/  state.json  report.md
```

## Docker

`docker build -t agentic-dev:latest -f docker/Dockerfile .` construye una imagen de herramientas con:

- Node y Chromium (Playwright);
- Python y uv;
- gitleaks, osv-scanner, trivy y semgrep;
- el CLI `agentic-dev`.

Cada repo recibe `.agent/docker/compose.agent.yml` para correr gates y seguridad de forma reproducible:

```bash
docker compose -f .agent/docker/compose.agent.yml run --rm agent gates
```

Criterios:

- Los Dockerfile y compose que ya tenga el proyecto no se tocan.
- `--propose-docker` sólo escribe una propuesta en `.agent/docker/proposed/` cuando el repo no tiene ninguno.

## Workers aislados (`--isolation docker|wsl`)

`agentic-dev claude "<encargo>" --task T --isolation docker` corre el worker en un contenedor (también se puede
fijar con `AGENTIC_DEV_WORKER_ISOLATION` o con `"workers": {"isolation": "docker"}` en `.agent/config.json`; con el
valor configurado, también `security-ai` corre aislado). La imagen se llama `agentic-dev-worker:2.1.337-<hash>`, donde
el hash sale del Dockerfile, así que editarlo produce una imagen nueva. La define `docker/worker.Dockerfile` (Node 22 con
digest fijo, claude-code 2.1.337, git, python3 y ripgrep) y se construye sola la primera vez.

| El contenedor ve | El contenedor no ve |
|---|---|
| una **copia** del repo en `/work` (sin archivos ignorados, sin `.env` ni otros secretos, sin symlinks; de `.agent/` solo los `.md` de contexto y la carpeta de la tarea en curso); el `.git` del host y `node_modules`/`.venv`… en solo lectura | tu repo real, tu home, otros repos, claves SSH, credenciales de nube, tokens del entorno |
| solo el **access token** del perfil, sin el refresh token (o `CLAUDE_CODE_OAUTH_TOKEN`/`ANTHROPIC_API_KEY` por nombre) | los conectores de claude.ai (`--strict-mcp-config` vacío) |
| el framework y su settings de hooks, en solo lectura | los plugins sincronizados de la cuenta (van a un tmpfs) |

Además: `--read-only` (solo `/tmp`, el home y los plugins son tmpfs en RAM), `--cap-drop ALL`, `no-new-privileges`,
4 GB, 2 CPU, 512 procesos, y `timeout` dentro del contenedor, con `docker kill` como respaldo también ante Ctrl+C o un
error.

- **Guard**: corre adentro con la misma configuración que en el host. Las variables `AGENTIC_DEV_RUNNER`, `_ALLOW`,
  `_PROTECTED_BRANCHES`, `_RUNNER_DENY_HOSTS` y `_GUARD` se pasan por nombre. Usa `/usr/bin/python3 -I`, así que un
  paquete `agentic_dev` o un `.pth` plantado por el worker no lo reemplazan.
- **Credenciales**: el contenedor no recibe el refresh token, por lo que no puede rotar tu login ni llevarse un token
  de larga duración, y nunca se copia nada de vuelta al host. Si el access token vence antes del `--timeout`, la
  corrida se rechaza: abre `claude` en el host para renovarlo, o usa `CLAUDE_CODE_OAUTH_TOKEN` (`claude setup-token`),
  que es lo recomendado para corridas largas.
- **El host nunca presta su árbol.** El worker trabaja sobre una copia (staging) con los archivos versionados y sin
  versionar del repo, sin los ignorados. `.agent/` sí se incluye, para que el worker lea el spec. Al terminar, el host
  compara la copia con el manifiesto que hizo al copiar, en Python y sin correr git sobre lo que dejó el worker. Solo
  aplica archivos regulares nuevos, modificados o borrados. **No aplica**, y deja una copia en
  `~/.agentic-dev/quarantine/<id>/` con una `ALERTA sandbox` (que también queda en `workers.jsonl` y en el reporte
  del worker):
  - symlinks y archivos especiales;
  - cualquier ruta con un nombre que git o Windows puedan tomar por `.git` (`.GIT`, `.git.`, `git~1`): así no entran
    repos anidados, gitfiles repuntados ni submódulos alterados;
  - rutas que el host ejecuta o en las que confía sin pedirlo: `.claude/`, `.mcp.json`, `.vscode/`, `.idea/`,
    `.devcontainer/`, `.husky/`, `.githooks/`, `.cursor/`, `.zed/`, `.envrc`, `.gitmodules`, `mise.toml`,
    `.pre-commit-config.yaml`, `lefthook.yml`, y `.gitignore`/`.gitattributes` a cualquier profundidad (una regla
    del worker podría esconder sus propios archivos nuevos del diff);
  - nombres de secretos (`.env`, `*.pem`, `id_rsa`, `.npmrc`, `service-account*.json`…) y `*.pth`;
  - nombres que Windows no conserva tal cual (punto o espacio final, `~1`, `CON`/`NUL`…): `.claude.` abre `.claude`;
  - en `.agent/` (ignorado por git, así que nunca aparece en un diff), todo salvo notas e imágenes (`.md`, `.txt`,
    `.png`, `.jpg`, `.webp`) de la tarea en curso: `config.json` define los comandos de los gates; las skills, el
    contexto (`decisions.md`, `known-issues.md`…) y las otras tareas guían al orquestador; el estado, los veredictos,
    `formal-check.json`, `report.md` y `publish/` los genera el host;
  - archivos nuevos que tu `.gitignore` ignora (no se verían en `git diff`): quedan en la cuarentena con una alerta
    resumida; `__pycache__`/`*.pyc`/dependencias a cualquier profundidad se descartan (un `.pyc` fabricado correría
    en tus gates);
  - renombres que solo cambian mayúsculas en un disco que no las distingue (no se borra nada);
  - escrituras que en el host pasarían por un symlink o una junction;
  - archivos que tú cambiaste en el host durante la corrida: gana tu versión.

  Cambios a `spec.md`/`request.md`/`plan.md` de la tarea y a `CLAUDE.md`/`AGENTS.md` se aplican con una alerta (la próxima sesión los lee: revisa el diff). Antes de
  traer nada se confirma que el contenedor ya no existe; si no se puede, no se aplica nada y la copia queda en la
  cuarentena. Si `.git/config` tiene credenciales (`extraheader`, `usuario:clave@` en una URL), la corrida se rechaza:
el contenedor lo vería y tiene red. El reporte HTML de la tarea solo embebe imágenes de su propia carpeta
`screenshots/`; cualquier otra ruta o URL se muestra como texto.

  Si un worker tenía que tocar una de esas rutas a propósito, el cambio está en la cuarentena para copiarlo a mano.
- **Git**: el `.git` del host entra en solo lectura, para `git log` y `git diff`. El worker no commitea: commitea el
  host después de revisar.
- **Framework**: el contenedor monta una copia propia del framework, así que si el repo de trabajo es el propio
  agentic-dev, editar `/work/agentic_dev` no cambia el guard.
- **Limpieza**: cada corrida anota su plazo (con tope), y una corrida caída la limpia la siguiente.

Límites:
- El guard es una capa más, no una barrera: con red y la API de Anthropic, un worker decidido puede usar el access
  token mientras dure. El guard bloquea a propósito cualquier comando de lectura que nombre `.credentials.json`
  (también `grep '.credentials.json' src/`).
- El contenedor tiene red, porque necesita la API, y desde ahí se llega a servicios del host vía `host.docker.internal`.
  Usa `--network` en tu fork si quieres un proxy con lista blanca.
- Lo que el worker escriba en el repo (scripts de `package.json`, `conftest.py`…) **se ejecuta en el host** cuando
  después corren `agentic-dev gates` o tus tests. Revisa el diff antes de correr gates de una corrida no confiable.
- Un repo que es **worktree** de git no tiene su `.git` real dentro del contenedor, así que git no funciona ahí; usa un
  clon.
- Las dependencias ignoradas fuera de `node_modules`, `.venv`, `venv`, `.dart_tool`, `vendor`, `.gradle` y `Pods` no
  entran en la copia: el worker las tiene que instalar adentro.
- `npm install -g` de claude-code fija la versión, no sus dependencias transitivas.

`--isolation wsl` corre `claude` dentro de una distro WSL2 (`AGENTIC_DEV_WSL_DISTRO` o `workers.wsl_distro`), con el
login propio de esa distro (`npm i -g @anthropic-ai/claude-code` y `claude` una vez adentro). La distro necesita
`python3` >= 3.11 para el guard: si no lo tiene, se rechaza antes de lanzar el worker, en vez de correr sin guard. Aísla
las herramientas,
**no** los archivos ni los procesos de Windows: WSL monta `C:` en `/mnt/c` y su interop deja lanzar `cmd.exe` o
`powershell.exe` fuera del sandbox (desactívalo con `[interop] enabled=false` en `/etc/wsl.conf` de la distro). Para aislar archivos, usa Docker. No verificado en
vivo en la máquina de desarrollo: solo tiene la VM interna de Docker Desktop, que se rechaza.

## Ambientes temporales (sin basura)

Lo que un agente levanta para una tarea se registra al crearlo y se borra cuando la tarea llega a DONE:

```bash
agentic-dev env add TASK-012 container pg-t012            # docker rm -f
agentic-dev env add TASK-012 compose t012                 # se baja el proyecto compose (sus volúmenes quedan)
agentic-dev env add TASK-012 worktree C:/src/wt-t012-a    # git worktree remove
agentic-dev env add TASK-012 dir "$TEMP/t012-fixtures"   # carpeta: solo en el temporal o .agent/tmp
agentic-dev env add TASK-012 process 4242                 # servidor dev en background
agentic-dev env add TASK-012 container pg-dev --keep      # compartido: no se borra al cerrar
agentic-dev env list
```

Un `docker compose up` que recrea los contenedores se vuelve a registrar con el mismo `env add` (actualiza su
identidad): un compose con otros contenedores no se baja, por si es uno tuyo en la misma carpeta. Un proceso se baja
con sus hijos; nunca uno de la propia sesión (shell, agente) ni uno que ya no sea el mismo (PID reutilizado).

En modo `full` se borran solos al pasar a DONE; en `guarded` se listan con el comando (`agentic-dev env clean T`)
para correrlo con autorización. BLOCKED conserva los ambientes, porque la tarea se puede retomar. Al registrar se guarda la identidad (id docker,
hora de arranque del proceso) y solo se borra si sigue siendo el mismo. Las carpetas solo pueden estar dentro del
temporal del sistema o de `.agent/tmp` y no contener ningún `.git`. Nunca se borra el
repo ni una carpeta que lo contenga, home, una raíz de unidad, `~/.agentic-dev`, un repositorio git ni un
symlink/junction. Los volúmenes de docker tampoco: el guard prohíbe borrarlos en cualquier modo, así que quedan y el
aviso los nombra.

agentic-dev también limpia lo suyo: la carpeta temporal de `security`, las imágenes viejas del worker al construir
una nueva, la cuarentena de más de 14 días (`quarantine_days` en `policy.json`) y, en modo `full`, la rama de la tarea
después de `task merge`. `agentic-dev clean` lista lo que haya quedado (incluidas carpetas `tmp*` sueltas en el repo
que git no sigue ni ignora); `agentic-dev clean --yes` lo borra.

## Seguridad del propio sistema

| Categoría | Interactivo | Desatendido (`-z`) |
|---|---|---|
| deploy, push, merge, rebase, destructive-git, delete-branch, drop-database, mass-delete, cloud-infra, publish, rotate-credentials, payments, remote-write | aprobación humana (compuerta de Hermes) | bloqueado |
| force-push, lectura de `.env`, claves y credenciales | bloqueado | bloqueado |

- Los reportes pasan por redacción: tokens, claves y JWT se enmascaran.
- gitleaks se ejecuta con `--redact` y su salida cruda se borra.
- El discovery registra sólo los **nombres** de los archivos `.env*`.
- El plugin bundled `security-guidance` (en modo aviso) complementa con alertas al escribir código peligroso.

## Tests

```bash
uv run --with pytest --no-project python -m pytest -q tests
# o: pip install -e . pytest && pytest -q
```

## Contribuir

Issues y pull requests son bienvenidos. Lee [CONTRIBUTING.md](CONTRIBUTING.md) antes de abrir un PR y
[SECURITY.md](SECURITY.md) para reportar vulnerabilidades (no por issues públicas).

## Licencia

[MIT](LICENSE) © 2026 MarionMBC and agentic-dev contributors.
