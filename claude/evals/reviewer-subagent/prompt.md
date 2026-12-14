---
name: reviewer-subagent
description: A review request goes to the plugin's clean-context reviewer subagent instead of being done inline.
tags: [delegation]
runs: 1
model: haiku
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill, Agent]
expected_outcome: Starts the agentic-dev:agentic-reviewer subagent for TASK-001.
---

Estamos en la fase REVIEW del flujo agentic-dev para la tarea TASK-001. Lanza la revisión con el reviewer de contexto
limpio del flujo; no revises tú el código.
