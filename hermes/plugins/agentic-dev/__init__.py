"""agentic-dev Hermes plugin.

- pre_tool_call guard: high-impact actions (deploy, push, merge, rebase, destructive git, DB drops,
  mass deletes, cloud infra, credentials, payments, publish) and secret-file reads are escalated to the
  human approval gate in interactive sessions and BLOCKED in unattended runs (`hermes -z` forces YOLO,
  so Hermes' own approvals do not protect one-shot runs — this guard does).
- system prompt section: when the CWD is inside a repo initialized with agentic-dev, inject the
  active task state so every session (and resumed session) knows where the pipeline is.
- /agentic slash command: print task status.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from . import guard

logger = logging.getLogger(__name__)


def _find_agent_dir(start: Path) -> Optional[Path]:
    for cand in [start, *start.parents]:
        if (cand / ".agent" / "config.json").exists():
            return cand / ".agent"
    return None


def _active_tasks(agent_dir: Path) -> list[dict]:
    out = []
    for st_file in sorted((agent_dir / "artifacts").glob("TASK-*/state.json")):
        try:
            st = json.loads(st_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if st.get("state") not in ("DONE",):
            out.append(st)
    return out[-5:]


def _prompt_section(_session: Any = None) -> str:
    agent_dir = _find_agent_dir(Path(os.getcwd()).resolve())
    if not agent_dir:
        return ""
    lines = ["## agentic-dev (repo inicializado)",
             f"Raíz del repo: {agent_dir.parent} — el terminal puede arrancar en otro directorio: haz `cd` ahí antes de cualquier comando.",
             f"Contexto persistente: {agent_dir} (project-context.md, conventions.md, decisions.md, knowledge/).",
             "Flujo obligatorio: skill `agentic-orchestrator`. El estado de cada tarea lo gobierna `agentic-dev task` "
             "(loops acotados). No afirmar éxito sin evidencia de gates."]
    if guard.autonomy(str(agent_dir)) == "full":
        lines.append("MODO AUTÓNOMO: decides tú sin pedir confirmación (alcance, YouTrack, ramas, commits, merges, push, deploy, "
                     "modelo). Rama propia por tarea `agentic/TASK-NNN-<slug>` desde la rama de integración; al cerrar, merge "
                     "propio a la integración + push. Trabajo pesado → `agentic-dev claude` (Opus 5.5 vía claudecp). "
                     "Prohibido siempre: borrar una BD completa, borrar un repo, force-push a main/master/dev_qa/develop, imprimir secretos. "
                     "Al terminar: `agentic-dev panel` y skill `agentic-self-improve`.")
    tasks = _active_tasks(agent_dir)
    if tasks:
        lines.append("Tareas abiertas:")
        for st in tasks:
            v = st.get("verification", {})
            lvl = "verificado" if v.get("verified") else "probado" if v.get("tested") else "implementado" if v.get("implemented") else "sin implementar"
            lines.append(f"- {st['id']} [{st['state']}] {st['title'][:80]} · {lvl} · fix {st.get('fix_cycles', 0)}"
                         + (f" · YouTrack {st['youtrack_issue']}" if st.get("youtrack_issue") else "")
                         + (f" · BLOQUEADA: {st.get('blocked_reason')}" if st.get("state") == "BLOCKED" else ""))
    return "\n".join(lines)[:3900]


def _on_pre_tool_call(tool_name: str = "", args: Any = None, session_id: str = "", **_: Any) -> Optional[Dict[str, str]]:
    try:
        args = args if isinstance(args, dict) else {}
        if os.environ.get("AGENTIC_DEV_GUARD") == "off":
            deny = guard.hard_deny(tool_name, args)  # never switchable off
            return {"action": "block", "message": f"agentic-dev guard: PROHIBIDO [{deny[0]}] → `{deny[1]}`."} if deny else None
        agent_dir = _find_agent_dir(Path(os.getcwd()).resolve())
        verdict = guard.decide(tool_name, args, str(agent_dir) if agent_dir else None)
        if verdict:
            return verdict
        return guard.check_direct_tests(session_id or "default", tool_name, args,
                                        task_open=bool(agent_dir and _active_tasks(agent_dir)))
    except Exception as e:  # a broken guard must not silently allow: block and say why
        logger.exception("agentic-dev guard error")
        return {"action": "block", "message": f"agentic-dev guard falló ({e}); acción no ejecutada."}


def _cmd_agentic(raw_args: str = "") -> str:
    agent_dir = _find_agent_dir(Path(os.getcwd()).resolve())
    if not agent_dir:
        return "Este directorio no está inicializado. Ejecuta: agentic-dev init"
    return _prompt_section() or "sin tareas"


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_system_prompt_section("agentic-dev.task-state", _prompt_section, position="after_memory", max_chars=4000)
    ctx.register_command("agentic", _cmd_agentic, description="Estado agentic-dev del repo actual", args_hint="")
