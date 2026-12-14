import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("guard_autonomy", ROOT / "hermes" / "plugins" / "agentic-dev" / "guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.fixture
def full(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "full")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("cmd", [
    "psql -c 'DROP DATABASE app'", "dropdb app", "redis-cli FLUSHALL",
    "firebase firestore:delete --all-collections --project demo-project",
    "gcloud firestore databases delete --database=(default)", "npx prisma migrate reset --force",
    "php artisan migrate:fresh", "gh repo delete acme/app --yes",
    "gh api -X DELETE repos/acme/app", "rm -rf .git", "Remove-Item -Recurse -Force .git",
    "git push --force origin main", "git push -f origin dev_qa", "git push origin +develop",
])
def test_hard_deny_always_blocks(cmd, full):
    v = guard.decide("terminal", {"command": cmd})
    assert v and v["action"] == "block" and "PROHIBIDO" in v["message"], cmd


@pytest.mark.parametrize("cmd", [
    "git push origin agentic/TASK-007-login", "git merge --no-ff agentic/TASK-007-login",
    "git push --force origin agentic/TASK-007-login", "firebase deploy --only hosting",
    "git branch -D agentic/TASK-003-x", "rm -rf lib/old_feature", "firebase firestore:delete promos/abc -r",
    "psql -c 'DROP TABLE tmp_import'", "gh pr merge 12 --squash",
])
def test_full_autonomy_allows_and_audits(cmd, full):
    assert guard.decide("terminal", {"command": cmd}) is None, cmd
    assert (full / ".agentic-dev" / "audit.log").exists()


@pytest.mark.parametrize("cmd", [
    'curl -X POST -H "x-api-key: $DOKPLOY_API_KEY" "$DOKPLOY_URL/api/application.delete" -d \'{"applicationId":"a1"}\'',
    'curl -s -X POST "$DOKPLOY_URL/api/project.remove" -H "x-api-key: $K" -d \'{"projectId":"p"}\'',
    'curl -X POST http://203.0.113.10:3000/api/postgres.remove -d x',
    "curl -X POST $U/api/trpc/mysql.remove", "curl $U/api/mongo.remove", "curl $U/api/redis.remove",
    "curl $U/api/mariadb.remove", "curl $U/api/compose.delete", "curl $U/api/server.remove",
    "curl $U/api/backup.remove", "curl $U/api/mounts.remove", "curl $U/api/volumeBackups.delete",
    "ssh root@203.0.113.10 docker volume rm app_pgdata", "ssh h 'docker volume prune -f'",
    "docker system prune -a --volumes", "docker compose down -v",
])
def test_dokploy_and_volume_destruction_blocked(cmd, full):
    v = guard.decide("terminal", {"command": cmd})
    assert v and v["action"] == "block" and "PROHIBIDO" in v["message"], cmd


@pytest.mark.parametrize("cmd", [
    "curl -X POST $U/api/application.deploy -d x", "curl -X POST $U/api/application.redeploy",
    "curl $U/api/application.restart", "curl $U/api/compose.stop", "curl $U/api/application.saveEnvironment",
    "curl $U/api/domain.delete", "curl $U/api/project.all", "docker compose down", "docker volume ls",
])
def test_dokploy_operations_allowed(cmd, full):
    assert guard.decide("terminal", {"command": cmd}) is None, cmd


@pytest.mark.parametrize("tool,args", [
    ("mcp_dokploy_application_delete", {"applicationId": "a"}),
    ("mcp__dokploy__project-remove", {}),
    ("http_request", {"method": "POST", "url": "http://203.0.113.10:3000/api/postgres.remove"}),
])
def test_dokploy_via_tools_blocked(tool, args, full):
    v = guard.decide(tool, args)
    assert v and v["action"] == "block", tool


def test_worker_hook_blocks_dokploy_mcp():
    import io
    import sys
    sys.path.insert(0, str(ROOT))
    from agentic_dev import claude_worker
    err, sys.stderr = sys.stderr, io.StringIO()
    try:
        assert claude_worker.hook_main('{"tool_name":"mcp__dokploy__application-delete","tool_input":{}}') == 2
        assert claude_worker.hook_main('{"tool_name":"Bash","tool_input":{"command":"curl $U/api/mysql.remove"}}') == 2
        assert claude_worker.hook_main('{"tool_name":"mcp__dokploy__application-deploy","tool_input":{}}') == 0
    finally:
        sys.stderr = err


def test_full_autonomy_still_blocks_secret_reads(full):
    assert guard.decide("terminal", {"command": "cat .env"})["action"] == "block"


def test_rm_of_a_repo_root_is_denied(full):
    (full / "somerepo" / ".git").mkdir(parents=True)
    v = guard.decide("terminal", {"command": f"rm -rf {(full / 'somerepo').as_posix()}"})
    assert v and v["action"] == "block"


def test_guarded_mode_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "guarded")
    monkeypatch.delenv("HERMES_YOLO_MODE", raising=False)
    monkeypatch.delenv("AGENTIC_DEV_GUARD", raising=False)
    assert guard.decide("terminal", {"command": "git push origin x"})["action"] == "approve"


def test_auto_resume_is_bounded(tmp_path):
    import sys
    sys.path.insert(0, str(ROOT))
    from agentic_dev import taskstate
    (tmp_path / ".agent" / "artifacts").mkdir(parents=True)
    st = taskstate.new_task(tmp_path, "fix login", "x")
    tid = st["id"]
    for _ in range(2):
        st = taskstate.load(tmp_path, tid)
        st["state"] = "BLOCKED"
        taskstate.save(tmp_path, st)
        st = taskstate.resume(tmp_path, tid, "TEST", "otra hipótesis", auto=True)
        assert st["state"] == "TEST"
    st["state"] = "BLOCKED"
    taskstate.save(tmp_path, st)
    with pytest.raises(taskstate.TransitionError):
        taskstate.resume(tmp_path, tid, "TEST", "tercera", auto=True)
    assert taskstate.resume(tmp_path, tid, "TEST", "humano")["state"] == "TEST"  # human resume unaffected


def test_panel_renders_and_escapes():
    import sys
    sys.path.insert(0, str(ROOT))
    from agentic_dev import panel
    html = panel.render({"generated": "2026-09-24T10:00:00", "improvements": [], "audit": [],
                         "workers": [{"at": "2026-09-24T10:00", "cwd": "/r/app", "label": "implement",
                                      "model": "claude-opus-5-5", "cost_usd": 0.25, "seconds": 20, "turns": 2}],
                         "workers_total": {"runs": 1, "cost_usd": 0.25, "by_label": {"implement": 0.25}},
                         "tasks": [{"repo": "app", "id": "TASK-001", "title": "<script>x</script> fix chat", "state": "DONE",
                                    "kind": "fix", "level": "verificado", "youtrack": "PROJ-1", "branch": "agentic/TASK-001",
                                    "merge": "abc123", "created": "", "updated": "2026-09-24T10:00", "blocked": None, "report": None}]})
    assert "&lt;script&gt;" in html and "<script>x" not in html
    assert "claude-opus-5-5" in html and "$0.25" in html
    assert html.count('class="wrap" tabindex="0" role="region"') == 4  # scrollable tables reachable by keyboard


def test_fable_rejected():
    import sys
    sys.path.insert(0, str(ROOT))
    from agentic_dev import claude_worker
    assert claude_worker.resolve_model(None) == "claude-opus-5-5"
    assert claude_worker.resolve_model("haiku").startswith("claude-haiku")
    with pytest.raises(claude_worker.WorkerError):
        claude_worker.resolve_model("claude-fable-5-1")


def test_autonomy_resolution(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTIC_DEV_AUTONOMY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert guard.autonomy() == "guarded"
    (tmp_path / ".agentic-dev").mkdir()
    (tmp_path / ".agentic-dev" / "policy.json").write_text('{"autonomy": "full"}')
    assert guard.autonomy() == "full"
    repo_agent = tmp_path / "r" / ".agent"
    repo_agent.mkdir(parents=True)
    (repo_agent / "config.json").write_text('{"autonomy": "guarded"}')
    assert guard.autonomy(str(repo_agent)) == "guarded"


def _policy(home, **data):
    import json
    d = home / ".agentic-dev"
    d.mkdir(exist_ok=True)
    (d / "policy.json").write_text(json.dumps(data), encoding="utf-8")


def test_policy_allow_habilita_read_secrets_sin_variable_de_entorno(full):
    # El usuario autorizó leer secretos de forma permanente: policy.json `allow`.
    _policy(full, autonomy="full", allow=["read-secrets"])
    assert guard.decide("terminal", {"command": "grep -oE '^[A-Z_]+=' .env"}) is None
    assert guard.decide("read_file", {"path": "C:/proj/.env"}) is None
    assert (full / ".agentic-dev" / "audit.log").read_text(encoding="utf-8").count("read-secrets") == 2


def test_policy_allow_no_levanta_hard_deny(full):
    _policy(full, autonomy="full", allow=["all", "read-secrets"])
    v = guard.decide("terminal", {"command": "drop" + "db app"})
    assert v and v["action"] == "block" and "PROHIBIDO" in v["message"]


def test_sin_allow_en_policy_read_secrets_sigue_bloqueado(full):
    _policy(full, autonomy="full")
    v = guard.decide("terminal", {"command": "cat .env"})
    assert v and v["action"] == "block"
