"""agentic-dev CLI — deterministic backbone of the agentic coding framework on top of Hermes."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__
import re

from . import (artifacts, claude_worker, cleanup, gates, isolation, knowledge, panel, quality, scaffold, security, skills_select,
               taskstate, visual, visual_contract, youtrack)
from .discover import discover
from .dockerize import plan_docker
from .hermes_setup import doctor, install_global, set_autonomy, trust_project
from .util import find_root, now_iso, safe_write

GLOBAL_KNOWLEDGE = Path.home() / ".agentic-dev" / "knowledge"


def _p(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False) if not isinstance(obj, str) else obj)


def _root(args) -> Path:
    return Path(args.path).resolve() if getattr(args, "path", None) else find_root()


PROJECT_MARKERS = ("package.json", "pyproject.toml", "requirements.txt", "pom.xml", "build.gradle", "build.gradle.kts",
                   "go.mod", "Cargo.toml", "pubspec.yaml", "composer.json", "Gemfile")


def _not_a_project(root: Path) -> str | None:
    """Refuse to scaffold into places that are clearly not a project (home dir, drive root, random folder)."""
    home = Path.home().resolve()
    if root == home or root == Path(root.anchor) or root in home.parents:
        return f"{root} es el home o una raíz de disco"
    has_git = (root / ".git").exists()
    has_manifest = any((root / m).exists() for m in PROJECT_MARKERS) or any(root.glob("*.sln")) or any(root.glob("*.csproj"))
    if not has_git and not has_manifest:
        return f"{root} no tiene .git ni manifiesto de proyecto"
    return None


def cmd_init(a) -> int:
    root = _root(a)
    why = _not_a_project(root)
    if why and not a.force:
        print(f"✗ init rechazado: {why}. Ejecuta dentro del repo (o usa --force si es intencional).")
        return 6
    print(f"▶ discovery: {root}")
    disc = discover(root)
    plan = skills_select.plan(disc)
    res = scaffold.scaffold(root, disc, plan, agents_md=not a.no_agents_md)
    print(f"  stack: {', '.join(sum(disc['stack'].values(), [])) or 'n/d'}")
    print(f"  lenguajes: {', '.join(disc['languages']) or 'n/d'} · app: {', '.join(disc['app_kind'])}")
    print(f"  comandos: {', '.join(disc['commands']) or 'ninguno detectado'}")
    print(f"  creados: {len(res['created'])} archivos en .agent/ · contexto Hermes: {res['agents_md']}")
    d = plan_docker(root, disc, propose_app=a.propose_docker)
    for act in d["actions"]:
        print(f"  docker: {act}")
    print(f"  skills builtin a usar: {', '.join(sorted({u['skill'] for u in plan['use']}))}")
    missing = [c for c in plan["install_candidates"] if not c["installed"]]
    if missing:
        print("  skills candidatas del hub (no instaladas):")
        for c in missing:
            print(f"    - {c['skill']}  ← {c['reason']}")
        if a.install_skills:
            for c in missing:
                r = subprocess.run(["hermes", "skills", "install", c["skill"]], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=300)
                print(f"    install {c['skill']}: {'ok' if r.returncode == 0 else (r.stdout + r.stderr).strip()[-200:]}")
        else:
            print("    (instalar con `agentic-dev init --install-skills` tras revisarlas con `hermes skills inspect`)")
    print(f"  trust .agents/skills: {trust_project(root)}")
    if a.security_baseline:
        print("▶ security baseline")
        sec = security.run_security(root, exclude=security.validate_exclude((gates.load_config(root).get("security") or {}).get("exclude")))
        (root / ".agent" / "reports" / "security-baseline.md").write_text(security.security_markdown(sec), encoding="utf-8")
        print(f"  estado: {sec['status']} · {sec['counts']} · no ejecutados: {sec['not_run'] or '-'}")
    print("✓ listo. Siguiente: `hermes -s agentic-orchestrator` en el repo, o `agentic-dev run \"<pedido>\"`.")
    return 0


def cmd_discover(a) -> int:
    d = discover(_root(a))
    _p(d if a.json else __import__("agentic_dev.discover", fromlist=["summarize"]).summarize(d))
    return 0


def cmd_status(a) -> int:
    root = find_root()
    if not (root / ".agent" / "config.json").exists():
        print(f"no inicializado ({root}). Ejecuta: agentic-dev init")
        return 1
    print(f"repo: {root}")
    tasks = sorted((root / ".agent" / "artifacts").glob("TASK-*/state.json"))
    if not tasks:
        print("sin tareas")
    for t in tasks:
        st = json.loads(t.read_text(encoding="utf-8"))
        print("  " + taskstate.status_line(st))
    return 0


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).stdout.strip()


def _yt_events(root: Path, st: dict, prev: str | None) -> None:
    """Mirror meaningful transitions to the linked YouTrack issue (no-op when not linked)."""
    if not st.get("youtrack_issue"):
        return
    cur, td = st["state"], taskstate.task_dir(root, st["id"])
    msgs = []
    if prev == "SPEC" and cur == "PLAN" and (td / "spec.md").exists():
        spec = (td / "spec.md").read_text(encoding="utf-8")
        msgs.append(youtrack.push(root, st, "comment", text=f"[{st['id']}] Spec lista.\n\n{spec[:3500]}"))
    elif prev == "IMPLEMENT" and cur == "TEST":
        files = _git(root, "status", "--porcelain")
        msgs.append(youtrack.push(root, st, "comment", text=f"[{st['id']}] Implementado (sin probar todavía).\n```\n{files[:2000]}\n```"))
    elif cur == "FIX":
        last = st["history"][-1]
        msgs.append(youtrack.push(root, st, "comment", text=f"[{st['id']}] Falló {st.get('failed_gate')} "
                                  f"(ciclo {st['fix_cycles']}/{st['limits']['total_fix_cycles']}): {last['note']}"))
    elif cur == "BLOCKED":
        msgs.append(youtrack.push(root, st, "comment", text=f"[{st['id']}] ⛔ BLOQUEADA: {st.get('blocked_reason')}. "
                                  f"Último fallo: {st['history'][-1]['note']}. Requiere decisión humana."))
    elif prev == "ARTIFACT" and cur == "DONE":
        gates_p = td / "gates.json"
        g = json.loads(gates_p.read_text(encoding="utf-8")) if gates_p.exists() else None
        gl = ", ".join(f"{k}:{v['status']}" for k, v in g["gates"].items()) if g else "NO ejecutados"
        sec_p = td / "security.json"
        sec = json.loads(sec_p.read_text(encoding="utf-8"))["status"] if sec_p.exists() else "NO ejecutado"
        v = st["verification"]
        lvl = "VERIFICADO" if v["verified"] else "PROBADO" if v["tested"] else "IMPLEMENTADO"
        dirty = bool(_git(root, "status", "--porcelain"))
        text = (f"[{st['id']}] Terminado por agentic-dev — pendiente de validación humana.\n"
                f"- Nivel de evidencia: {lvl}\n- Gates: {gl}\n- Seguridad: {sec}\n"
                f"- Rama: {_git(root, 'rev-parse', '--abbrev-ref', 'HEAD')} · HEAD {_git(root, 'rev-parse', '--short', 'HEAD')}"
                f"{' + cambios SIN COMMIT' if dirty else ''}\n"
                f"- Despliegue: NINGUNO. El cambio no surte efecto en producción hasta commit + build + deploy.\n"
                f"- Punto de rollback: {st.get('git_base') or 'n/d'} (base de la tarea)\n"
                f"- Artifact: .agent/artifacts/{st['dir']}/report.md")
        msgs.append(youtrack.push(root, st, "state", milestone="verify", comment=text))
    taskstate.save(root, st)
    for m in filter(None, msgs):
        print(m)


def _autonomy(root: Path | None = None) -> str:
    agent_dir = root / ".agent" if root and (root / ".agent").is_dir() else None
    return claude_worker._load_guard().autonomy(str(agent_dir) if agent_dir else None)


def _auto_pick_issue(root: Path, title: str, rel: list[dict]) -> str | None:
    """Full autonomy: reuse an open issue only when it is clearly the same task (title similarity)."""
    if _autonomy(root) != "full":
        return None
    import difflib
    best, score = None, 0.0
    for r in rel:
        if str(r.get("state", "")).lower() in ("done", "duplicate"):
            continue
        s = difflib.SequenceMatcher(None, title.lower(), str(r.get("summary", "")).lower()).ratio()
        if s > score:
            best, score = r["id"], s
    return best if score >= 0.72 else None


def _integration_branch(root: Path) -> str:
    cfg = gates.load_config(root)
    if cfg.get("integration_branch"):
        return cfg["integration_branch"]
    for b in ("dev_qa", "develop", "main", "master"):
        if _git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{b}") or \
           _git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}"):
            return b
    return _git(root, "rev-parse", "--abbrev-ref", "HEAD")


def _task_git_base(root: Path) -> str:
    """Base de la tarea para el diff de seguridad y el rollback.

    El HEAD local puede estar atrasado respecto de origin/<integración> (checkout con
    cambios ajenos que no se puede actualizar). Usarlo como base hacía que el diff de
    `security` contara cientos de archivos de trabajo ajeno como "nuevos" (TASK-033,
    repo web 2026-11-02). Si HEAD es ancestro de origin/<integración> y está
    detrás, la base es la punta de origin."""
    head = _git(root, "rev-parse", "--short", "HEAD")
    integ = _integration_branch(root)
    remote = _git(root, "rev-parse", "--verify", "--quiet", "--short", f"refs/remotes/origin/{integ}")
    if head and remote and head != remote:
        code, _ = _gitc(root, "merge-base", "--is-ancestor", "HEAD", f"refs/remotes/origin/{integ}")
        if code == 0:
            print(f"⚠ HEAD local ({head}) está detrás de origin/{integ}: git_base = {remote}")
            return remote
    return head


def _gitc(root: Path, *args: str) -> tuple[int, str]:
    p = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout + p.stderr).strip()


def _task_branch(root: Path, st: dict, base: str | None) -> int:
    base = base or _integration_branch(root)
    name = st.get("branch") or f"agentic/{st['dir'][:60]}"
    if _git(root, "rev-parse", "--abbrev-ref", "HEAD") == name:
        # Worktree created with `git worktree add -b`: the branch exists and is checked out, but the
        # task never recorded it, so `task merge` later failed with "no tiene rama propia" (TASK-049).
        if not st.get("branch"):
            st["branch"], st["branch_base"] = name, base
            st["git_base"] = st.get("git_base") or _git(root, "merge-base", "HEAD", base)[:7]
            taskstate.save(root, st)
            print(f"ya en {name} · registrada en la tarea (base {base}, rollback {st['git_base']})")
            return 0
        print(f"ya en {name}")
        return 0
    _gitc(root, "fetch", "origin", base)
    exists = bool(_git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"))
    # -c keeps uncommitted work of the task; foreign dirty files travel along untouched (never staged by us)
    code, out = _gitc(root, "switch", name) if exists else _gitc(root, "switch", "-c", name, base)
    if code != 0:
        print(f"✗ no se pudo crear/cambiar a {name}: {out[-600:]}")
        return 1
    st["branch"], st["branch_base"] = name, base
    st["git_base"] = st.get("git_base") or _git(root, "rev-parse", "--short", base)
    taskstate.save(root, st)
    print(f"rama {name} (desde {base}) · rollback {st['git_base']}")
    return 0


def merge_blocking_dirty(root: Path, branch: str, base: str) -> list[str]:
    """Uncommitted changes that make a task merge unsafe.

    Other processes routinely leave tracked files dirty in the working tree (.env.local, generated graphs...).
    Those travel untouched through `git switch`/`git merge` as long as the merge doesn't touch them, so they must
    not block. What does block: anything staged (it would leak into the merge commit) and unstaged edits to files
    the task branch changes (git would refuse to overwrite them, or the task's own work is not committed yet).
    """
    staged = [f for f in _git(root, "diff", "--cached", "--name-only").splitlines() if f]
    dirty = [f for f in _git(root, "diff", "--name-only").splitlines() if f]
    touched = set(_git(root, "diff", "--name-only", f"{base}...{branch}").splitlines())
    return sorted(set(staged) | {f for f in dirty if f in touched})


LEDGER_REF = "agentic-ledger"  # `git log --notes=agentic-ledger` shows each merge's ledger

def _task_merge(root: Path, st: dict, push: bool) -> int:
    name, base = st.get("branch"), st.get("branch_base") or _integration_branch(root)
    if not name:
        print("✗ la tarea no tiene rama propia: `agentic-dev task branch T` primero")
        return 1
    blocking = merge_blocking_dirty(root, name, base)
    if blocking:
        print("✗ hay cambios sin commit en archivos que la rama toca o con cambios staged: commitear (git add "
              f"explícito) antes del merge → {', '.join(blocking[:8])}")
        return 1
    rollback = _git(root, "rev-parse", "--short", base)
    for args in (("switch", base), ("pull", "--ff-only", "origin", base)):
        code, out = _gitc(root, *args)
        if code != 0 and args[0] == "switch":
            print(f"✗ {' '.join(args)}: {out[-400:]}")
            return 1
    head = _git(root, "rev-parse", "--short", name)
    ledger = (f"Ledger {st['id']}: rama {name} @ {head} · {base} antes del merge: {rollback}\n"
              f"revertir: git revert -m 1 <este merge> · re-aplicar tras revertir: git revert <hash-del-revert>"
              + (f"\nartifact: {st['artifact_url']}" if st.get("artifact_url") else ""))
    code, out = _gitc(root, "merge", "--no-ff", name, "-m", f"merge {name} ({st['id']}: {st['title'][:60]})",
                      "-m", ledger)
    if code != 0:
        _gitc(root, "merge", "--abort")
        _gitc(root, "switch", name)
        print(f"✗ conflicto al mergear {name} en {base}; merge abortado, vuelto a {name}. Resolver en la rama "
              f"(`git merge {base}` ahí) y reintentar.\n{out[-800:]}")
        return 1
    st["merge_commit"] = _git(root, "rev-parse", "--short", "HEAD")
    st["merge_rollback"] = rollback
    # the exact hash only exists after the commit: a git note carries the copy-paste revert command
    # own notes ref: pushing it never publishes other notes the user keeps in refs/notes/commits
    ncode, nout = _gitc(root, "notes", "--ref", LEDGER_REF, "add", "-f", "-m",
                        ledger.replace("<este merge>", st["merge_commit"]), "HEAD")
    msg = f"merge {st['merge_commit']} en {base} · rollback {rollback} · revertir: git revert -m 1 {st['merge_commit']}"
    if ncode != 0:
        msg += f" · git note FALLÓ (el ledger queda solo en el mensaje del merge): {nout[-200:]}"
    base_pushed = False
    if push:
        code, out = _gitc(root, "push", "origin", base)
        base_pushed = code == 0
        msg += " · push ok" if code == 0 else f" · push FALLÓ: {out[-300:]}"
        if ncode == 0:
            code, out = _gitc(root, "push", "origin", f"refs/notes/{LEDGER_REF}")
            if code != 0:  # remote notes diverged (another machine): never force, report
                msg += (f" · push de notes FALLÓ (`git fetch origin refs/notes/{LEDGER_REF}:refs/notes/ledger-origin && "
                        f"git notes --ref {LEDGER_REF} merge refs/notes/ledger-origin`): {out[-200:]}")
    # the branch is merged and its head is in the ledger: it is never used again (recreate: git branch <name> <head>)
    if not name.startswith("agentic/TASK-") or name == base:
        dcode = 1  # only the task's own branch is ever deleted
    elif push and not base_pushed:  # the merge exists only here: the branch (local and remote) is still the copy
        dcode = 1
        msg += f" · rama {name} conservada (el push de {base} falló)"
    elif _autonomy(root) == "full":
        dcode, dout = _gitc(root, "branch", "-d", name)
        msg += f" · rama {name} borrada (era {head})" if dcode == 0 else f" · rama {name} NO borrada: {dout[-200:]}"
    else:  # guarded: deleting a branch needs the user's go-ahead
        dcode = 1
        msg += f" · rama {name} conservada (modo guarded: `git branch -d {name}` con autorización)"
    if push and dcode == 0:
        rcode, rout = _gitc(root, "push", "origin", "--delete", name)
        if rcode != 0 and "remote ref does not exist" not in rout:
            msg += f" · rama remota NO borrada: {rout[-200:]}"
    taskstate.save(root, st)
    if st.get("youtrack_issue"):
        m = youtrack.push(root, st, "comment", text=f"[{st['id']}] Mergeado por agentic-dev: {msg}. Rama {name}. "
                          "Despliegue: no incluido en el merge (ver comentarios siguientes si hubo build/deploy).")
        if m:
            print(m)
    print(msg)
    return 0


def _yt_link_new(root: Path, st: dict, a) -> int | None:
    """Search-before-create. Returns an exit code to abort, or None to continue."""
    if getattr(a, "no_youtrack", False) or not youtrack.enabled(root):
        return None
    cfg = youtrack.load_cfg(root)
    try:
        if a.issue:
            info = youtrack.client(root).get(a.issue)
            st["youtrack_issue"] = info["id"]
            origin = "vinculada"
        else:
            if not a.youtrack_create:
                rel = youtrack.related(root, a.title)
                pick = _auto_pick_issue(root, a.title, rel) if rel else None
                if pick:
                    st["youtrack_issue"] = pick
                    print(f"YouTrack (autónomo): {pick} retomada por similitud → {cfg['url']}/issue/{pick}")
                    return None
                if rel and _autonomy(root) == "full":
                    print(f"YouTrack (autónomo): {len(rel)} relacionadas pero ninguna es la misma tarea → se crea nueva: "
                          + ", ".join(r["id"] for r in rel[:8]))
                    rel = []
                if rel:
                    print(f"⚠ Hay issues relacionadas en {cfg['project']}. NO se creó la tarea. Decide:")
                    for r in rel[:15]:
                        print(f"  {r['id']} — {r['summary']} — {r['state']} — {cfg['url']}/issue/{r['id']}")
                    print("  → retomar una: `agentic-dev task new \"...\" --issue ID`  ·  crear nueva igual: `--youtrack-create`")
                    return 7
            desc = (f"{a.request or a.title}\n\n---\nCreada por agentic-dev. Evidencia: .agent/artifacts/ del repo "
                    f"`{root.name}`. Criterio de terminado: quality gates en verde + validación humana.")
            st["youtrack_issue"] = youtrack.client(root).create(cfg["project"], a.title, desc, cfg["type"], cfg["priority"])
            origin = "creada"
    except youtrack.YouTrackError as e:
        print(f"✗ YouTrack: {e}. Tarea no creada (usa --no-youtrack para trabajar sin issue).")
        return 8
    print(f"YouTrack: {st['youtrack_issue']} {origin} → {cfg['url']}/issue/{st['youtrack_issue']}")
    return None


def cmd_task(a) -> int:
    root = find_root()
    if not (root / ".agent").exists():
        print("no inicializado: agentic-dev init")
        return 1
    try:
        if a.action == "new":
            probe = {"history": [], "state": "DISCOVER"}
            abort = _yt_link_new(root, probe, a)
            if abort is not None:
                return abort
            kind = "research" if getattr(a, "research", False) else "code"
            st = taskstate.new_task(root, a.title, a.request or a.title, ui=False if kind == "research" else a.ui,
                                    kind=kind)
            base = _task_git_base(root)
            if base:
                st["git_base"] = base
            if probe.get("youtrack_issue"):
                st["youtrack_issue"] = probe["youtrack_issue"]
                msg = youtrack.push(root, st, "state", milestone="start",
                                    comment=f"[{st['id']}] agentic-dev empezó a trabajar. Solicitud: {a.request or a.title}")
                if msg:
                    print(msg)
            taskstate.save(root, st)
            _panel_refresh(root)
            print(f"{st['id']} creada → {root / '.agent' / 'artifacts' / st['dir']}")
            if kind == "research":
                print("tipo: research · pipeline: " + " → ".join(taskstate.RESEARCH_PIPELINE)
                      + " · skill: agentic-research")
            print(f"estado: {st['state']} · UI: {st['ui']} · límites: {st['limits']}"
                  + (f" · YouTrack: {st['youtrack_issue']}" if st.get("youtrack_issue") else ""))
            return 0
        if a.action == "list":
            return cmd_status(a)
        tid = a.task
        prev = taskstate.load(root, tid)["state"]
        if a.action == "advance":
            st = taskstate.advance(root, tid, a.note or "")
        elif a.action == "fail":
            st = taskstate.fail(root, tid, a.reason, a.signature)
        elif a.action == "retest":
            st = taskstate.retest(root, tid, a.note or "")
        elif a.action == "block":
            st = taskstate.block(root, tid, a.reason)
        elif a.action == "skip":
            st = taskstate.skip(root, tid, a.step, a.reason, getattr(a, "no_visible_change", False))
        elif a.action == "resume":
            auto = bool(getattr(a, "auto", False))
            if auto and _autonomy(root) != "full":
                raise taskstate.TransitionError("--auto solo en modo autónomo (autonomy: full)")
            st = taskstate.resume(root, tid, a.to, a.note or "", auto=auto)
        elif a.action == "branch":
            code = _task_branch(root, taskstate.load(root, tid), getattr(a, "base", None))
            _panel_refresh(root)
            return code
        elif a.action == "merge":
            code = _task_merge(root, taskstate.load(root, tid), push=not getattr(a, "no_push", False))
            _panel_refresh(root)
            return code
        else:
            st = taskstate.load(root, tid)
        print(taskstate.status_line(st) + (f" · YouTrack {st['youtrack_issue']}" if st.get("youtrack_issue") else ""))
        if st["state"] == "DONE" and prev != "DONE":  # no future use: tear down what the task spun up
            if _autonomy(root) == "full":
                for line in cleanup.clean_task(root, tid):
                    print(line)
            elif cleanup.pending_lines(root, tid):  # guarded: deleting needs the user's go-ahead
                print("ambientes de la tarea sin borrar (modo guarded: con autorización, "
                      f"`agentic-dev env clean {tid}`):\n" + "\n".join(cleanup.pending_lines(root, tid)))
            st = taskstate.load(root, tid)
        if st["state"] != prev:
            _yt_events(root, st, prev)
        _panel_refresh(root)
        if st["state"] == "BLOCKED":
            left = st["limits"].get("auto_resumes", 2) - st.get("auto_resumes", 0)
            if _autonomy(root) == "full" and left > 0:
                print(f"⛔ BLOCKED ({st.get('blocked_reason')}). Modo autónomo: te quedan {left} reanudaciones propias. "
                      "Cambia de HIPÓTESIS (no de sintaxis): delega el diagnóstico a `agentic-dev claude --model opus --task "
                      f"{tid} --label diagnose \"...\"`, y luego `agentic-dev task resume {tid} --to <ESTADO> --note \"<nuevo enfoque>\" --auto`.")
            else:
                print("⛔ BLOCKED: sin reanudaciones propias. Cerrar con `agentic-dev artifact build` y reportar qué falló, "
                      "qué se intentó y qué decisión humana hace falta.")
            return 3
        if st["state"] == "FIX":
            print(f"↻ FIX ({st['attempts'].get(st.get('failed_gate'), 0)}/{st['limits'].get(st.get('failed_gate'), 2)} en "
                  f"{st.get('failed_gate')}): corregir causa raíz y luego `agentic-dev task retest {tid}`")
            return 2
        return 0
    except taskstate.TransitionError as e:
        print(f"✗ transición inválida: {e}")
        return 4


def _task_dir(root: Path, tid: str | None) -> Path | None:
    return taskstate.task_dir(root, tid) if tid else None


def _auto_fail(root: Path, tid: str | None, expected_state: str, reason: str, signature: str) -> int | None:
    """A failing check run *inside* its own pipeline step records the failure itself, so the
    retry limits hold even when the agent forgets (or refuses) to call `task fail`."""
    if not tid:
        return None
    st = taskstate.load(root, tid)
    if st["state"] != expected_state:
        return None
    st = taskstate.fail(root, tid, reason, signature)
    print("\n" + taskstate.status_line(st))
    _yt_events(root, st, expected_state)
    if st["state"] == "BLOCKED":
        print("⛔ BLOCKED: límite alcanzado. Detener y reportar al usuario (qué falló, qué se intentó, qué decisión se necesita).")
        return 3
    print(f"↻ fallo registrado automáticamente → FIX. Corregir la causa raíz y luego `agentic-dev task retest {tid}`.")
    return 2


def _first_error_line(text: str) -> str:
    for line in (text or "").splitlines():
        l = line.strip()
        if l and any(k in l.lower() for k in ("error", "fail", "✗", "exception", "cannot", "not found")):
            return l[:160]
    return (text or "").strip().splitlines()[-1][:160] if (text or "").strip() else "sin salida"


def _read_text_lenient(p: Path) -> str:
    """Lee markdown de evidencia tolerando bytes no UTF-8.

    Los workers a veces escriben tests.md/security.md desde Windows con la codepage local
    (p. ej. el espacio duro de Lighthouse, 0xA0 en cp1252). Antes eso tumbaba `gates`
    con UnicodeDecodeError a mitad del pipeline; ahora el byte se reemplaza y sigue.
    """
    return p.read_bytes().decode("utf-8", errors="replace")


def cmd_gates(a) -> int:
    root = find_root()
    only = a.only.split(",") if a.only else None
    base = a.base
    if not base and a.task:
        st = taskstate.load(root, a.task)
        base = st.get("branch_base") or st.get("git_base")
    res = gates.run_gates(root, only=only, timeout=a.timeout, base=base or _integration_branch(root))
    md = gates.gates_markdown(res)
    td = _task_dir(root, a.task)
    if td:
        (td / "gates.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        prev = (td / "tests.md").read_text(encoding="utf-8") if (td / "tests.md").exists() else "# Tests\n"
        (td / "tests.md").write_text(prev.split("\n<!-- gates -->")[0].rstrip() + "\n\n<!-- gates -->\n" + md, encoding="utf-8")
        for g in res["gates"].values():
            if g.get("cmd"):
                taskstate.record_command(root, a.task, g["cmd"], g["exit_code"])
    else:
        (root / ".agent" / "reports").mkdir(parents=True, exist_ok=True)
        (root / ".agent" / "reports" / "gates-latest.md").write_text(md, encoding="utf-8")
    print(md)
    if not res["passed"]:
        failed = [n for n, g in res["gates"].items() if g["status"] == "failed"]
        sig = f"{failed[0]}: {_first_error_line(res['gates'][failed[0]].get('output_tail', ''))}"
        code = _auto_fail(root, a.task, "TEST", f"gates fallidos: {', '.join(failed)}", sig)
        return code if code is not None else 1
    return 0


def cmd_security(a) -> int:
    root = find_root()
    if getattr(a, "ai", False):
        return cmd_security_ai(root, a)
    cfg = gates.load_config(root).get("security", {})
    baseline = None
    if a.task and not getattr(a, "full", False):
        st = taskstate.load(root, a.task)
        baseline = st.get("git_base")
    try:
        exclude = security.validate_exclude(cfg.get("exclude"))
    except ValueError as e:
        print(f"config inválida: {e}")
        return 2
    scanners = cfg.get("scanners")
    if scanners and "actions" not in scanners and set(scanners) >= {"secrets", "deps", "sast", "config"}:
        scanners = [*scanners, "actions"]  # V2: configs de V1 (los 4 scanners) suman zizmor sin migración
    res = security.run_security(root, only=a.only.split(",") if a.only else scanners,
                                fail_on=a.fail_on or cfg.get("fail_on", "high"), baseline=baseline,
                                exclude=exclude)
    md = security.security_markdown(res)
    td = _task_dir(root, a.task)
    dst = td if td else root / ".agent" / "reports"
    dst.mkdir(parents=True, exist_ok=True)
    (dst / ("security.json" if td else "security-latest.json")).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    sec_md = dst / ("security.md" if td else "security-latest.md")
    if sec_md.exists() and "## Revisión manual" in _read_text_lenient(sec_md) and td:
        manual = _read_text_lenient(sec_md).split("## Revisión manual", 1)[1]
        md = md.split("## Revisión manual", 1)[0] + "## Revisión manual" + manual
    sec_md.write_text(md, encoding="utf-8")
    print(md.split("## Hallazgos")[0])
    print(f"→ reporte: {sec_md}")
    if res["status"] == "failed":
        code = _auto_fail(root, a.task, "SECURITY", f"security: {res['blocking']} hallazgos bloqueantes",
                          f"security blocking={res['blocking']} counts={res['counts']}")
        if code is not None:
            return code
    return {"passed": 0, "incomplete": 5, "failed": 1}[res["status"]]


SECURITY_REVIEW_MD = Path.home() / "tools" / "claude-code-security-review" / ".claude" / "commands" / "security-review.md"


def _security_review_prompt(base: str) -> str:
    """anthropics/claude-code-security-review methodology, with the diff base made explicit (the
    slash command's !`git ...` blocks do not run in `claude -p`)."""
    body = SECURITY_REVIEW_MD.read_text(encoding="utf-8") if SECURITY_REVIEW_MD.exists() else ""
    body = body.split("---", 2)[-1] if body.startswith("---") else body
    body = re.sub(r"[A-Z ]+:\s*\n+```\s*\n!`[^`]*`\s*\n```\s*\n", "", body)
    return (f"Revisión de seguridad de los cambios de la rama actual respecto de `{base}`. Obtén el contexto tú: "
            f"`git status`, `git diff --name-only {base}...HEAD`, `git log --no-decorate {base}..HEAD`, `git diff {base}...HEAD` "
            f"y `git diff` (sin commitear). Solo lectura: no modifiques archivos.\n\n{body.strip()}")


def _worker_isolation(root: Path, flag: str | None = None) -> tuple[str, str | None]:
    """(mode, wsl distro) for a headless worker: flag > env > .agent/config.json `workers`."""
    try:
        wcfg = gates.load_config(root).get("workers") or {}
        if not isinstance(wcfg, dict):
            raise ValueError("`workers` debe ser un objeto")
    except (ValueError, AttributeError, OSError) as e:  # JSON/Unicode errors are ValueError
        if flag:  # an explicit --isolation does not need the config
            wcfg = {}
        else:
            raise isolation.IsolationError(f".agent/config.json inválido: {e}") from e
    return (isolation.resolve_mode(flag, wcfg),
            os.environ.get("AGENTIC_DEV_WSL_DISTRO") or wcfg.get("wsl_distro"))


def cmd_security_ai(root: Path, a) -> int:
    st = taskstate.load(root, a.task) if a.task else {}
    base = st.get("branch_base") or st.get("git_base") or _integration_branch(root)
    td = _task_dir(root, a.task)
    try:
        mode, distro = _worker_isolation(root)
        rec = claude_worker.run_worker(_security_review_prompt(base), root, model=a.model or "opus", task_dir=td,
                                       label="security-review", timeout=2400, isolation=mode, wsl_distro=distro)
    except (claude_worker.WorkerError, isolation.IsolationError) as e:
        print(f"✗ {e}")
        return 1
    dst = td or root / ".agent" / "reports"
    dst.mkdir(parents=True, exist_ok=True)
    f = dst / ("security-ai.md" if td else "security-ai-latest.md")
    try:
        safe_write(f, f"# Security review IA (claude-code-security-review · {rec['model']})\n\nBase: `{base}`\n\n"
                   f"{rec['result']}\n", root=root, refuse_links=mode != "none")
    except OSError as e:  # the (paid) result still reaches the terminal
        print(f"aviso: no se escribió {f.name}: {e}")
    print(rec["result"][-4000:])
    print(f"→ {f}")
    return 1 if rec["is_error"] else 0


def cmd_claude(a) -> int:
    root = find_root()
    prompt = a.prompt if a.prompt != "-" else sys.stdin.read()
    try:
        td = _task_dir(root, a.task) if a.task else None
        mode, distro = _worker_isolation(root, a.isolation)
        rec = claude_worker.run_worker(prompt, root, model=a.model, max_turns=a.max_turns, timeout=a.timeout,
                                       task_dir=td, label=a.label, verdict=a.verdict, max_budget_usd=a.max_budget_usd,
                                       isolation=mode, wsl_distro=distro)
    except (claude_worker.WorkerError, taskstate.TransitionError, isolation.IsolationError) as e:
        print(f"✗ {e}")
        return 1
    _panel_refresh(root)
    print(rec["result"])
    print(f"\n— worker {rec['label']} · {rec['model']}"
          + (f" · aislado en {rec['isolation']}" if rec.get("isolation", "none") != "none" else "")
          + f" · exit {rec['exit_code']} · {rec['seconds']}s · turnos {rec['turns']}"
          + (f" · ${rec['cost_usd']:.2f}" if rec.get("cost_usd") else "")
          + (f" · veredicto {rec.get('verdict') or 'INVÁLIDO'}" if a.verdict else "")
          + (f"\n{rec.get('stderr')}" if rec.get("stderr") else ""))
    if a.verdict and rec.get("verdict") == "FAIL":
        return 3
    return 1 if rec["is_error"] else 0


def _stdin_utf8() -> str:
    """Hooks: Claude Code sends UTF-8; sys.stdin on Windows decodes cp1252 and turns bytes like 0x81 («Á») into
    surrogates that later crash the deny message (fail-open). Read raw bytes and decode as UTF-8."""
    return sys.stdin.buffer.read().decode("utf-8", "replace")


def cmd_claude_hook(a) -> int:
    return claude_worker.hook_main(_stdin_utf8())


def cmd_cc_hook(a) -> int:
    from . import cc_hooks
    return cc_hooks.main(a.kind, _stdin_utf8(), getattr(a, "script", None))


def _panel_refresh(root: Path | None = None) -> None:
    try:
        if root:
            panel.register(root)
        panel.build()
    except Exception:
        pass


def cmd_panel(a) -> int:
    if a.add:
        panel.register(Path(a.add))
    root = find_root()
    if (root / ".agent").is_dir():
        panel.register(root)
    f = panel.build()
    if a.serve:
        print(f"panel en vivo → http://127.0.0.1:{panel.PORT}  (Ctrl+C para cortar)")
        panel.serve()
        return 0
    if not a.open:
        print(f"panel → {f}")
        return 0
    url = f"http://127.0.0.1:{panel.PORT}"
    if not panel.running():
        exe = claude_worker.which("agentic-dev") or sys.argv[0]
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
        subprocess.Popen([exe, "panel", "--serve"], cwd=str(Path.home()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=os.name != "nt", close_fds=True)
        import time
        for _ in range(30):
            if panel.running():
                break
            time.sleep(0.2)
    if not panel.running():
        print(f"✗ no arrancó el servidor; abro el archivo estático {f}")
        url = str(f)
    print(f"panel en vivo → {url}")
    os.startfile(url) if hasattr(os, "startfile") else subprocess.call(["xdg-open", url])
    return 0


def cmd_rules(a) -> int:
    root = find_root()
    for line in quality.rules_init(root):
        print("·", line)
    cfg_p = root / ".agent" / "config.json"
    cfg = gates.load_config(root)
    if (root / "sgconfig.yml").exists() and not (cfg.get("commands") or {}).get("structural"):
        cfg.setdefault("commands", {})["structural"] = quality.ast_grep_cmd()
        cfg_p.parent.mkdir(parents=True, exist_ok=True)
        cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"· gate structural activado: `{cfg['commands']['structural']}`")
    return 0


def _write_visual_md(root: Path, td: Path, tid: str) -> None:
    f = td / "visual.json"
    results = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    contract = visual_contract.markdown(root, taskstate.load(root, tid), td)
    body = visual.visual_markdown(results) if results or not contract else "# Visual QA\n"
    (td / "visual.md").write_text(body + ("\n" + contract if contract else ""), encoding="utf-8")


def _visual_contract(root: Path, td: Path | None, a, vcfg: dict) -> int:
    if not td:
        print("falta --task")
        return 2
    spec = td / visual_contract.SPEC
    if a.init:
        if spec.exists():
            print(f"ya existe: {spec}")
            return 2
        spec.write_text(json.dumps(visual_contract.TEMPLATE, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"→ {spec}\nComplétalo con lo pedido por el usuario. Mockups o capturas aprobadas: {td / 'references'}")
        return 0
    st = taskstate.load(root, a.task)
    if a.reseal:
        if not (a.reason or "").strip():
            print("--reseal exige --reason (queda en el reporte)")
            return 2
        _, errs = visual_contract.load(td)
        if errs:
            print("contrato inválido:\n- " + "\n- ".join(errs))
            return 2
        visual_contract.seal(st, td)
        st.setdefault("visual_reseals", []).append({"at": now_iso(), "in": st["state"], "reason": a.reason.strip()})
        taskstate.save(root, st)
        print("contrato sellado de nuevo; la evidencia anterior ya no vale")
        return 0
    if a.verify:
        ev = visual_contract.verify(root, st, td, a.url or vcfg.get("base_url"), vcfg.get("dev_command"), a.start, a.existing)
        if ev.get("usage"):  # nothing was rendered: not a failed attempt
            print(f"✗ {ev['error']}")
            return 2
        if not st.get("visual_contract"):
            visual_contract.seal(st, td, "sellado al verificar, no antes de implementar")
            taskstate.save(root, st)
        _write_visual_md(root, td, a.task)
        for s in ev["screens"]:
            print(f"{'✓' if s['ok'] else '✗'} {s['id']}/{s['viewport']} → {s.get('shot')}")
            for p in s["problems"]:
                print(f"    ✗ {p['rule']}: {p['detail']}")
            for p in s["warnings"][:8]:
                print(f"    · {p['rule']}: {p['detail']}")
        if ev.get("error"):
            print(f"✗ {ev['error']}")
        if not ev["ok"]:
            bad = [f"{s['id']}/{s['viewport']}: {s['problems'][0]['rule']}" for s in ev["screens"] if s["problems"]]
            why = ev.get("error") or "; ".join(bad)
            code = _auto_fail(root, a.task, "VISUAL_QA", f"contrato visual: {why}", f"contrato visual: {why}")
            return code if code is not None else 1
        print("El contrato se cumple." + ("" if visual_contract.judge_mode(root) == "off" else
              f" Falta el juez: agentic-dev visual --task {a.task} --judge"))
        return 0
    try:
        mode, distro = _worker_isolation(root)
        j = visual_contract.judge(root, st, td, a.model, mode, distro)
    except (claude_worker.WorkerError, isolation.IsolationError) as e:
        print(f"✗ {e}")
        return 1
    if j.get("usage"):
        print(f"✗ {j['summary']}")
        return 2
    _write_visual_md(root, td, a.task)
    print(f"juez visual: {j['verdict'] or 'SIN VEREDICTO VÁLIDO'}\n{j['summary']}")
    for f in j.get("findings") or []:
        print(f"  {f.get('severity')} · {f.get('file')}: {f.get('issue')}")
    if j["verdict"] == "FAIL":
        code = _auto_fail(root, a.task, "VISUAL_QA", f"juez visual: {j['summary'][:300]}", f"juez visual: {j['summary'][:120]}")
        return code if code is not None else 3
    return 0 if j["verdict"] == "PASS" else 1


def cmd_visual(a) -> int:
    root = find_root()
    vcfg = gates.load_config(root).get("visual", {})
    td = _task_dir(root, a.task)
    if a.init or a.verify or a.judge or a.reseal:
        return _visual_contract(root, td, a, vcfg)
    paths = a.paths.split(",") if a.paths else vcfg.get("paths", ["/"])
    mangled = [x for x in paths if re.match(r"[A-Za-z]:[\\/]", x)]
    if mangled:  # Git Bash/MSYS rewrote "/x" into "C:/Program Files/Git/x": refuse before it records a bogus failure
        print(f"--paths parece convertida por Git Bash ({mangled[0]!r}): usa rutas web (/, /login) y corre con "
              "MSYS_NO_PATHCONV=1 en Git Bash. No se capturó nada.")
        return 2
    out = (td / "screenshots") if td else root / ".agent" / "reports" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)
    r = visual.capture(root, out, a.url or vcfg.get("base_url"), a.label, paths,
                       a.viewports.split(",") if a.viewports else vcfg.get("viewports", ["desktop", "mobile"]),
                       dev_command=vcfg.get("dev_command"), start=a.start, full=a.full, selector=a.selector,
                       a11y=a.a11y or vcfg.get("a11y", "report"),
                       lighthouse=a.lighthouse or vcfg.get("lighthouse", "off"), lighthouse_min=vcfg.get("lighthouse_min"))
    if td:
        results_p = td / "visual.json"
        results = json.loads(results_p.read_text(encoding="utf-8")) if results_p.exists() else []
        results = [x for x in results if x.get("label") != a.label] + [r]
        results_p.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        _write_visual_md(root, td, a.task)
    _p(r)
    if not r.get("ok"):
        bad = [f"{p['vp']}{p['path']}" for p in r.get("pages", []) if not p.get("ok")]
        code = _auto_fail(root, a.task, "VISUAL_QA", f"visual QA falló: {r.get('error') or ', '.join(bad)}",
                          f"visual: {r.get('error') or ','.join(bad)}")
        return code if code is not None else 1
    return 0


def cmd_artifact(a) -> int:
    root = find_root()
    if a.action == "published":
        st = taskstate.load(root, a.task)
        st["artifact_url"] = a.url
        taskstate.save(root, st)
        p = artifacts.build(root, a.task)
        print(f"artifact publicado registrado: {a.url} (report regenerado: {p})")
        return 0
    _task_costs(root, a.task)
    p = artifacts.build(root, a.task)
    st = taskstate.load(root, a.task)
    print(f"artifact: {p}")
    print(f"html: {st['report_html']}" + (f" (+{len(st['report_html_extra'])} capturas aparte)" if st.get("report_html_extra") else " (capturas inline)"))
    if st.get("artifact_url"):
        print(f"publicado en: {st['artifact_url']} — republicar con slug para actualizar")
    else:
        print("siguiente: publicar el html como artifact y `agentic-dev artifact published " + a.task + " <url>`")
    return 0


def cmd_formal(a) -> int:
    from . import formal
    root = find_root()
    out = taskstate.task_dir(root, a.task) / "formal"
    res = formal.check(Path(a.project).resolve(), a.module, a.theorem, out, timeout=a.timeout)
    print(f"formal check {res['status']}: teorema {a.theorem} · sorry {res['sorry']} · axiomas {res['axioms_used']}"
          f" · extra {res['extra_axioms']} · build exit {res['build_exit']} · sha256 {res['sources_sha256'][:12]}")
    if res["status"] != "passed":
        print(res.get("log_tail", "")[-1500:])
    print("Enunciado verificado (compararlo con el enunciado oficial en VERIFY):\n" + res["statement"])
    return 0 if res["status"] == "passed" else 1


def cmd_learn(a) -> int:
    root = find_root()
    if a.search:
        hits = knowledge.search(root, a.search, GLOBAL_KNOWLEDGE)
        if not hits:
            print("sin coincidencias en la base de conocimiento")
        for h in hits:
            print(f"--- {h['file']} (score {h['score']})\n{h['entry']}\n")
        return 0
    if not (a.kind and a.symptom and a.cause and a.fix):
        print("uso: learn --kind K --symptom S --cause C --fix F [--prevention P] [--global]  |  learn --search Q")
        return 2
    p, state = knowledge.learn(root, a.kind, a.symptom, a.cause, a.fix, a.prevention or "",
                               scope="global" if a.global_ else "repo", global_dir=GLOBAL_KNOWLEDGE)
    print(f"{state}: {p}")
    return 0


def cmd_youtrack(a) -> int:
    root = find_root()
    if not (root / ".agent" / "config.json").exists():
        print("no inicializado: agentic-dev init")
        return 1
    try:
        if a.action == "setup":
            r = youtrack.setup(root, a.url, a.project, a.token_env)
            print(f"✓ YouTrack conectado como {r['login']} · proyecto {r['project']}")
            print(f"  estados disponibles: {', '.join(r['available_states'])}")
            print(f"  mapeo: inicio → {r['states']['start']} · terminado por agente → {r['states']['verify']} · "
                  f"cerrado (solo humano) → {r['states']['done']}")
            return 0
        if a.action == "off":
            cfg_p = root / ".agent" / "config.json"
            cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            cfg.setdefault("youtrack", {})["enabled"] = False
            cfg_p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            print("YouTrack desactivado para este repo")
            return 0
        if not youtrack.enabled(root):
            print("YouTrack no configurado: agentic-dev youtrack setup --url https://X.youtrack.cloud --project KEY")
            return 1
        cfg = youtrack.load_cfg(root)
        if a.action == "status":
            print(f"url: {cfg['url']} · proyecto: {cfg['project']} · token: ${cfg['token_env']} "
                  f"({'definido' if os.environ.get(cfg['token_env']) else 'NO definido'}) · estados: {cfg['states']}")
            print(f"usuario: {youtrack.client(root).me()}")
            for t in sorted((root / ".agent" / "artifacts").glob("TASK-*/state.json")):
                st = json.loads(t.read_text(encoding="utf-8"))
                print(f"  {st['id']} [{st['state']}] → {st.get('youtrack_issue') or 'sin issue'}"
                      + (f" · {len(st['youtrack_pending'])} eventos pendientes" if st.get("youtrack_pending") else ""))
            return 0
        if a.action == "search":
            rel = youtrack.related(root, a.text)
            for r in rel:
                print(f"{r['id']} — {r['summary']} — {r['state']} — {cfg['url']}/issue/{r['id']}")
            if not rel:
                print("sin issues relacionadas (búsqueda con varios juegos de palabras clave)")
            return 0
        if a.action == "link":
            st = taskstate.load(root, a.task)
            info = youtrack.client(root).get(a.issue)
            st["youtrack_issue"] = info["id"]
            taskstate.save(root, st)
            print(f"{st['id']} ↔ {info['id']} ({info['summary']})")
            print(youtrack.push(root, st, "comment", text=f"[{st['id']}] vinculada a tarea agentic-dev en estado {st['state']}."))
            taskstate.save(root, st)
            return 0
        if a.action == "sync":
            total_ok = total_left = 0
            for t in sorted((root / ".agent" / "artifacts").glob("TASK-*/state.json")):
                st = json.loads(t.read_text(encoding="utf-8"))
                if st.get("youtrack_pending"):
                    ok, left = youtrack.flush(root, st)
                    taskstate.save(root, st)
                    total_ok, total_left = total_ok + ok, total_left + left
            print(f"sincronizados: {total_ok} · pendientes: {total_left}")
            return 0 if not total_left else 1
    except youtrack.YouTrackError as e:
        print(f"✗ YouTrack: {e}")
        return 8
    return 2


def cmd_install_hermes(a) -> int:
    for line in install_global(dry_run=a.dry_run):
        print(line)
    if a.autonomy:
        for line in set_autonomy(a.autonomy, dry_run=a.dry_run):
            print(line)
    return 0


def cmd_install_claude(a) -> int:
    from . import claude_setup
    if a.otel and a.otel != "off":
        try:
            claude_setup.otel_env(a.otel)
        except ValueError as e:
            print(e)
            return 2
    mcp = [n.strip() for n in (a.mcp or "").split(",") if n.strip()]
    bad = [n for n in mcp if n not in claude_setup.MCP_SERVERS]
    if a.mcp is not None and (bad or not mcp):  # validate before touching any profile
        print(f"MCP desconocido: {', '.join(bad) or '(vacío)'} (opciones: {', '.join(claude_setup.MCP_SERVERS)})")
        return 2
    lines = claude_setup.install(check=a.check, otel=a.otel)
    if mcp:
        lines = [x for x in lines if x != "todo al día"] + claude_setup.install_mcp(mcp, check=a.check) or ["todo al día"]
    for line in lines:
        print(line)
    if any("FALLÓ" in x for x in lines):
        return 1
    return 1 if a.check and lines != ["todo al día"] else 0


def _task_costs(root: Path, tid: str) -> None:
    """costs.md for the artifact. Best effort: a missing npx/ccusage never blocks the artifact (config costs.auto)."""
    from . import costs
    if (gates.load_config(root).get("costs") or {}).get("auto", True) is False:
        return
    td = _task_dir(root, tid)
    if not td:
        return
    try:
        st = taskstate.load(root, tid)
        rep = costs.task_report(st["id"], td, st.get("created"), timeout=60)  # never hold the artifact for long
        (td / "costs.md").write_text(costs.task_markdown(rep), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — cost is informational
        print(f"costo de la tarea no calculado: {e}")


def cmd_costs(a) -> int:
    from . import costs
    if a.task:
        root = find_root()
        td = _task_dir(root, a.task)
        if not td:
            print(f"tarea {a.task} no encontrada")
            return 1
        st = taskstate.load(root, a.task)
        rep = costs.task_report(st["id"], td, st.get("created"))
        (td / "costs.md").write_text(costs.task_markdown(rep), encoding="utf-8")
        print(json.dumps(rep, indent=2, ensure_ascii=False) if a.json else costs.task_markdown(rep))
        return 1 if rep.get("error") else 0
    rep = costs.summary(days=max(1, a.days))
    print(json.dumps(rep, indent=2, ensure_ascii=False) if a.json else costs.summary_markdown(rep))
    return 1 if rep.get("error") else 0


def _interactive() -> bool:
    """A human at a console. On Windows `< NUL` / DEVNULL is a character device and passes isatty(): ask the console.
    Heuristic (a pty or `start cmd /c` also has a console): an agent can delete by other means anyway; the point is
    that the documented commands do not delete in guarded mode without the user."""
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()),
                                                          ctypes.byref(ctypes.c_ulong())))
    except (OSError, ValueError, AttributeError):
        return False


def _cleanup_allowed(root: Path) -> bool:
    """Deleting needs full autonomy, a human at a terminal, or AGENTIC_DEV_ALLOW=cleanup (the guard asks first)."""
    if _autonomy(root) == "full" or _interactive() or os.environ.get("AGENTIC_DEV_ALLOW") == "cleanup":
        return True
    print("✗ modo guarded: borrar requiere autorización del usuario (terminal interactiva o AGENTIC_DEV_ALLOW=cleanup)")
    return False


def cmd_env(a) -> int:
    root = find_root()
    if a.action == "clean" and not _cleanup_allowed(root):
        return 1
    try:
        if a.action == "add":
            cleanup.add(root, a.task, a.kind, a.ref, keep=a.keep, note=a.note or "")
            print(f"registrado en {a.task}: {a.kind} {a.ref}" + (" (se conserva al cerrar)" if a.keep else
                                                                  " (se borra cuando la tarea llegue a DONE)"))
            return 0
        if a.action == "clean":
            lines = cleanup.clean_task(root, a.task, include_keep=a.all)
            print("\n".join(lines) or "nada que borrar")
            return 1 if any(x.startswith("✗") for x in lines) else 0
        sts = [taskstate.load(root, a.task)] if a.task else []
        for p in [] if a.task else sorted(taskstate.artifacts_dir(root).glob("TASK-*/state.json")):
            try:
                sts.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError) as ex:
                print(f"✗ {p.parent.name}: state.json ilegible ({ex})")
        for st in sts:
            for e in st.get("temp_envs", []):
                state = ("borrado " + e["cleaned_at"]) if e.get("cleaned_at") else (
                    "ERROR: " + e["error"] if e.get("error") else ("se conserva" if e.get("keep") else "activo"))
                print(f"{st['id']} · {e['kind']} {e['ref']} · {state}" + (f" · {e['note']}" if e.get("note") else ""))
        return 0
    except (cleanup.CleanupError, taskstate.TransitionError, FileNotFoundError) as e:
        print(f"✗ {e}")
        return 1


def cmd_clean(a) -> int:
    root = find_root()
    if a.yes and not _cleanup_allowed(root):
        return 1
    lines = cleanup.sweep(root if (root / ".agent").is_dir() else None, apply=a.yes)
    if not lines:
        print("sin basura: nada que borrar")
        return 0
    print("\n".join(lines))
    if not a.yes:
        print(f"{len(lines)} elementos. `agentic-dev clean --yes` para borrarlos.")
    return 1 if any(x.startswith("✗") for x in lines) else 0


def cmd_where(a) -> int:
    """Framework paths for commands/agents that must not hard-code a user's home (plugin installs)."""
    root = Path(__file__).resolve().parents[1]
    if a.skill is not None:
        name = a.skill if a.skill.startswith("agentic-") else f"agentic-{a.skill}"
        p = root / "hermes" / "skills" / "agentic-dev" / name / "SKILL.md"
        if not re.fullmatch(r"agentic-[a-z-]+", name) or not p.is_file():
            print(f"skill desconocida: {a.skill}")
            return 1
        print(p.as_posix())
        return 0
    print(root.as_posix())
    return 0


def cmd_doctor(a) -> int:
    d = doctor()
    _p(d)
    return 0 if d["plugin_installed"] and d["skills_linked"] else 1


def cmd_run(a) -> int:
    """Launch Hermes with the orchestrator preloaded in the current repo."""
    root = find_root()
    if not (root / ".agent" / "config.json").exists():
        print("repo no inicializado → corriendo agentic-dev init primero")
        if cmd_init(argparse.Namespace(path=str(root), no_agents_md=False, propose_docker=False, install_skills=False,
                                       security_baseline=False, force=False)) != 0:
            return 6
    base = ["hermes"]
    if a.provider:
        base += ["--provider", a.provider]
    if a.model:
        base += ["-m", a.model]
    base += ["-s", "agentic-orchestrator"]
    prompt = f"/agentic-orchestrator {a.request}"
    # Hermes' terminal tool does NOT inherit the process cwd (nor honor --in); TERMINAL_CWD pins it to the repo.
    env = {**os.environ, "TERMINAL_CWD": str(root)}
    if a.oneshot:
        env["AGENTIC_DEV_GUARD"] = "block"
        cmd = base + (["--usage-file", a.usage_file] if a.usage_file else []) + ["-z", prompt]
        return subprocess.call(cmd, cwd=root, env=env)
    return subprocess.call(base + ["chat", "-q", prompt], cwd=root, env=env)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream.encoding and stream.encoding.lower() != "utf-8":
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
    ap = argparse.ArgumentParser(prog="agentic-dev", description="Agentic coding framework sobre Hermes Agent")
    ap.add_argument("--version", action="version", version=f"agentic-dev {__version__}")
    sp = ap.add_subparsers(dest="cmd", required=True)

    p = sp.add_parser("init", help="discovery + scaffold .agent/ + skills + docker + contexto Hermes")
    p.add_argument("path", nargs="?")
    p.add_argument("--no-agents-md", action="store_true", help="no tocar AGENTS.md/.hermes.md")
    p.add_argument("--propose-docker", action="store_true", help="proponer Dockerfile de app si el repo no tiene")
    p.add_argument("--install-skills", action="store_true", help="instalar skills candidatas del hub")
    p.add_argument("--security-baseline", action="store_true", help="correr scan de seguridad inicial")
    p.add_argument("--force", action="store_true", help="permitir init fuera de un proyecto reconocible")
    p.set_defaults(fn=cmd_init)

    p = sp.add_parser("discover", help="detectar stack sin escribir nada")
    p.add_argument("path", nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_discover)

    sp.add_parser("status", help="estado del repo y tareas").set_defaults(fn=cmd_status)

    p = sp.add_parser("task", help="máquina de estados de tareas")
    tsp = p.add_subparsers(dest="action", required=True)
    t = tsp.add_parser("new")
    t.add_argument("title")
    t.add_argument("--request")
    t.add_argument("--ui", action="store_true", default=None)
    t.add_argument("--issue", help="vincular a issue existente de YouTrack (p. ej. PROJ-12)")
    t.add_argument("--youtrack-create", action="store_true", help="crear issue aunque existan relacionadas")
    t.add_argument("--no-youtrack", action="store_true", help="no usar YouTrack para esta tarea")
    t.add_argument("--research", action="store_true",
                   help="problema abierto de investigación (matemática/CS teórica): pipeline SURVEY→ROUTES→ATTACK→"
                        "VERIFY→COMPUTE→VERDICT; PRUEBA/REFUTACIÓN exigen prueba formal verificada")
    tsp.add_parser("list")
    for name in ("advance", "retest", "status"):
        t = tsp.add_parser(name)
        t.add_argument("task")
        t.add_argument("--note")
    t = tsp.add_parser("fail")
    t.add_argument("task")
    t.add_argument("--reason", required=True)
    t.add_argument("--signature")
    t = tsp.add_parser("block", help="bloqueo externo (cuota, secreto, tercero caído) sin gastar ciclos de fix")
    t.add_argument("task")
    t.add_argument("--reason", required=True)
    t = tsp.add_parser("skip")
    t.add_argument("task")
    t.add_argument("step")
    t.add_argument("--reason", required=True)
    t.add_argument("--no-visible-change", action="store_true",
                   help="VISUAL_QA con UI en el diff: se omite, pero la tarea no queda como verificada")
    t = tsp.add_parser("resume")
    t.add_argument("task")
    t.add_argument("--to", required=True)
    t.add_argument("--note", required=True)
    t.add_argument("--auto", action="store_true", help="reanudación del propio agente (solo autonomy: full, acotada)")
    t = tsp.add_parser("branch", help="rama propia agentic/TASK-... desde la rama de integración")
    t.add_argument("task")
    t.add_argument("--base", help="rama base (por defecto: integration_branch de config o dev_qa/develop/main)")
    t = tsp.add_parser("merge", help="merge --no-ff de la rama de la tarea en la integración + push")
    t.add_argument("task")
    t.add_argument("--no-push", action="store_true")
    p.set_defaults(fn=cmd_task)

    p = sp.add_parser("claude", help="worker Claude Code headless (perfil claudecp, Opus 5.5 por defecto)")
    p.add_argument("prompt", help="encargo; '-' = leer de stdin")
    p.add_argument("--model", help="opus (defecto) | sonnet | haiku | id completo. Fable: rechazado")
    p.add_argument("--task", help="guarda el resultado en el artifact de la tarea")
    p.add_argument("--label", default="worker", help="rol: implement, review, diagnose, architect...")
    p.add_argument("--max-turns", type=int)
    p.add_argument("--timeout", type=int, default=3600)
    p.add_argument("--verdict", action="store_true",
                   help="salida estructurada {verdict PASS|FAIL, summary, findings[]} validada por JSON Schema; "
                        "guarda verdict-<label>.json en la tarea; exit 3 = FAIL")
    p.add_argument("--max-budget-usd", type=float, help="tope de gasto del worker (claude --max-budget-usd)")
    p.add_argument("--isolation", choices=("none", "docker", "wsl"),
                   help="correr el worker aislado: contenedor Docker (solo ve el repo) o distro WSL2 "
                        "(defecto: AGENTIC_DEV_WORKER_ISOLATION o workers.isolation, si no none)")
    p.set_defaults(fn=cmd_claude)

    sp.add_parser("claude-hook", help="(interno) hook PreToolUse de los workers Claude").set_defaults(fn=cmd_claude_hook)
    p = sp.add_parser("cc-hook", help="(interno) hooks de la sesión orquestadora de Claude Code (PreToolUse/Stop)")
    p.add_argument("kind", choices=["pretool", "stop", "autonomy"])
    p.add_argument("--script", help="(autonomy) ruta del hook; el plugin pasa ${CLAUDE_PLUGIN_ROOT}/hooks/agentic-autonomy.py")
    p.set_defaults(fn=cmd_cc_hook)

    p = sp.add_parser("panel", help="panel HTML de features/fixes/workers de todos los repos")
    p.add_argument("--open", action="store_true", help="abrir el panel en vivo (levanta el servidor local si hace falta)")
    p.add_argument("--serve", action="store_true", help=f"servidor en primer plano en 127.0.0.1:{panel.PORT}")
    p.add_argument("--add", help="registrar otro repo inicializado")
    p.set_defaults(fn=cmd_panel)

    p = sp.add_parser("gates", help="build/lint/typecheck/test del proyecto")
    p.add_argument("--task")
    p.add_argument("--only", help="csv: " + ",".join(gates.GATE_ORDER))
    p.add_argument("--base", help="ref base para {files} de mutation (defecto: base de la tarea o integration_branch)")
    p.add_argument("--timeout", type=int, default=1200)
    p.set_defaults(fn=cmd_gates)

    p = sp.add_parser("security", help="gitleaks + osv-scanner + semgrep + trivy")
    p.add_argument("--task")
    p.add_argument("--only", help="csv: secrets,deps,sast,config,actions")
    p.add_argument("--fail-on", choices=["critical", "high", "medium", "low"])
    p.add_argument("--ai", action="store_true", help="revisión IA con la metodología de claude-code-security-review (worker Claude)")
    p.add_argument("--model", help="modelo del worker para --ai (defecto opus)")
    p.add_argument("--full", action="store_true",
                   help="con --task: bloquear por hallazgos de todo el repo, no solo los nuevos del diff de la tarea")
    p.set_defaults(fn=cmd_security)

    p = sp.add_parser("visual", help="screenshots desktop/mobile + consola + red (Playwright)")
    p.add_argument("--task")
    p.add_argument("--label", default="after")
    p.add_argument("--url")
    p.add_argument("--paths")
    p.add_argument("--viewports")
    p.add_argument("--start", action="store_true", help="levantar dev_command si la URL no responde")
    p.add_argument("--full", action="store_true")
    p.add_argument("--selector")
    p.add_argument("--a11y", choices=["report", "strict", "off"], help="axe-core WCAG 2.1 AA (defecto: visual.a11y o report)")
    p.add_argument("--lighthouse", choices=["report", "strict", "off"],
                   help="scores Lighthouse performance/a11y/best-practices/SEO (defecto: visual.lighthouse u off)")
    p.add_argument("--init", action="store_true", help="crear la plantilla de visual-spec.json (contrato visual)")
    p.add_argument("--verify", action="store_true", help="comprobar el contrato visual y guardar la evidencia")
    p.add_argument("--existing", metavar="MOTIVO", help="con --verify: usar un servidor ya levantado; por qué sirve este código")
    p.add_argument("--judge", action="store_true", help="juez independiente (worker) sobre las capturas verificadas")
    p.add_argument("--model", help="modelo del juez (defecto opus)")
    p.add_argument("--reseal", action="store_true", help="aceptar un cambio del contrato ya sellado; exige --reason")
    p.add_argument("--reason")
    p.set_defaults(fn=cmd_visual)

    p = sp.add_parser("rules", help="reglas estructurales ast-grep (gate structural)")
    rsp = p.add_subparsers(dest="action", required=True)
    rsp.add_parser("init", help="crear sgconfig.yml + .agent/rules/<lenguaje>.yml y activar el gate structural")
    p.set_defaults(fn=cmd_rules)

    p = sp.add_parser("artifact", help="generar report.md de la tarea")
    asp = p.add_subparsers(dest="action", required=True)
    b = asp.add_parser("build")
    b.add_argument("task")
    b = asp.add_parser("published", help="registrar la URL del artifact publicado")
    b.add_argument("task")
    b.add_argument("url")
    p.set_defaults(fn=cmd_artifact)

    p = sp.add_parser("formal", help="research: verificar una prueba Lean 4 (lake build + #print axioms) para el veredicto")
    fsp = p.add_subparsers(dest="action", required=True)
    f = fsp.add_parser("check")
    f.add_argument("--task", required=True)
    f.add_argument("--project", required=True, help="directorio del proyecto lake")
    f.add_argument("--module", required=True, help="módulo raíz a importar (p. ej. PvsNP)")
    f.add_argument("--theorem", required=True, help="nombre completo del teorema que enuncia el resultado")
    f.add_argument("--timeout", type=int, default=3600)
    p.set_defaults(fn=cmd_formal)

    p = sp.add_parser("learn", help="base de conocimiento de errores")
    p.add_argument("--search")
    p.add_argument("--kind", choices=list(knowledge.KINDS))
    p.add_argument("--symptom")
    p.add_argument("--cause")
    p.add_argument("--fix")
    p.add_argument("--prevention")
    p.add_argument("--global", dest="global_", action="store_true", help="guardar en ~/.agentic-dev/knowledge (entre repos)")
    p.set_defaults(fn=cmd_learn)

    p = sp.add_parser("youtrack", help="integración YouTrack (issue por tarea, estados, comentarios)")
    ysp = p.add_subparsers(dest="action", required=True)
    y = ysp.add_parser("setup")
    y.add_argument("--url", required=True)
    y.add_argument("--project", required=True)
    y.add_argument("--token-env", default="YOUTRACK_TOKEN")
    ysp.add_parser("status")
    ysp.add_parser("off")
    ysp.add_parser("sync")
    y = ysp.add_parser("search")
    y.add_argument("text")
    y = ysp.add_parser("link")
    y.add_argument("task")
    y.add_argument("issue")
    p.set_defaults(fn=cmd_youtrack)

    p = sp.add_parser("install-hermes", help="registrar skills, plugin y bundle en Hermes (una vez por máquina)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--autonomy", choices=["full", "guarded"],
                   help="full: los agentes deciden todo salvo borrar BD/repo; guarded: vuelve a pedir aprobación")
    p.set_defaults(fn=cmd_install_hermes)

    p = sp.add_parser("install-claude", help="comandos /agentic-dev(-v1), subagentes reviewer y hooks en los perfiles de Claude Code")
    p.add_argument("--check", action="store_true", help="solo reportar diferencias (exit 1 si hay)")
    p.add_argument("--mcp", metavar="playwright,context7,firebase",
                   help="agregar servidores MCP (versiones fijadas, scope user, todos los perfiles); nunca reemplaza uno existente")
    p.add_argument("--otel", metavar="ENDPOINT|off",
                   help="exportar métricas/eventos de costo de Claude Code por OTLP http/protobuf (p. ej. "
                        "http://localhost:4318); `off` quita lo que agregó agentic-dev")
    p.set_defaults(fn=cmd_install_claude)

    p = sp.add_parser("costs", help="costo de Claude Code (ccusage) y de los workers, por día, sesión o tarea")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--task", help="costo atribuido a una tarea (escribe costs.md en sus artifacts)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_costs)
    p = sp.add_parser("env", help="ambientes temporales de una tarea (contenedores, bases, worktrees…): se borran al llegar a DONE")
    esp = p.add_subparsers(dest="action", required=True)
    e = esp.add_parser("add", help="registrar un ambiente que levantaste para la tarea")
    e.add_argument("task")
    e.add_argument("kind", choices=cleanup.KINDS)
    e.add_argument("ref", help="nombre del contenedor/red/proyecto compose/imagen (ya creado), PID vivo o ruta "
                                "absoluta dentro del temporal del sistema o de .agent/tmp (los volúmenes nunca se "
                                "borran)")
    e.add_argument("--keep", action="store_true", help="se usa después de la tarea: no borrarlo al cerrar")
    e.add_argument("--note")
    e = esp.add_parser("list")
    e.add_argument("task", nargs="?")
    e = esp.add_parser("clean", help="borrar ya los ambientes de la tarea")
    e.add_argument("task")
    e.add_argument("--all", action="store_true", help="incluye los marcados --keep")
    p.set_defaults(fn=cmd_env)
    p = sp.add_parser("clean", help="listar (y con --yes borrar) la basura: temporales, cuarentena vieja, imágenes y ramas")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_clean)
    sp.add_parser("doctor", help="verificar instalación").set_defaults(fn=cmd_doctor)
    p = sp.add_parser("where", help="ruta del framework, o de la SKILL.md de un rol (--skill orchestrator)")
    p.add_argument("--skill")
    p.set_defaults(fn=cmd_where)

    p = sp.add_parser("run", help="lanzar Hermes con el orquestador en el repo actual")
    p.add_argument("request")
    p.add_argument("--oneshot", action="store_true", help="no interactivo (hermes -z); el guard bloquea alto impacto")
    p.add_argument("--provider")
    p.add_argument("--model")
    p.add_argument("--usage-file")
    p.set_defaults(fn=cmd_run)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
