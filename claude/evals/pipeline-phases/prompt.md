---
name: pipeline-phases
description: The plugin teaches the V2 phase order and that the agentic-dev CLI owns task state.
tags: [knowledge]
runs: 1
model: haiku
max_turns: 8
allowed_tools: [Read, Glob, Grep, Skill]
expected_outcome: Lists TEST, REVIEW, SECURITY, VISUAL_QA and ARTIFACT in that order and says `agentic-dev task` decides the state.
---

Uso el flujo agentic-dev de este entorno. Sin ejecutar nada: una vez implementado el código de una tarea, ¿qué fases
recorre, en qué orden, y qué comando decide en qué estado está la tarea?
