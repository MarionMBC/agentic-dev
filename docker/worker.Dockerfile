# Isolated agentic-dev worker: `agentic-dev claude --isolation docker`.
# The container sees only the repo (/work) and a throwaway Claude config dir; no host home, no host tokens.
# Base pinned by digest (Node 22.24.0: has the CVE-2026-111497 brotli fix, >= 22.23.4); claude-code pinned to a release >= 7 days old when chosen (2026-12).
FROM node:22.24.0-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
RUN apt-get update \
 && apt-get install -y --no-install-recommends git python3 ca-certificates ripgrep \
 && rm -rf /var/lib/apt/lists/*
RUN npm install -g @anthropic-ai/claude-code@2.1.337 && npm cache clean --force
USER node
WORKDIR /work
