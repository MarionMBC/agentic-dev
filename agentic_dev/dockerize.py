"""Docker integration. Principle: adapt what exists, add only an agent tools service.

- Never rewrites an existing Dockerfile/compose of the project.
- Always offers `.agent/docker/compose.agent.yml`: the agentic-dev toolbox image mounting the repo,
  so gates/security/visual run reproducibly regardless of the host.
- Project app containers are only *proposed* (written under .agent/docker/proposed/) when the repo has none.
"""
from __future__ import annotations

from pathlib import Path

COMPOSE_AGENT = """# Generado por agentic-dev. Servicio de herramientas del agente (no reemplaza el Docker del proyecto).
# Uso: docker compose -f .agent/docker/compose.agent.yml run --rm agent gates
#      docker compose -f .agent/docker/compose.agent.yml run --rm agent security
services:
  agent:
    image: agentic-dev:latest
    working_dir: /workspace
    volumes:
      - ../..:/workspace
      # los .env del proyecto NO se montan por separado ni se copian a la imagen
    environment:
      - CI=1
      # passthrough: el valor se toma del host al ejecutar; nunca queda en la imagen ni en este archivo
      - YOUTRACK_TOKEN
    network_mode: host   # para que Visual QA alcance el dev server del host (Linux). En Docker Desktop usar host.docker.internal
{extra}"""

NODE_DOCKERFILE = """# PROPUESTA agentic-dev — revisar antes de adoptar. Multi-stage, usuario no root.
FROM node:22-alpine AS deps
WORKDIR /app
COPY package*.json pnpm-lock.yaml* yarn.lock* ./
RUN {install}

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN {build}

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production
COPY --from=build /app ./
USER node
CMD ["npm", "start"]
"""

PY_DOCKERFILE = """# PROPUESTA agentic-dev — revisar antes de adoptar.
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY . .
RUN uv sync --frozen || pip install --no-cache-dir -r requirements.txt
RUN useradd -m app
USER app
CMD ["python", "-m", "app"]
"""

DOCKERIGNORE = """.git
node_modules
.venv
dist
build
.env
.env.*
!.env.example
.agent/artifacts
.agent/reports
coverage
"""


def plan_docker(root: Path, disc: dict, propose_app: bool = False) -> dict:
    out = root / ".agent" / "docker"
    out.mkdir(parents=True, exist_ok=True)
    actions = []
    extra = ""
    if disc["docker"]["compose"]:
        actions.append(f"compose existente respetado: {', '.join(disc['docker']['compose'])} (usar con -f junto a compose.agent.yml si el agente necesita los servicios)")
    (out / "compose.agent.yml").write_text(COMPOSE_AGENT.format(extra=extra), encoding="utf-8")
    actions.append("escrito .agent/docker/compose.agent.yml")
    if not disc["docker"]["dockerfiles"] and propose_app:
        prop = out / "proposed"
        prop.mkdir(exist_ok=True)
        if "package.json" in disc["manifests"]:
            c = disc["commands"]
            (prop / "Dockerfile").write_text(NODE_DOCKERFILE.format(install=c.get("install", "npm ci"),
                                                                    build=c.get("build", "true")), encoding="utf-8")
        elif any(m in disc["manifests"] for m in ("pyproject.toml",)) or any(m.startswith("requirements") for m in disc["manifests"]):
            (prop / "Dockerfile").write_text(PY_DOCKERFILE, encoding="utf-8")
        (prop / ".dockerignore").write_text(DOCKERIGNORE, encoding="utf-8")
        actions.append("propuesta de Dockerfile en .agent/docker/proposed/ (no aplicada)")
    elif disc["docker"]["dockerfiles"]:
        actions.append(f"Dockerfile(s) existentes respetados: {', '.join(disc['docker']['dockerfiles'])}")
        if not disc["docker"]["dockerignore"]:
            actions.append("AVISO: falta .dockerignore — riesgo de copiar .env/node_modules a la imagen")
    return {"actions": actions}
