"""Visual QA driver: optionally start the dev server, capture evidence with Playwright, tear down."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import quality
from .util import kill_tree, redact

ANSI = re.compile(r"\[[0-9;]*[A-Za-z]")
VISUAL_DIR = Path(os.environ.get("AGENTIC_DEV_VISUAL_DIR") or Path(__file__).resolve().parent.parent / "visual")


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - local dev URL
            return r.status < 500
    except Exception as e:
        return getattr(e, "code", 0) and e.code < 500


def _listening() -> set[int]:
    """TCP ports already taken before the dev server starts (empty if the system does not tell)."""
    try:
        txt = subprocess.run(["netstat", "-an"], capture_output=True, text=True, errors="replace", timeout=20).stdout
        return {int(m.group(1)) for ln in txt.splitlines() if re.search(r"LISTEN|\s(0\.0\.0\.0|\[::\]):0\s", ln)  # translated on some systems
                and (m := re.search(r"[:.](\d+)\s", ln))}
    except (OSError, subprocess.TimeoutExpired):
        pass
    ports = set()
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):  # Linux without net-tools
        try:
            rows = [ln.split() for ln in Path(f).read_text().splitlines()[1:]]
        except OSError:
            continue
        ports |= {int(r[1].rsplit(":", 1)[1], 16) for r in rows if r[3] == "0A"}
    return ports


def with_server(root: Path, out_dir: Path, label: str, url: str | None, dev_command: str | None, start: bool, run,
                ready_timeout: int = 120, existing: str | None = None, strict: bool = True) -> tuple[dict, dict]:
    """Make sure the app answers (starting `dev_command` if asked), call `run(url)`, tear the server down.
    Returns (info, result). `strict`: a server this run did not start is only accepted with a reason in `existing`,
    because it may be another app or an old build."""
    server = None
    learned = not url
    taken: set[int] = set()
    log_path = out_dir / f"{label}-devserver.log"
    info: dict = {"started_server": False}
    try:
        up = bool(url) and bool(_reachable(url))
        if up and strict and not existing:
            return info, {"ok": False, "usage": True, "error": f"{url} ya respondía antes de arrancar: puede ser otra app o un build "
                          "viejo. Apágalo y usa --start, o declara --existing \"<cómo sabes que sirve este código>\""}
        if up and strict:
            info["existing_server"] = existing
        elif up and start and dev_command:
            # something already answers there: may be ANOTHER app on the same port — say so in the evidence
            info["warning"] = f"{url} ya respondía antes de arrancar: se usó el servidor existente (confirmar que es esta app)"
        if start and dev_command and not up:
            taken = _listening() if learned and strict else set()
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
                time.sleep(0.5)
        if not url or not _reachable(url):
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:] if log_path.exists() else ""
            return info, {"ok": False, "error": f"app no alcanzable ({url or 'URL desconocida'})", "server_log_tail": redact(tail)}
        if learned and strict and (urllib.parse.urlsplit(url).port in taken or server.poll() is not None):
            return info, {"ok": False, "usage": True, "error": f"{url} lo anunció dev_command, pero ese puerto ya estaba ocupado "
                          "o el proceso terminó: responde otro servidor. Apágalo o fija `visual.base_url`"}
        info["url"] = url
        return info, run(url)
    finally:
        if server:
            kill_tree(server)
            logf.close()


def capture(root: Path, out_dir: Path, url: str | None, label: str, paths: list[str], viewports: list[str],
            dev_command: str | None = None, start: bool = False, ready_timeout: int = 120, full: bool = False,
            selector: str | None = None, a11y: str = "report", lighthouse: str = "off",
            lighthouse_min: dict | None = None) -> dict:
    def run(live: str) -> dict:
        cmd = ["node", str(VISUAL_DIR / "shot.mjs"), "--url", live, "--out", str(out_dir), "--label", label,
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
            _lighthouse(live, out_dir, label, summary, lighthouse, lighthouse_min)
        return summary

    info, res = with_server(root, out_dir, label, url, dev_command, start, run, ready_timeout, strict=False)
    return {"label": label, **info, **res}


def _lighthouse(url: str, out_dir: Path, label: str, summary: dict, mode: str, minimums: dict | None) -> None:
    """Lighthouse once per (path, form factor) while the app is still up; scores go on each page of the summary."""
    chrome = quality.chromium_path(VISUAL_DIR)
    done: dict[tuple[str, bool], dict] = {}
    for pg in summary["pages"]:
        desktop = pg.get("vp") == "desktop"
        key = (pg["path"], desktop)
        if key not in done:
            slug = (re.sub(r"[^\w-]+", "_", pg["path"].strip("/"))[:40] or "root") + "-" + \
                hashlib.sha256(pg["path"].encode()).hexdigest()[:8]  # unique per path: '/' vs '/root', '/a/b' vs '/a_b'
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
                lines.append(f"| {pg['vp']} | {pg['path']}{' ⚠ terminó en ' + pg['landed'] if pg.get('landed') else ''} | {'✓' if pg['ok'] else '✗'} | {pg['consoleErrors']} | {pg['pageErrors']} | "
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
