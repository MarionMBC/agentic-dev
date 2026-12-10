# agentic-dev toolbox: reproducible runner for quality gates, security scans and visual QA.
# Node + Chromium (Playwright) + Python/uv + gitleaks + osv-scanner + trivy + semgrep + agentic-dev CLI.
# Build:  docker build -t agentic-dev:latest -f docker/Dockerfile .
FROM mcr.microsoft.com/playwright:v1.62.1-noble

ARG GITLEAKS_VERSION=8.28.0
ARG OSV_VERSION=2.6.0
ARG TRIVY_VERSION=0.74.0

# Tools live under /opt (not /root) so the unprivileged runtime user can execute them.
ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_TOOL_DIR=/opt/uv-tools \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    AGENTIC_DEV_VISUAL_DIR=/opt/agentic-dev/visual \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv git curl ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*

RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh \
    && curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
       | tar -xz -C /usr/local/bin gitleaks \
    && curl -fsSL -o /usr/local/bin/osv-scanner "https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_amd64" \
    && chmod +x /usr/local/bin/osv-scanner \
    && curl -fsSL "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
       | tar -xz -C /usr/local/bin trivy \
    && uv tool install semgrep

WORKDIR /opt/agentic-dev
COPY pyproject.toml README.md ./
COPY agentic_dev ./agentic_dev
COPY visual ./visual
RUN uv tool install . \
    && (cd visual && (npm ci --omit=dev --no-audit --no-fund || npm install --no-audit --no-fund)) \
    && chmod -R a+rX /opt/uv-tools /opt/agentic-dev \
    && (chmod -R a+rX /opt/uv-python 2>/dev/null || true)

# Never run as root inside the mounted repo. Semgrep/trivy caches go to the user's home.
USER pwuser
ENV HOME=/home/pwuser
WORKDIR /workspace
ENTRYPOINT ["tini", "--", "agentic-dev"]
CMD ["--help"]
