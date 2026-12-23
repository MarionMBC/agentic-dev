"""Render a task report.md as one self-contained HTML page, ready to publish as a claude.ai artifact.

No dependencies: a small Markdown subset (headings, lists, tables, code fences, images, links, bold, inline code,
quotes, paragraphs). Screenshots referenced as `screenshots/x.png` are inlined as data: URIs so the page is one file
(artifact pages cannot load remote images). Over the inline budget, images stay as relative paths and the
screenshots are copied next to the page, to publish as several files.
"""
from __future__ import annotations

import base64
import html
import re
import shutil
from pathlib import Path

from .util import is_link_like

INLINE_BUDGET = 12 * 1024 * 1024  # artifact pages cap at 16 MiB

CSS = """
:root{--bg:#fbfaf8;--fg:#1f1d1a;--mut:#6b665e;--line:#e6e2dc;--code:#f2efea;--ok:#1d7a46;--bad:#b42318;--warn:#9a6700}
@media (prefers-color-scheme:dark){:root{--bg:#1b1a18;--fg:#ece9e4;--mut:#a39d94;--line:#34312d;--code:#26241f;--ok:#4cc184;--bad:#f97066;--warn:#e3b341}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:920px;margin:0 auto;padding:32px 20px 64px}h1{font-size:1.7rem;line-height:1.25;margin:0 0 12px}
h2{font-size:1.2rem;margin:36px 0 10px;padding-top:12px;border-top:1px solid var(--line)}h3{font-size:1.05rem;margin:24px 0 8px}
p,li{overflow-wrap:anywhere}ul{padding-left:1.3em}code{background:var(--code);padding:1px 5px;border-radius:4px;font-size:.9em}
pre{background:var(--code);padding:12px 14px;border-radius:8px;overflow:auto;font-size:.85rem;line-height:1.45}pre code{padding:0;background:none}
blockquote{margin:12px 0;padding:8px 14px;border-left:3px solid var(--line);color:var(--mut)}
figure{margin:0}.shot{max-height:640px;overflow:auto;border:1px solid var(--line);border-radius:8px;margin:10px 0 4px}.shot img{border:0;border-radius:0;margin:0}img{max-width:100%;height:auto;border:1px solid var(--line);border-radius:8px;display:block;margin:10px 0 4px}
img.phone{max-width:min(100%,390px)}.cap{color:var(--mut);font-size:.85rem;margin-bottom:18px}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
a{color:inherit}
.tw{overflow-x:auto;margin:12px 0}table{border-collapse:collapse;font-size:.9rem;min-width:100%}
th,td{border-bottom:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top;overflow-wrap:break-word}th{color:var(--mut);font-weight:600}
@media (max-width:640px){pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.78rem}
.tw table,.tw tbody,.tw tr,.tw td{display:block;min-width:0}.tw thead{display:none}.tw tr{border-bottom:1px solid var(--line);padding:8px 0}
.tw td{border:0;padding:2px 0;overflow-wrap:anywhere}.tw td:empty{display:none}.tw td[data-h]:before{content:attr(data-h) ": ";color:var(--mut)}}
"""


def _no_ctl(s: str) -> str:
    """The placeholder characters (\\0 images, \\x01 links, \\x02 code) never reach the output, not even inside code."""
    return s.replace("\0", "").replace("\x01", "").replace("\x02", "")


def _inline(text: str, img_src) -> str:
    codes: list[str] = []  # placeholders, so that **bold with `code` inside** is still bold

    def code(m):
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x02{len(codes) - 1}\x02"

    text = re.sub(r"!\[([^\]]*)\](?=\()", lambda m: "![" + m.group(1).replace("`", "") + "]", _no_ctl(text))
    t = _inline_plain(re.sub(r"`([^`]+)`", code, text), img_src)
    return re.sub(r"\x02(\d+)\x02", lambda m: codes[int(m.group(1))], t)


def _inline_plain(text: str, img_src) -> str:
    """`text` comes from _inline: control characters already removed, except its own code placeholders."""
    # \0 marks images and \1 marks links below: never taken from the input, so the two cannot be confused
    t = html.escape(text, quote=True)  # quotes too: a link cannot break out of href="…"
    figs: list[str] = []  # built last: link/bold rules must never run over an image's generated attributes

    def img(m):
        figs.append(_figure(m))
        return f"\0{len(figs) - 1}\0"

    def _figure(m):
        alt, src = m.group(1), html.unescape(m.group(2))
        resolved = img_src(src)
        if resolved is None:  # not one of the task's own screenshots: shown as text, never fetched or embedded
            return f'<span class="cap">[imagen omitida: {html.escape(src)}]</span>'
        phone = ' class="phone"' if "mobile" in alt else ""
        # a full-page capture can be 50 screens tall: it scrolls in its own frame
        return f'<figure><div class="shot" tabindex="0" role="region" aria-label="{alt}"><img{phone} alt="{alt}" src="{html.escape(resolved)}" loading="lazy"></div><figcaption class="cap">{alt}</figcaption></figure>'

    t = re.sub(r"!\[([^\]\x02]*)\]\(([^)\s\x02]+)\)", img, t)
    # \0 excluded: an image placeholder inside a link would put a <figure> (and its quotes) into href="…"
    links: list[str] = []  # placeholders too: bold must not run inside href="…"

    def link(m):
        text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", m.group(1))
        links.append(f'<a href="{m.group(2)}">{text}</a>')
        return f"\x01{len(links) - 1}\x01"

    t = re.sub(r"(?<!!)\[([^\]\0\x01]+)\]\((https?://[^)\s\0\x01\x02]+)\)", link, t)
    t = re.sub(r"\*\*([^*\0\x01]+)\*\*", r"<strong>\1</strong>", t)
    for sym, cls in (("✓", "ok"), ("✗", "bad"), ("?", "warn")):
        t = re.sub(rf"^{re.escape(sym)} ", f'<span class="{cls}">{sym}</span> ', t)
    t = re.sub(r"\x01(\d+)\x01", lambda m: links[int(m.group(1))], t)
    return re.sub(r"\0(\d+)\0", lambda m: figs[int(m.group(1))], t)


_SEP = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def _cells(line: str) -> list[str]:
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _table(rows: list[str], img_src) -> str:
    head, body = _cells(rows[0]), [_cells(r) for r in rows[2:]]
    th = "".join(f"<th>{_inline(c, img_src)}</th>" for c in head)
    # data-h: on a phone each row is a small card and every value keeps its column name
    label = [html.escape(re.sub(r"[`*]", "", _no_ctl(c)), quote=True) for c in head]
    trs = "".join("<tr>" + "".join(f'<td data-h="{label[k]}">{_inline(c, img_src)}</td>' if k < len(label) and label[k]
                                   else f"<td>{_inline(c, img_src)}</td>" for k, c in enumerate(r)) + "</tr>" for r in body)
    return f'<div class="tw"><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>'


def md_to_html(md: str, img_src=lambda s: None) -> str:
    lines, out, i = md.splitlines(), [], 0
    para: list[str] = []

    def flush():
        if para:
            h = _inline(" ".join(para), img_src)
            out.append(h if h.startswith("<figure>") else "<p>" + h + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            flush()
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                buf.append(lines[j])
                j += 1
            out.append("<pre><code>" + html.escape(_no_ctl("\n".join(buf))) + "</code></pre>")
            i = j + 1
            continue
        if re.fullmatch(r"<!--(?:(?!-->).)*-->", s):  # tool markers, not content
            flush()
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and "|" in lines[i + 1] and _SEP.match(lines[i + 1].strip()):
            flush()
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                j += 1
            out.append(_table(lines[i:j], img_src))
            i = j
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", s)
        if m:
            flush()
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline(m.group(2), img_src)}</h{n}>")
        elif re.match(r"^[-*]\s+", s) or re.match(r"^\d+\.\s+", s):
            flush()
            ordered = bool(re.match(r"^\d+\.", s))
            tag = "ol" if ordered else "ul"
            items = []
            while i < len(lines) and (re.match(r"^\s*[-*]\s+", lines[i]) or re.match(r"^\s*\d+\.\s+", lines[i])):
                item = [re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", lines[i])]
                i += 1
                while i < len(lines) and re.match(r"^\s{2,}(?![-*]\s|\d+\.\s|```|\|)\S", lines[i]):  # wrapped item
                    item.append(lines[i].strip())
                    i += 1
                items.append("<li>" + _inline(" ".join(item), img_src) + "</li>")
            out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        elif s.startswith(">"):
            flush()
            out.append("<blockquote>" + _inline(s.lstrip("> "), img_src) + "</blockquote>")
        elif not s:
            flush()
        else:
            para.append(s)
        i += 1
    flush()
    return "\n".join(out)


def build_html(task_dir: Path, title: str) -> tuple[Path, list[Path]]:
    """Write <task>/publish/index.html. Returns (index, extra files to publish alongside it)."""
    report = (task_dir / "report.md").read_text(encoding="utf-8")
    pub = task_dir / "publish"
    pub.mkdir(exist_ok=True)
    exts = (".png", ".jpg", ".jpeg", ".webp")
    shots = sorted(p for p in (task_dir / "screenshots").iterdir() if p.suffix.lower() in exts) \
        if (task_dir / "screenshots").is_dir() else []
    inline = sum(p.stat().st_size for p in shots) * 4 // 3 < INLINE_BUDGET
    extra: list[Path] = []

    shots_dir = (task_dir / "screenshots").resolve()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}

    def img_src(src: str) -> str | None:
        """Only the task's own screenshots: report.md may quote text a worker wrote, and a path like
        ../../.claude/.credentials.json must never be embedded or copied into the published page."""
        if re.match(r"^([a-z][\w+.-]*:|[\\/])", src, re.I):
            return None  # URL, other scheme, absolute or UNC path (resolving \\host\x would open an SMB connection)
        try:
            p = (task_dir / src).resolve()
        except (OSError, ValueError):
            return None
        if p.parent != shots_dir or p.suffix.lower() not in mime or not p.is_file() or is_link_like(task_dir / src):
            return None
        if inline:
            return f"data:{mime[p.suffix.lower()]};base64," + base64.b64encode(p.read_bytes()).decode()
        dest = pub / "screenshots" / p.name
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(p, dest)
        extra.append(dest)
        return "screenshots/" + p.name

    body = md_to_html(report, img_src)
    doc = ("<!DOCTYPE html>\n<html lang=\"es\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
           f"<title>{html.escape(title)}</title><style>{CSS}</style></head>"
           f"<body><main>\n{body}\n</main></body></html>\n")
    index = pub / "index.html"
    index.write_text(doc, encoding="utf-8")
    return index, extra
