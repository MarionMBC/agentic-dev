---
name: agentic-research
description: Ataca problemas abiertos de matemática o CS teórica (P vs NP, Riemann, conjeturas) con un pipeline de investigación honesto, multi-agente y verificado
version: 0.1.0
author: agentic-dev
license: MIT
metadata:
  hermes:
    category: agentic-dev
    tags: [research, mathematics, complexity-theory, adversarial-verification, formal-proof]
    related_skills: [agentic-orchestrator, agentic-claude-worker, agentic-self-improve]
    requires_toolsets: [terminal, file, web]
---

# Agentic Research

Pipeline para pedidos del tipo «resuelve P vs NP», «demuestra la hipótesis de Riemann», «ataca la conjetura X».
No hay diff que testear: lo que se verifica son **afirmaciones matemáticas**. El objetivo no es producir algo que
parezca una prueba, sino el mejor intento real más un veredicto honesto que aguante una revisión hostil.

## Cuándo
- Problema abierto o conjetura con literatura (Millennium, Erdős, conjeturas de complejidad, etc.).
- Teorema que se quiere probar o refutar sin saber si es cierto.
- NO para cálculos con respuesta conocida (eso es una tarea de código normal).

## Regla de honestidad (la impone la máquina de estados)
`verdict.md` debe tener una línea `Resultado: <PRUEBA|REFUTACIÓN|OBSTRUCCIÓN|PARCIAL|ABIERTO>`.
- **PRUEBA / REFUTACIÓN**: `task advance` en VERDICT los rechaza si no hay `formal/formal-check.json` válido.
  Solo lo escribe `agentic-dev formal check --task T --project <dir lake> --module <Mod> --theorem <Nombre>`:
  corre `lake build`, rechaza `sorry`/`admit`/`axiom` propios, pide a Lean `#print axioms` (solo se aceptan
  propext, Classical.choice, Quot.sound) y guarda el enunciado y el sha256 de los fuentes. El gate re-hashea: editar
  la prueba o escribir el JSON a mano la invalida. El enunciado impreso se compara contra el oficial en VERIFY.
  Lean: `~/.elan/bin/lake` (instalado con elan); Mathlib vía `lake new <dir> math` + `lake exe cache get`. Un argumento en
  prosa, por convincente que parezca, nunca alcanza para afirmar que un problema famoso quedó resuelto.
- **OBSTRUCCIÓN**: cada ruta choca con una barrera identificada (conocida o nueva) — es el resultado esperado.
- **PARCIAL**: resultado nuevo y verificado, pero más débil que el problema (caso especial, cota, verificación
  computacional ampliada).
- **ABIERTO**: no hubo progreso verificable.
Prohibido: llamar «prueba» a una heurística, esconder un hueco tras «es fácil ver que», declarar éxito en el chat
con un veredicto distinto al de `verdict.md`.

## Procedimiento
Repo de trabajo: un repo git propio por problema (p. ej. `~/research/<problema>`), `agentic-dev init --force` si
no tiene manifiesto. Luego:

```
agentic-dev task new "<problema>" --research --request "<pedido textual>" --no-youtrack
agentic-dev task advance T            # DISCOVER -> SURVEY
```

| Estado | Quién | Salida (advance la exige) |
|---|---|---|
| SURVEY | 1 agente con web | `survey.md`: enunciado exacto, estado actual (con fecha), mejores resultados, barreras conocidas, TODO citado (arXiv/DOI/URL). Nada de memoria sin fuente |
| ROUTES | tú | `routes.md`: 3–8 rutas; por ruta: idea, qué barrera conocida debe evitar y **por qué podría evitarla**, criterio de éxito parcial. Ruta que no explica cómo esquiva su barrera se descarta aquí |
| ATTACK | 1 agente Opus por ruta, en paralelo | `attack-<ruta>.md`: intento real con lemas numerados, cada uno marcado DEMOSTRADO / CITADO (fuente) / CONJETURA / HUECO; dónde se rompe y por qué |
| VERIFY | agentes verificadores **con contexto limpio**, que no vieron el razonamiento del atacante, solo `attack-*.md` | `verify.md`: por ruta, cada lema DEMOSTRADO revisado; contraejemplos; ¿choca con relativización/naturalidad/algebrización u otra barrera? Si un atacante afirma más de lo que demostró → `task fail T --reason ...` y el atacante corrige (FIX → retest) |
| COMPUTE | 1 agente | `compute.md` + scripts en `compute/` reproducibles (comando, semilla, salida). Lo que haya que calcular para apoyar o tumbar una ruta. Omitible con `task skip T COMPUTE --reason` |
| VERDICT | tú | `verdict.md` con `Resultado:` + resumen por ruta + qué es nuevo (si algo) + qué haría falta para avanzar |
| ARTIFACT | tú | `agentic-dev artifact build T` → publicar `publish/index.html` → `artifact published` |

Notas de estado: en research `task fail` vale en VERIFY y COMPUTE; los límites de intentos son los mismos.

## Delegación (Claude Code: tool `Agent`, model opus)
- Atacantes: brief con enunciado exacto, `survey.md`, su ruta de `routes.md`, la regla de marcar cada lema y la
  ruta absoluta del `attack-<ruta>.md` a escribir. Pedirles explícitamente: «si no encuentras prueba, documenta la
  obstrucción con precisión; un fracaso bien documentado vale más que una prueba falsa».
- Verificadores: otro agente, brief **sin** las conclusiones del orquestador; solo el archivo y la instrucción de
  buscar el error. Hostiles por diseño.
- Presupuesto: ≤ 10 agentes por ronda salvo que el usuario pida más. Una segunda ronda solo para rutas que
  VERIFY dejó con progreso parcial real.
- Engram: `mem_search` del problema antes de SURVEY (puede haber rondas previas) y `mem_save` de cada obstrucción.

## Pitfalls

- Al formalizar, pasa al agente el enunciado LITERAL de la fuente (no una paráfrasis) y exígele que compare el enunciado Lean contra ese texto en `formal.md`; una paráfrasis puede ser falsa (pasó con L9': "no constante" vs "no idénticamente 0").
- `formal check` de un lema auxiliar NO es prueba del problema: el reporte muestra el teorema y su enunciado; el veredicto resolutivo exige que VERIFY confirme que ese enunciado es el oficial.
- Verificación en paralelo por ruta durante ATTACK está bien, pero registra los FAIL de ronda 1 en `verify.md` consolidado (la máquina de estados no los ve).
- Esperar sobreventa: en P vs NP ronda 2, 3 de 4 ataques dieron FAIL en VERIFY ronda 1 (barrera trivial, lema que solo vale para rango exacto, cita leída sin chequear su prueba). Presupuestar siempre una ronda 2 de VERIFY sobre el archivo corregido, y pedir al verificador que lea la prueba de los teoremas CITADOS clave, no solo su enunciado (así apareció un hueco en Chen 1805.10698).
- Rondas previas: la hipótesis de Riemann (sep-2026) terminó en OBSTRUCCIÓN con 6/8 rutas convergiendo a la
  positividad de Weil. Antes de repetir rutas, leer memorias y artifacts anteriores.
- Formalizar en Lean el enunciado incorrecto (p. ej. P ≠ NP para un modelo de cómputo trivial) produce un
  `lake build` verde que no prueba nada: el enunciado formal se compara contra el oficial en VERIFY.
- Los subagentes tienden a «confirmar» la hipótesis del brief: los verificadores no reciben la hipótesis.
- Prompt de todo agente que corre cómputo: prohibido matar procesos por nombre (`taskkill /IM python.exe`, `pkill python`). Usar `timeout` o matar solo el PID propio. Un agente de TASK-003 mató ~27 procesos Python ajenos (agentes y servidores MCP).
