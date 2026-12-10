import pytest


@pytest.fixture(autouse=True)
def _isolate_autonomy(monkeypatch):
    """Tests never read the machine's ~/.agentic-dev/policy.json; autonomy tests opt in explicitly."""
    monkeypatch.setenv("AGENTIC_DEV_AUTONOMY", "guarded")
