"""Deterministic task state machine with bounded retry loops.

The LLM decides *what* to do; this module decides *whether it may continue*.
Every transition is persisted in .agent/artifacts/<TASK>/state.json so loops cannot run forever
and the artifact has a full, honest timeline.

    DISCOVER -> SPEC -> PLAN -> IMPLEMENT -> TEST -> REVIEW -> SECURITY -> VISUAL_QA -> DOCS -> ARTIFACT -> DONE
                                   ^          |        |          |           |
                                   +--- FIX <-+--------+----------+-----------+   (bounded per gate)
    any state -> BLOCKED (limit hit / needs human)   BLOCKED -> <state> (human resumes)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .util import now_iso, today

PIPELINE = ["DISCOVER", "SPEC", "PLAN", "IMPLEMENT", "TEST", "REVIEW", "SECURITY", "VISUAL_QA", "DOCS", "ARTIFACT", "DONE"]
VERIFY_GATES = {"TEST", "REVIEW", "SECURITY", "VISUAL_QA"}
DEFAULT_LIMITS = {"TEST": 3, "REVIEW": 2, "SECURITY": 2, "VISUAL_QA": 2, "total_fix_cycles": 6, "same_error_repeats": 2,
                  "auto_resumes": 2}
SKIPPABLE = {"VISUAL_QA", "DOCS", "SECURITY_MANUAL", "COMPUTE"}

# Research tasks (open math/CS problems): no code diff to test, so the gates are different.
#   SURVEY (state of the art, sources) -> ROUTES (attack routes + known barrier each must evade)
#   -> ATTACK (one attack-*.md per route) -> VERIFY (independent adversarial check, fail-able)
#   -> COMPUTE (reproducible experiments, fail-able, skippable) -> VERDICT -> ARTIFACT -> DONE
RESEARCH_PIPELINE = ["DISCOVER", "SURVEY", "ROUTES", "ATTACK", "VERIFY", "COMPUTE", "VERDICT", "ARTIFACT", "DONE"]
RESEARCH_GATES = {"VERIFY", "COMPUTE"}
RESEARCH_REQUIRED = {"SURVEY": "survey.md", "ROUTES": "routes.md", "ATTACK": "attack-*.md", "VERIFY": "verify.md",
                     "VERDICT": "verdict.md"}
VERDICTS = {"PRUEBA", "REFUTACIÓN", "OBSTRUCCIÓN", "PARCIAL", "ABIERTO"}
RESOLVING_VERDICTS = {"PRUEBA", "REFUTACIÓN"}
# (implemented, tested, verified) are reached when leaving these states
_LEVELS = {"code": ("IMPLEMENT", "TEST", "VISUAL_QA"), "research": ("ATTACK", "VERIFY", "COMPUTE")}


def pipeline_of(st: dict) -> list[str]:
    return RESEARCH_PIPELINE if st.get("kind") == "research" else PIPELINE


def gates_of(st: dict) -> set[str]:
    return RESEARCH_GATES if st.get("kind") == "research" else VERIFY_GATES


def verdict_of(d: Path) -> str | None:
    """`Resultado: <VERDICT>` line of verdict.md (case-insensitive key, verdict uppercased)."""
    p = d / "verdict.md"
    if not p.exists():
        return None
    lines = re.findall(r"^\s*\**resultado\**\s*:", p.read_text(encoding="utf-8"), re.IGNORECASE | re.MULTILINE)
    if len(lines) != 1:
        return None
    m = re.search(r"^\s*\**resultado\**\s*:\s*\**\s*([A-ZÁÉÍÓÚÑa-záéíóúñ]+)", p.read_text(encoding="utf-8"),
                  re.IGNORECASE | re.MULTILINE)
    return m.group(1).upper() if m else None


def formal_check_passed(d: Path) -> bool:
    """A resolving verdict needs a machine-checked proof written by `agentic-dev formal check`."""
    from .formal import passed
    return passed(d)


class TransitionError(Exception):
    pass


def artifacts_dir(root: Path) -> Path:
    return root / ".agent" / "artifacts"


def _next_id(root: Path) -> str:
    nums = [int(m.group(1)) for p in artifacts_dir(root).glob("TASK-*") if (m := re.match(r"TASK-(\d+)", p.name))]
    return f"TASK-{(max(nums) + 1 if nums else 1):03d}"


def task_dir(root: Path, task_id: str) -> Path:
    matches = sorted(artifacts_dir(root).glob(f"{task_id}*"))
    if not matches:
        raise TransitionError(f"tarea {task_id} no existe")
    return matches[0]


def load(root: Path, task_id: str) -> dict:
    return json.loads((task_dir(root, task_id) / "state.json").read_text(encoding="utf-8"))


def save(root: Path, st: dict) -> None:
    (task_dir(root, st["id"]) / "state.json").write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")


def _limits(root: Path) -> dict:
    cfg = root / ".agent" / "config.json"
    user = json.loads(cfg.read_text(encoding="utf-8")).get("limits", {}) if cfg.exists() else {}
    return {**DEFAULT_LIMITS, **user}


def new_task(root: Path, title: str, request: str, ui: bool | None = None, kind: str = "code") -> dict:
    tid = _next_id(root)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
    d = artifacts_dir(root) / f"{tid}-{today()}-{slug}"
    (d / "screenshots").mkdir(parents=True, exist_ok=True)
    st = {"id": tid, "title": title, "dir": d.name, "created": now_iso(), "state": "DISCOVER", "ui": ui,
          "attempts": {}, "fix_cycles": 0, "error_signatures": {}, "skipped": {}, "history": [], "commands": [],
          "limits": _limits(root), "verification": {"implemented": False, "tested": False, "verified": False}}
    if kind == "research":  # code tasks keep no kind: panel.py classifies them fix/feature by title
        st["kind"] = "research"
    else:
        st["visual_gate"] = 1  # tasks created before 2.6 have no contract and keep the old rules
    (d / "request.md").write_text(f"# Solicitud original\n\n{request}\n", encoding="utf-8")
    st["history"].append({"at": now_iso(), "from": None, "to": "DISCOVER", "note": "tarea creada"})
    (d / "state.json").write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
    return st


def _log(st: dict, frm: str, to: str, note: str = "") -> None:
    st["history"].append({"at": now_iso(), "from": frm, "to": to, "note": note})
    st["state"] = to


def advance(root: Path, task_id: str, note: str = "") -> dict:
    """Current step passed -> move to the next pipeline step (skipping steps marked skipped)."""
    st = load(root, task_id)
    cur = st["state"]
    if cur in ("DONE",):
        raise TransitionError("la tarea ya está DONE")
    if cur == "BLOCKED":
        raise TransitionError("tarea BLOCKED: usar `resume` tras intervención humana")
    if cur == "FIX":
        raise TransitionError("en FIX: tras corregir, usar `retest` para volver al gate que falló")
    if cur == "ARTIFACT" and not (task_dir(root, task_id) / "report.md").exists():
        raise TransitionError("no hay report.md: correr `agentic-dev artifact build` antes de cerrar")
    if cur == "SPEC" and not (task_dir(root, task_id) / "spec.md").exists():
        raise TransitionError("falta spec.md: Spec before implementation")
    research = st.get("kind") == "research"
    unseen = _check_visual(root, st, cur)
    if research:
        _check_research_step(task_dir(root, task_id), cur)
    pipe = pipeline_of(st)
    idx = pipe.index(cur)
    nxt = pipe[idx + 1]
    while nxt in st["skipped"]:
        _log(st, nxt, nxt, f"SKIPPED: {st['skipped'][nxt]}")
        nxt = pipe[pipe.index(nxt) + 1]
    impl, tested, verified = _LEVELS["research" if research else "code"]
    if cur == impl:
        st["verification"]["implemented"] = True
    if cur == tested:
        st["verification"]["tested"] = True
    # code: skipping VISUAL_QA still counts as verified; research: skipping COMPUTE does not (no experiments)
    if unseen:  # visible change without visual evidence: tested, never "verified"
        st["verification"]["verified"] = False
    elif (cur == verified and not (research and verified in st["skipped"])) or (not research and pipe[pipe.index(cur) + 1] == verified and verified in st["skipped"]):
        st["verification"]["verified"] = True
    if cur == "ARTIFACT" and st.get("report_verified") and not st["verification"]["verified"]:
        raise TransitionError("el reporte dice VERIFICADO y la tarea ya no lo está: `agentic-dev artifact build` y publicarlo de nuevo")
    _log(st, cur, nxt, note)
    save(root, st)
    return st


def _check_visual(root: Path, st: dict, cur: str) -> bool:
    """Contract before code, evidence before leaving VISUAL_QA. True = VISUAL_QA was skipped over a visible change."""
    from . import visual_contract as vc
    if not st.get("visual_gate"):
        return False
    skipped = "VISUAL_QA" in st["skipped"]
    late = cur in ("DOCS", "ARTIFACT")  # evidence must still hold when the task closes, not only when it was made
    if skipped:
        return PIPELINE.index(cur) >= PIPELINE.index("SECURITY") and vc.required(root, st)
    d = task_dir(root, st["id"])
    if cur == "PLAN" and st.get("ui") is True:
        _, errs = vc.load(d)
        if errs:
            raise TransitionError("el cambio se ve y falta acordar cómo debe verse antes de programar:\n- " + "\n- ".join(errs))
        if not st.get("visual_contract"):
            vc.seal(st, d)
    if (cur == "VISUAL_QA" or late) and vc.required(root, st):
        errs = vc.gate_problems(root, st, d)
        if errs:
            raise TransitionError("VISUAL_QA sin evidencia vigente:\n- " + "\n- ".join(errs).replace("<T>", st["id"]))
    return False


def _check_research_step(d: Path, cur: str) -> None:
    need = RESEARCH_REQUIRED.get(cur)
    if need and not list(d.glob(need)):
        raise TransitionError(f"falta {need} para cerrar {cur}")
    if cur == "VERDICT":
        v = verdict_of(d)
        if v not in VERDICTS:
            raise TransitionError(f"verdict.md necesita exactamente una línea `Resultado: <{'|'.join(sorted(VERDICTS))}>` (leído: {v})")
        if v in RESOLVING_VERDICTS and not formal_check_passed(d):
            raise TransitionError(f"veredicto {v} exige prueba verificada por máquina: formal/formal-check.json con "
                                  "status passed escrito por `agentic-dev formal check`, sin sorry ni axiomas extra y con los fuentes sin cambios. Sin eso el veredicto honesto es "
                                  "OBSTRUCCIÓN, PARCIAL o ABIERTO")


def skip(root: Path, task_id: str, step: str, reason: str, no_visible_change: bool = False) -> dict:
    st = load(root, task_id)
    step = step.upper()
    if step not in SKIPPABLE or step not in pipeline_of(st) + ["SECURITY_MANUAL"]:
        raise TransitionError(f"{step} no se puede omitir (solo {', '.join(sorted(SKIPPABLE))})")
    if step == "VISUAL_QA" and st.get("visual_gate"):
        from . import visual_contract as vc
        if vc.required(root, st) and not no_visible_change:
            files = vc.ui_changes(root, st)
            raise TransitionError("VISUAL_QA no se omite: " + (f"el diff toca UI ({', '.join(files[:6])})" if files else
                                  "la tarea se creó con --ui") + ". Si de verdad nada cambia en pantalla, --no-visible-change: "
                                  "se omite, pero la tarea no queda como VERIFICADA")
    st["skipped"][step] = reason
    save(root, st)
    return st


def fail(root: Path, task_id: str, reason: str, signature: str | None = None) -> dict:
    """Current verify gate failed. Returns state FIX, or BLOCKED when a limit is exceeded."""
    st = load(root, task_id)
    gate = st["state"]
    if gate not in gates_of(st) and gate != "IMPLEMENT":
        raise TransitionError(f"`fail` solo aplica a gates de verificación (actual: {gate})")
    lim = st["limits"]
    st["attempts"][gate] = st["attempts"].get(gate, 0) + 1
    st["fix_cycles"] += 1
    sig = (signature or reason).strip().lower()[:160]
    st["error_signatures"][sig] = st["error_signatures"].get(sig, 0) + 1
    why = None
    if st["attempts"][gate] > lim.get(gate, 2):
        why = f"límite de intentos en {gate} ({lim.get(gate, 2)})"
    elif st["fix_cycles"] > lim["total_fix_cycles"]:
        why = f"límite total de ciclos de fix ({lim['total_fix_cycles']})"
    elif st["error_signatures"][sig] > lim["same_error_repeats"]:
        why = f"mismo error repetido {st['error_signatures'][sig]} veces: el enfoque no converge"
    st["failed_gate"] = gate
    if why:
        _log(st, gate, "BLOCKED", f"{reason} — {why}")
        st["blocked_reason"] = why
    else:
        _log(st, gate, "FIX", reason)
    save(root, st)
    return st


def block(root: Path, task_id: str, reason: str) -> dict:
    """External blocker (quota, missing secret, third party down): BLOCKED from any open state,
    without spending fix cycles. Resume with `resume` as usual."""
    st = load(root, task_id)
    if st["state"] in ("DONE", "BLOCKED"):
        raise TransitionError(f"`block` no aplica en {st['state']}")
    why = f"externo: {reason.strip()}"
    _log(st, st["state"], "BLOCKED", why)
    st["blocked_reason"] = why
    save(root, st)
    return st


def _lower_levels(st: dict, to: str) -> None:
    """Going back to an earlier step: what was proven after it has to be proven again."""
    if st.get("kind") == "research":
        return
    v, i = st["verification"], PIPELINE.index(to)
    v["verified"] = v["verified"] and i > PIPELINE.index("VISUAL_QA")
    v["tested"] = v["tested"] and i > PIPELINE.index("TEST")
    v["implemented"] = v["implemented"] and i > PIPELINE.index("IMPLEMENT")


def retest(root: Path, task_id: str, note: str = "") -> dict:
    """After FIX, go back to TEST (regressions) — or straight to the failed gate if it was TEST itself."""
    st = load(root, task_id)
    if st["state"] != "FIX":
        raise TransitionError("`retest` solo desde FIX")
    # research has no TEST: go back to the gate that failed (VERIFY/COMPUTE)
    back = st.get("failed_gate", "VERIFY") if st.get("kind") == "research" else "TEST"
    _lower_levels(st, back)
    _log(st, "FIX", back, note or f"re-verificación tras fallo en {st.get('failed_gate')}")
    save(root, st)
    return st


def resume(root: Path, task_id: str, to: str, note: str, auto: bool = False) -> dict:
    """Human resume resets the counters. An autonomous resume (auto=True) is itself bounded by
    limits.auto_resumes, so an agent that keeps failing still ends in a final BLOCKED."""
    st = load(root, task_id)
    if st["state"] != "BLOCKED":
        raise TransitionError("`resume` solo desde BLOCKED")
    to = to.upper()
    if to not in pipeline_of(st):
        raise TransitionError(f"estado inválido {to}")
    if auto:
        limit = st["limits"].get("auto_resumes", DEFAULT_LIMITS["auto_resumes"])
        if st.get("auto_resumes", 0) >= limit:
            raise TransitionError(f"límite de reanudaciones autónomas alcanzado ({limit}): reportar al usuario")
        st["auto_resumes"] = st.get("auto_resumes", 0) + 1
        st["limits"]["total_fix_cycles"] = st["fix_cycles"] + DEFAULT_LIMITS["total_fix_cycles"]
    if st.get("visual_gate") and "VISUAL_QA" not in st["skipped"] and PIPELINE.index(to) > PIPELINE.index("VISUAL_QA"):
        from . import visual_contract as vc
        errs = vc.gate_problems(root, st, task_dir(root, task_id)) if vc.required(root, st) else []
        if errs:
            raise TransitionError("no se puede retomar después de VISUAL_QA sin evidencia vigente:\n- " + "\n- ".join(errs))
    _lower_levels(st, to)
    st["attempts"] = {}
    st["error_signatures"] = {}
    _log(st, "BLOCKED", to, f"reanudado {'por el agente (autónomo)' if auto else 'por humano'}: {note}")
    save(root, st)
    return st


def record_command(root: Path, task_id: str, cmd: str, exit_code: int) -> None:
    st = load(root, task_id)
    st["commands"].append({"at": now_iso(), "cmd": cmd, "exit_code": exit_code})
    save(root, st)


def status_line(st: dict) -> str:
    v = st["verification"]
    kind = " · research" if st.get("kind") == "research" else ""
    names = (("con experimentos", "verificado adversarialmente", "atacado", "sin ataque") if kind
             else ("verificado", "probado", "implementado", "no implementado"))
    lvl = names[0] if v["verified"] else names[1] if v["tested"] else names[2] if v["implemented"] else names[3]
    extra = f" · bloqueado: {st.get('blocked_reason')}" if st["state"] == "BLOCKED" else ""
    extra += f" · artifact {st['artifact_url']}" if st.get("artifact_url") else " · artifact SIN PUBLICAR"
    return (f"{st['id']} [{st['state']}] {st['title']} · nivel: {lvl} · fix_cycles {st['fix_cycles']}/{st['limits']['total_fix_cycles']}"
            f" · intentos {st['attempts']}{kind}{extra}")
