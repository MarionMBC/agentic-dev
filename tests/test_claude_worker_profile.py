from pathlib import Path

from agentic_dev.claude_worker import CLAUDE_PROFILE_DIR, claude_profile_dir, worker_env


def test_por_defecto_usa_claudecp():
    env = worker_env({"PATH": "x"})
    assert env["CLAUDE_CONFIG_DIR"] == str(CLAUDE_PROFILE_DIR)
    assert env["AGENTIC_DEV_AUTONOMY"] == "full"


def test_perfil_claude_quita_config_dir_aunque_venga_heredado():
    env = worker_env({"CLAUDE_CONFIG_DIR": "C:/Users/x/.claude-otros", "AGENTIC_DEV_CLAUDE_PROFILE": " Claude "})
    assert "CLAUDE_CONFIG_DIR" not in env


def test_valor_desconocido_cae_en_claudecp():
    env = worker_env({"AGENTIC_DEV_CLAUDE_PROFILE": "otro"})
    assert env["CLAUDE_CONFIG_DIR"] == str(CLAUDE_PROFILE_DIR)


def test_config_dir_por_entorno():
    assert claude_profile_dir({"AGENTIC_DEV_CLAUDE_CONFIG_DIR": "/opt/claude-cfg"}) == Path("/opt/claude-cfg")
    assert claude_profile_dir({"AGENTIC_DEV_CLAUDE_CONFIG_DIR": "~/perfil"}) == Path.home() / "perfil"


def test_config_dir_default_compatible():
    assert claude_profile_dir({}) == Path.home() / ".claude-otros"
    assert claude_profile_dir({"AGENTIC_DEV_CLAUDE_CONFIG_DIR": "  "}) == Path.home() / ".claude-otros"
