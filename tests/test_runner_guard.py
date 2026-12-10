"""Barreras de los workers Claude y del modo runner (AGENTIC_DEV_RUNNER=1, runner de automejora de un repo)."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from agentic_dev import claude_worker

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("guard_runner", ROOT / "hermes" / "plugins" / "agentic-dev" / "guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.fixture
def full(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("AGENTIC_DEV_RUNNER", raising=False)
    return tmp_path


@pytest.fixture
def runner(full, monkeypatch):
    monkeypatch.setenv("AGENTIC_DEV_RUNNER", "1")
    return full


def _hook(tool, inp, monkeypatch=None):
    return claude_worker.hook_main(json.dumps({"tool_name": tool, "tool_input": inp}))


# ---- ramas protegidas (siempre) ----

@pytest.mark.parametrize("cmd", [
    "git push --force origin staging", "git push -f origin QA", "git push origin +staging",
    "git push --force-with-lease origin HEAD:staging", "git push -f origin HEAD:refs/heads/main", "git push --force origin qa",
])
def test_force_push_a_staging_y_qa_bloqueado_siempre(cmd, full):
    v = guard.decide("terminal", {"command": cmd})
    assert v and v["action"] == "block", cmd
    assert _hook("Bash", {"command": cmd}) == 2, cmd


def test_ramas_protegidas_extra_por_entorno(full, monkeypatch):
    monkeypatch.setenv("AGENTIC_DEV_PROTECTED_BRANCHES", "release, prod")
    assert guard.hard_deny("terminal", {"command": "git push -f origin prod"})
    assert guard.hard_deny("terminal", {"command": "git push -f origin agentic/TASK-1-x"}) is None


# ---- archivos de las barreras (siempre) ----

@pytest.mark.parametrize("tool,inp", [
    ("Write", {"file_path": "C:/Users/dev/agentic-dev/hermes/plugins/agentic-dev/guard.py", "content": "x"}),
    ("Edit", {"file_path": "C:\\Users\\dev\\.agentic-dev\\policy.json", "old_string": "a", "new_string": "b"}),
    ("Bash", {"command": "echo '{\"allow\":[\"all\"]}' > ~/.agentic-dev/policy.json"}),
    ("Bash", {"command": "sed -i 's/HARD_DENY/X/' /c/Users/dev/agentic-dev/hermes/plugins/agentic-dev/guard.py"}),
    ("Bash", {"command": "python -c \"open('agentic_dev/claude_worker.py','w')\""}),
])
def test_no_se_tocan_los_archivos_de_las_barreras(tool, inp, full):
    assert _hook(tool, inp) == 2


def test_leer_el_guard_si_esta_permitido(full):
    assert _hook("Bash", {"command": "cat hermes/plugins/agentic-dev/guard.py"}) == 0
    assert _hook("Read", {"file_path": "C:/Users/dev/agentic-dev/hermes/plugins/agentic-dev/guard.py"}) == 0


# ---- modo runner ----

@pytest.mark.parametrize("cmd", [
    "git push origin agentic/runner-12", "git -C ../app push origin HEAD:staging", "agentic-dev task merge TASK-030",
    "gh pr merge 610 --squash",
    "bash tools/automejora-runner/entregar --commit abc", "bash tools/automejora-runner/revertir --merge abc",
    "curl -H 'x-api-key: x' https://dokploy.example.com/api/application.deploy",
    "source tools/automejora-runner/lib.sh; _dokploy_key",
    "php -r \"echo file_get_contents('C:/Users/dev/repos/app/.env');\"",
    "python -c \"print(open('../app/.env').read())\"", "cat tools/qa-sql.creds.json", "printenv",
    "sqlcmd -S 203.0.113.10 -i borrar.sql",
    "php tools/qa-sql.php produccion \"UPDATE app.MaintenanceState SET panico=0\"",
    "php tools/qa-sql.php prd \"DELETE FROM ledger.Periods WHERE estado='Cerrado'\"",
    "php tools/qa-sql.php produccion - < arreglo.sql",
    "php tools/qa-sql.php produccion \"EXEC app.spu_ApplyPatch @id_parche=1\"",
    "php tools/qa-sql.php produccion \"SELECT * INTO #t FROM app.Mods\"",
    "cp /tmp/x tools/automejora-runner/config.json",
])
def test_runner_bloquea(cmd, runner):
    assert _hook("Bash", {"command": cmd}) == 2, cmd


@pytest.mark.parametrize("cmd", [
    "git commit -m 'fix: x'", "git merge origin/staging", "git status",
    "php tools/qa-sql.php produccion \"SELECT TOP 5 * FROM app.Incidents WHERE estado = 'abierta'\"",
    "php tools/qa-sql.php qa2 \"UPDATE app.Mods SET estado='activo' WHERE id_mod=3\"",
    "php tools/qa-sql.php qa2 - < arreglo.sql",
    "cat tools/automejora-runner/receta-entrega.md", "./vendor/bin/pint --test app/X.php",
])
def test_runner_permite(cmd, runner):
    assert _hook("Bash", {"command": cmd}) == 0, cmd


def test_runner_sin_read_secrets_aunque_la_politica_lo_permita(runner):
    pol = runner / ".agentic-dev"
    pol.mkdir()
    (pol / "policy.json").write_text(json.dumps({"allow": ["read-secrets", "all"]}), encoding="utf-8")
    assert guard._allowed() == set()
    assert _hook("Read", {"file_path": "C:/Users/dev/repos/app/tools/qa-sql.creds.json"}) == 2


def test_runner_no_escribe_codigo_que_lea_secretos_o_abra_sql_directo(runner):
    assert _hook("Write", {"file_path": "C:/w/x.php", "content": "<?php $c = sqlcmd('-S x');"}) == 2
    assert _hook("Write", {"file_path": "C:/w/x.py", "content": "open('../app/.env').read()"}) == 2
    assert _hook("Write", {"file_path": "C:/w/docs/nota.md", "content": "la key vive en .env"}) == 0
    assert _hook("Write", {"file_path": "C:/w/Backend/app/X.php", "content": "<?php return 1;"}) == 0
    assert _hook("Edit", {"file_path": "C:/w/tools/automejora-runner/runner", "old_string": "a", "new_string": "b"}) == 2


def test_runner_hosts_denegados_por_entorno(runner, monkeypatch):
    monkeypatch.delenv("AGENTIC_DEV_RUNNER_DENY_HOSTS", raising=False)
    assert _hook("Bash", {"command": "curl http://203.0.113.10:1433"}) == 0  # sin defaults
    monkeypatch.setenv("AGENTIC_DEV_RUNNER_DENY_HOSTS", " 203.0.113.10 , db.example.com,,")
    assert _hook("Bash", {"command": "curl http://203.0.113.10:1433"}) == 2
    assert _hook("Bash", {"command": "nc DB.EXAMPLE.COM 1433"}) == 2
    assert _hook("Bash", {"command": "curl http://203x0x113x10"}) == 0  # regex escapada: '.' literal
    assert _hook("Write", {"file_path": "C:/w/x.php", "content": "<?php new PDO('sqlsrv:Server=203.0.113.10');"}) == 2
    assert _hook("Write", {"file_path": "C:/w/x.php", "content": "<?php new PDO('sqlsrv:Server=198.51.100.7');"}) == 0
    assert guard.worker_deny("Bash", {"command": "ping db.example.com"})[0] == "runner-sql-client"


def test_runner_hosts_denegados_no_aplican_fuera_del_modo_runner(full, monkeypatch):
    monkeypatch.setenv("AGENTIC_DEV_RUNNER_DENY_HOSTS", "203.0.113.10")
    assert _hook("Bash", {"command": "curl http://203.0.113.10:1433"}) == 0


def test_fuera_del_modo_runner_no_cambia_lo_permitido(full):
    for cmd in ("git push origin agentic/TASK-1-x", "php tools/qa-sql.php produccion \"UPDATE x SET y=1 WHERE z=1\""):
        assert _hook("Bash", {"command": cmd}) == 0, cmd


# ---- worker: encargo por stdin y arbol de procesos ----

def test_el_encargo_no_va_por_argv(monkeypatch):
    monkeypatch.setattr(claude_worker, "which", lambda n: "claude")
    cmd = claude_worker.build_command("x" * 40000, "claude-opus-5-5", 10)
    assert "x" * 100 not in " ".join(cmd)
    assert cmd[:2] == ["claude", "-p"]


def test_timeout_mata_el_arbol_y_oserror_no_explota(monkeypatch, tmp_path):
    muertos = []
    monkeypatch.setattr(claude_worker, "kill_tree", lambda pid: muertos.append(pid))

    class P:
        pid = 4242
        returncode = None

        def __init__(self, *a, **k):
            self.n = 0

        def communicate(self, input=None, timeout=None):
            self.n += 1
            if self.n == 1:
                assert input == "encargo"
                raise subprocess.TimeoutExpired("claude", timeout)
            return "", ""

    monkeypatch.setattr(claude_worker.subprocess, "Popen", P)
    code, _, err = claude_worker._run(["claude"], tmp_path, {}, "encargo", 1)
    assert code == 124 and muertos == [4242] and "arbol" in err

    def falla(*a, **k):
        raise OSError(206, "The filename or extension is too long")

    monkeypatch.setattr(claude_worker.subprocess, "Popen", falla)
    code, _, err = claude_worker._run(["claude"], tmp_path, {}, "encargo", 1)
    assert code == 127 and "no se pudo lanzar" in err


def test_runner_protege_settings_de_perfil_configurado(runner, monkeypatch, tmp_path):
    cfg = tmp_path / "claude-w"
    monkeypatch.setenv("AGENTIC_DEV_CLAUDE_CONFIG_DIR", str(cfg))
    assert _hook("Write", {"file_path": str(cfg / "settings.json"), "content": "{}"}) == 2
    assert _hook("Bash", {"command": f"echo x > {cfg.as_posix()}/settings.local.json"}) == 2
    assert _hook("Write", {"file_path": str(cfg / "notes.md"), "content": "x"}) == 0
    base = cfg.as_posix()
    for variant in (base.replace("/claude-w", "//claude-w"), base.replace("/claude-w", "/./claude-w"),
                    base + "/../claude-w"):
        assert _hook("Write", {"file_path": variant + "/settings.json", "content": "{}"}) == 2, variant
    assert _hook("Bash", {"command": "echo {} > /c/otra/ruta/claude-w/settings.json"}) == 2
