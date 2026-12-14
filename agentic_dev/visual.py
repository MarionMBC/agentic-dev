"""Visual QA driver: optionally start the dev server, capture evidence with Playwright, tear down."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

from . import quality
from .util import redact

ANSI = re.compile(r"\[[0-9;]*[A-Za-z]")
VISUAL_DIR = Path(os.environ.get("AGENTIC_DEV_VISUAL_DIR") or Path(__file__).resolve().parent.parent / "visual")


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - local dev URL
            return r.status < 500
    except Exception as e:
        return getattr(e, "code", 0) and e.code < 500


def _kill_tree(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        os.killpg(os.getpgid(p.pid), signal.SIGTERM)


def capture(root: Path, out_dir: Path, url: str | None, label: str, paths: list[str], viewports: list[str],
            dev_command: str | None = None, start: bool = False, ready_timeout: int = 120, full: bool = False,
            selector: str | None = None, a11y: str = "report", lighthouse: str = "off",
            lighthouse_min: dict | None = None) -> dict:
    server = None
    log_path = out_dir / f"{label}-devserver.log"
    info: dict = {"label": label, "started_server": False}
    try:
        if start and dev_command and url and _reachable(url):
            # something already answers there: may be ANOTHER app on the same port — say so in the evidence
            info["warning"] = f"{url} ya respondía antes de arrancar: se usó el servidor existente (confirmar que es esta app)"
        if start and dev_command and (not url or not _reachable(url)):
            logf = open(log_path, "w", encoding="utf-8", errors="replace")
            kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            server = subprocess.Popen(dev_command, cwd=root, shell=True, stdout=logf, stderr=subprocess.STDOUT,
                                      env={**os.environ, "BROWSER": "none", "CI": "1"}, **kw)
            info["started_server"] = True
            deadline = time.time() + ready_timeout
            while time.time() < deadline:
                if not url:  # learn URL from the dev server log (Vite/Next/CRA/Angular print it)
                    txt = ANSI.sub("", log_path.read_text(encoding="utf-8", errors="replace"))
                    m = re.search(r"https?://(localhost|127\.0\.0\.1|\[::1\]):\d+[^\s\x1b]*", txt)
                    if m:
                        url = m.group(0).rstrip("/")
                if url and _reachable(url):
                    break
                if server.poll() is not None:
                    break
                time.sleep(1.5)
        if not url or not _reachable(url):
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:] if log_path.exists() else ""
            return {**info, "ok": False, "error": f"app no alcanzable ({url or 'URL desconocida'})", "server_log_tail": redact(tail)}
        cmd = ["node", str(VISUAL_DIR / "shot.mjs"), "--url", url, "--out", str(out_dir), "--label", label,
               "--paths", ",".join(paths), "--viewports", ",".join(viewports)]
        if full:
            cmd.append("--full")
        if selector:
            cmd += ["--selector", selector]
        if a11y in ("report", "strict", "off"):
            cmd += ["--a11y", a11y]
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        try:
            summary = json.loads(p.stdout.strip().splitlines()[-1])
        except Exception:
            summary = {"ok": False, "error": redact((p.stdout + p.stderr)[-1500:])}
        if lighthouse in ("report", "strict") and summary.get("pages"):
            _lighthouse(url, out_dir, label, summary, lighthouse, lighthouse_min)
        return {**info, "url": url, **summary}
    finally:
        if server:
            _kill_tree(server)


def _lighthouse(url: str, out_dir: Path, label: str, summary: dict, mode: str, minimums: dict | None) -> None:
    """Lighthouse once per (path, form factor) while the app is still up; scores go on each page of the summary."""
    chrome = quality.chromium_path(VISUAL_DIR)
    done: dict[tuple[str, bool], dict] = {}
    for pg in summary["pages"]:
        desktop = pg.get("vp") == "desktop"
        key = (pg["path"], desktop)
        if key not in done:
            slug = re.sub(r"[^\w-]+", "_", pg["path"].strip("/")) or "root"
            out_json = out_dir / f"{label}-lighthouse-{'desktop' if desktop else 'mobile'}-{slug}.json"
            done[key] = quality.lighthouse_run(url.rstrip("/") + pg["path"], out_json, desktop, chrome)
        lh = done[key]
        pg["lighthouse"] = lh
        if mode == "strict":
            fails = [lh["error"]] if lh.get("error") else quality.lighthouse_failures(lh.get("scores") or {}, minimums)
            if fails:
                pg["ok"] = False
                pg["lighthouseFail"] = fails
                summary["ok"] = False


def _lh_cell(pg: dict) -> str:
    lh = pg.get("lighthouse")
    if not lh:
        return "-"
    if lh.get("error") and not lh.get("scores"):
        return "ERROR"
    sc = lh.get("scores") or {}
    return "/".join("-" if sc.get(c) is None else str(round(sc[c] * 100)) for c in quality.LIGHTHOUSE_CATEGORIES)


def visual_markdown(results: list[dict]) -> str:
    lines = ["# Visual QA", ""]
    for r in results:
        lines += [f"## {r['label']} — {'OK' if r.get('ok') else 'CON PROBLEMAS'}", "", f"URL: `{r.get('url', '-')}`", ""]
        if r.get("error"):
            lines += [f"Error: {r['error']}", ""]
        if r.get("pages"):
            lh = any(pg.get("lighthouse") for pg in r["pages"])
            lines += ["| Viewport | Ruta | OK | Console err | Page err | HTTP err | Overflow H | A11y graves/total | "
                      + ("Lighthouse P/A/BP/SEO | " if lh else "") + "Screenshot |",
                      "|---|---|---|---|---|---|---|---|" + ("---|" if lh else "") + "---|"]
            for pg in r["pages"]:
                a11y_cell = ("ERROR axe" if pg.get("a11yError")
                             else str(pg.get("a11ySerious", "-")) + "/" + str(pg.get("a11yTotal", "-")))
                lh_cell = f"{_lh_cell(pg)} | " if lh else ""
                lines.append(f"| {pg['vp']} | {pg['path']} | {'✓' if pg['ok'] else '✗'} | {pg['consoleErrors']} | {pg['pageErrors']} | "
                             f"{pg['httpErrors']} | {pg['overflow']} | {a11y_cell} | {lh_cell}"
                             f"{pg.get('shot') or pg.get('navErr')} |")
            lines.append("")
            for pg in r["pages"]:
                if pg.get("lighthouseFail"):
                    lines.append(f"- Lighthouse {pg['vp']} {pg['path']}: {'; '.join(pg['lighthouseFail'])}")
            if any(pg.get("lighthouseFail") for pg in r["pages"]):
                lines.append("")
    lines += ["Detalle completo (mensajes de consola, requests fallidas, violaciones axe-core WCAG 2.1 AA) en "
              "`screenshots/*-visual-report.json`. A11y: `visual.a11y` = report (defecto) | strict (graves bloquean) | off. "
              "Lighthouse (`visual.lighthouse` = off por defecto | report | strict, umbrales en `visual.lighthouse_min`): "
              "scores 0–100, reporte completo en `screenshots/*-lighthouse-*.json`.", ""]
    return "\n".join(lines)
