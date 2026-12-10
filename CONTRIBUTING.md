# Contributing to agentic-dev

Thanks for your interest! Issues and pull requests are welcome, in English or Spanish.

## Development setup

```bash
git clone <your fork URL> agentic-dev
cd agentic-dev
pip install -e . pytest        # or: uv tool install --editable .
pytest -q
```

## Guidelines

- Keep changes small and focused; one concern per pull request.
- Every behaviour change needs a test in `tests/`. The suite must stay green on Windows and Linux.
- Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
- Do not weaken the guard (`hermes/plugins/agentic-dev/guard.py`) or the state machine limits without
  discussing it in an issue first: they are the safety net for unattended agents.
- Never commit secrets, real hostnames/IPs, customer names or personal paths. Configuration goes through
  environment variables (see the README).
- Skills (`hermes/skills/**/SKILL.md`) are prompts: when adding a pitfall, keep the technical lesson and
  describe the project generically.

## Reporting security issues

Please do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).
