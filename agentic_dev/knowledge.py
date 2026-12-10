"""Error knowledge base: append only reusable, deduplicated entries; search before debugging."""
from __future__ import annotations

import re
from pathlib import Path

from .util import redact, today

KINDS = {"common": "common-errors.md", "framework": "framework-errors.md",
         "security": "security-patterns.md", "debugging": "debugging-patterns.md"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def learn(root: Path, kind: str, symptom: str, cause: str, fix: str, prevention: str = "", scope: str = "repo",
          global_dir: Path | None = None) -> tuple[Path, str]:
    base = (global_dir if scope == "global" and global_dir else root / ".agent" / "knowledge")
    p = base / KINDS[kind]
    p.parent.mkdir(parents=True, exist_ok=True)
    text = p.read_text(encoding="utf-8") if p.exists() else f"# {KINDS[kind][:-3]}\n"
    key = _norm(symptom)[:120]
    if key and key in _norm(text):
        return p, "duplicate"
    entry = (f"\n## {redact(symptom)[:140]}\n\n- **Fecha:** {today()}\n- **Síntoma:** `{redact(symptom)}`\n"
             f"- **Causa raíz:** {redact(cause)}\n- **Fix:** {redact(fix)}\n" + (f"- **Prevención:** {redact(prevention)}\n" if prevention else ""))
    p.write_text(text.rstrip() + "\n" + entry, encoding="utf-8")
    return p, "added"


def search(root: Path, query: str, global_dir: Path | None = None, limit: int = 8) -> list[dict]:
    terms = [t for t in _norm(query).split() if len(t) > 2]
    hits = []
    dirs = [root / ".agent" / "knowledge"] + ([global_dir] if global_dir else [])
    for d in dirs:
        if not d or not d.exists():
            continue
        for f in d.glob("*.md"):
            for block in re.split(r"\n(?=## )", f.read_text(encoding="utf-8")):
                if not block.startswith("## "):
                    continue
                nb = _norm(block)
                score = sum(nb.count(t) for t in terms)
                if score:
                    hits.append({"file": str(f), "score": score, "entry": block.strip()[:1200]})
    return sorted(hits, key=lambda h: -h["score"])[:limit]
