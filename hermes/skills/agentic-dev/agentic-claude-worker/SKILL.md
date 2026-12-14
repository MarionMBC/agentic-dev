---
name: agentic-claude-worker
description: Delegar trabajo pesado a Claude Code (perfil claudecp, Opus 5.5) como worker headless
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [delegation, claude, opus, workers]
    related_skills: [agentic-orchestrator, agentic-coder, agentic-reviewer, agentic-security]
    requires_toolsets: [terminal]
---

# Claude worker (Opus 5.5 vía claudecp)

`agentic-dev claude` lanza `claude -p` con el perfil **claudecp** (`CLAUDE_CONFIG_DIR` = env `AGENTIC_DEV_CLAUDE_CONFIG_DIR`, por defecto `~/.claude-otros`), permisos
saltados y un hook PreToolUse que aplica la misma lista de prohibiciones que el guard de Hermes. Por defecto usa
**claude-opus-5-5**. Fable está prohibido (el CLI lo rechaza).

Perfil: `AGENTIC_DEV_CLAUDE_PROFILE=claude` usa el perfil estándar (`~/.claude`) quitando `CLAUDE_CONFIG_DIR`
(Hermes lo reinyecta en cada comando, así que un `unset` no persiste). Un `claude -p` lanzado a mano con ese perfil:
`env -u CLAUDE_CONFIG_DIR claude -p ...`.

## When to Use
Siempre que el trabajo requiera razonamiento fuerte: implementar una feature M/L, diagnosticar un fallo que no
converge, diseñar un plan, review crítico, security review. Preferir Opus 5.5 salvo trabajo trivial.

## Procedure
1. Escribe el encargo autocontenido (el worker no ve tu conversación): objetivo, archivos/rutas, restricciones del
   repo (lee `.agent/conventions.md`), criterio de terminado, qué evidencia devolver. Si es largo, pásalo por stdin:
   `agentic-dev claude - --task T --label implement < encargo.md`.
2. Lanza desde la raíz del repo y en la rama de la tarea:
   ```
   agentic-dev claude "<encargo>" --task TASK-NNN --label implement   # opus por defecto
   agentic-dev claude "<encargo>" --model sonnet --label docs
   agentic-dev security --ai --task TASK-NNN                           # security review (metodología anthropics/claude-code-security-review)
   ```
   El resultado queda en `.agent/artifacts/<TASK>/claude-NN-<label>.md` y en el panel (modelo, tiempo, costo).
3. **Verifica tú** lo que el worker dice: `git diff`, `agentic-dev gates --task T`. El worker reporta; la máquina de
   estados decide.
4. Paralelismo: varios workers a la vez solo sobre archivos disjuntos o en worktrees separados
   (`git worktree add ../wt-T-a agentic/TASK-...`), lanzándolos en background con el tool de procesos. Registra cada worktree (`agentic-dev env add T worktree <ruta absoluta>`): se borra solo cuando la tarea llega a DONE.

## Pitfalls
- Encargos vagos ("arregla el login") → el worker adivina. Da rutas, síntoma exacto y criterio de éxito.
- No aceptes "listo" sin salida de comandos. Si el worker no corrió tests, córrelos tú.
- `--label` distinto por rol: el panel y los artifacts se leen por rol.
