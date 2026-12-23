// Runs INSIDE the page (page.evaluate). Pure geometry over the rendered DOM: finds what a screenshot reviewer misses
// (text cut, covered or printed over other text, broken images, blank page, leaked placeholders).
// Returns [{rule, severity: 'error'|'warn', selector, detail}]. Coordinates are CSS pixels.
export function auditPage({ ignore = [], mode = 'full' } = {}) {
  // Whole text plus where to cut it: verify.mjs hides the secrets before cutting, and the page never receives them.
  const quote = (t, n) => `\u0002${n}\u0003${t.slice(0, 5000).replace(/[\u0002-\u0004]/g, '')}\u0004`;
  const up = (e) => e.parentElement || (e.getRootNode() instanceof ShadowRoot ? e.getRootNode().host : null);
  const out = [];
  const seen = new Set();
  const ignored = (el) => ignore.some((s) => { try { return el.closest(s); } catch { return false; } });
  const sel = (el) => {
    if (!el || !el.tagName) return '?';
    if (el.id) return `#${CSS.escape(el.id)}`;
    const t = el.getAttribute('data-testid');
    if (t) return `[data-testid="${t}"]`;
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 4; e = e.parentElement) {
      if (e.id) { parts.unshift(`#${CSS.escape(e.id)}`); break; }
      const cls = [...e.classList].slice(0, 2).map((c) => `.${CSS.escape(c)}`).join('');
      parts.unshift(e.tagName.toLowerCase() + cls);
    }
    return parts.join(' > ') || el.tagName.toLowerCase();
  };
  const add = (rule, severity, el, detail) => {
    const s = sel(el);
    const k = `${rule}|${s}|${detail.slice(0, 40)}`;
    if (seen.has(k)) return;
    seen.add(k);
    out.push({ rule, severity, selector: s, detail });
  };
  const style = new Map();
  const cs = (el) => { let s = style.get(el); if (!s) { s = getComputedStyle(el); style.set(el, s); } return s; };
  const shown = (el) => {
    for (let e = el; e; e = up(e)) {
      const s = cs(e);
      if (s.display === 'none' || Number(s.opacity) < 0.05) return false;
    }
    return cs(el).visibility === 'visible';
  };
  // "sr-only" pattern: 1px box or clip on purpose
  const srOnly = (el) => {
    for (let e = el; e && e !== document.body; e = up(e)) {
      const s = cs(e);
      const r = e.getBoundingClientRect();
      if (s.position === 'absolute' || s.position === 'fixed') {
        if ((r.width <= 1.5 && r.height <= 1.5) || /^rect\((0|1)px/.test(s.clip) || s.clipPath === 'inset(50%)') return true;
        if (r.right <= 0 || r.bottom + scrollY <= 0 || r.left >= innerWidth) return true; // parked off-screen (skip link, closed drawer)
      }
    }
    return false;
  };
  const opaque = (el) => {
    if (/^(IMG|VIDEO|CANVAS|IFRAME)$/.test(el.tagName)) return true;
    const s = cs(el);
    if (s.backgroundImage !== 'none') return true;
    const m = s.backgroundColor.match(/[\d.]+/g) || [];
    return s.backgroundColor !== 'transparent' && (m.length < 4 || Number(m[3]) > 0.5);
  };
  const texts = [];
  const nodes = [];
  const images = [];
  const collect = (rootNode, shadow) => { // open shadow roots too: web components hide text from a plain walk
    const w = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (n.nodeType === 3) nodes.push([n, shadow]);
      else { if (n.tagName === 'IMG') images.push(n); if (n.shadowRoot) collect(n.shadowRoot, true); }
    }
  };
  collect(document.body, false);
  for (const [n, shadow] of nodes) {
    const el = n.parentElement;
    const txt = n.data.trim();
    if (!txt || !el || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|OPTION|TITLE)$/.test(el.tagName)) continue;
    if (ignored(el) || !shown(el) || srOnly(el)) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    const rects = [...range.getClientRects()].filter((r) => r.width > 1 && r.height > 1);
    if (rects.length) texts.push({ el, txt, rects, shadow });
  }

  if (mode === 'full') {
    const media = [...document.querySelectorAll('img,svg,canvas,video,iframe')].filter((e) => {
      const r = e.getBoundingClientRect();
      return r.width > 8 && r.height > 8 && shown(e);
    });
    if (!texts.length && !media.length) add('pagina-en-blanco', 'error', document.body, 'no hay texto ni imágenes visibles');
    if (document.querySelector('vite-error-overlay, #webpack-dev-server-client-overlay')
      || document.querySelector('nextjs-portal')?.shadowRoot?.querySelector('[data-nextjs-dialog]')) {
      add('error-del-framework', 'error', document.body, 'el servidor de desarrollo muestra su pantalla de error');
    }
    for (const { el, txt } of texts) {
      if (el.closest('code,pre,textarea')) continue;
      const m = /\[object Object\]|\{\{[^}]*\}\}|\bNaN\b|^null$|\bundefined\b/.test(txt) || /lorem ipsum/i.test(txt);
      if (m) add('dato-sin-resolver', 'error', el, `texto visible «${quote(txt, 80)}»`);
    }
    for (const img of images) {
      if (ignored(img) || !shown(img)) continue;
      const r = img.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      if (img.complete && img.naturalWidth === 0) { add('imagen-rota', 'error', img, `no cargó: ${quote((img.currentSrc || img.src), 120)}`); continue; }
      if (img.naturalWidth && r.width > 32 && cs(img).objectFit === 'fill' && !/\.svg(\?|$)/i.test(img.currentSrc)) {
        const k = (r.width / r.height) / (img.naturalWidth / img.naturalHeight);
        if (k > 1.1 || k < 0.9) add('imagen-deformada', 'error', img, `proporción ${(r.width / r.height).toFixed(2)}, original ${(img.naturalWidth / img.naturalHeight).toFixed(2)}`);
      }
    }
    // cut text: the part of each text rect hidden by a non-scrollable clipping ancestor
    for (const { el, txt, rects } of texts) {
      let ellipsis = false;
      let cut = 0;
      let by = null;
      let left = 0; // part of the text that can still be seen: none = closed accordion or carousel slide, not a cut
      const vis = rects.map((r) => ({ l: r.left, t: r.top, r: r.right, b: r.bottom }));
      for (let a = el; a && a !== document.documentElement; a = up(a)) {
        const s = cs(a);
        const cx = /hidden|clip/.test(s.overflowX);
        const cy = /hidden|clip/.test(s.overflowY);
        if (/auto|scroll/.test(s.overflowX + s.overflowY)) break;
        if ((s.textOverflow === 'ellipsis' && cx) || (s.webkitLineClamp && s.webkitLineClamp !== 'none')) ellipsis = true;
        if ((cx || cy) && a !== document.body) {
          const b = a.getBoundingClientRect();
          for (const v of vis) {
            if (cx) { v.l = Math.max(v.l, b.left); v.r = Math.min(v.r, b.right); }
            if (cy) { v.t = Math.max(v.t, b.top); v.b = Math.min(v.b, b.bottom); }
          }
          for (const r of rects) {
            const dx = cx ? Math.max(0, b.left - r.left, r.right - b.right) : 0;
            // line boxes are taller than glyphs: only count a vertical cut above 25% of the line
            const dyRaw = cy ? Math.max(0, b.top - r.top, r.bottom - b.bottom) : 0;
            const dy = dyRaw > r.height * 0.25 ? dyRaw : 0;
            const d = Math.max(dx > 2 ? dx : 0, dy);
            if (d > cut) { cut = d; by = a; }
          }
        }
        if (s.position === 'fixed') break;
      }
      for (const v of vis) if (v.r - v.l > 1 && v.b - v.t > 1) left++;
      const decor = !!el.closest('[aria-hidden=true]');
      if (cut > 0) {
        add('texto-cortado', ellipsis || !left || decor ? 'warn' : 'error', el,
          `«${quote(txt, 60)}» pierde ${Math.round(cut)}px dentro de ${sel(by)}${ellipsis ? ' (con puntos suspensivos)' : !left ? ' (oculto por completo)' : decor ? ' (decorativo)' : ''}`);
      }
      for (const r of rects) {
        const right = r.right + scrollX;
        if (cs(document.documentElement).overflowX === 'hidden' || cs(document.body).overflowX === 'hidden') {
          if (right > document.documentElement.clientWidth + 2 && !cut) {
            let scroller = false;
            for (let a = el; a && a !== document.body; a = up(a)) if (/auto|scroll/.test(cs(a).overflowX)) scroller = true;
            if (!scroller) add('texto-cortado', 'error', el, `«${quote(txt, 60)}» se sale ${Math.round(right - document.documentElement.clientWidth)}px de la pantalla`);
          }
        }
      }
    }
  }

  // what is painted at the current scroll position: covered text and text over text
  const inView = [];
  // Covering content is the job of a modal, a toast or an open menu; at the top of an unscrolled page, a fixed header
  // over the content is the classic bug.
  const floats = (el) => {
    for (let e = el; e; e = up(e)) {
      const s = cs(e);
      if (e.matches('dialog,[popover],[role=dialog],[role=menu],[role=listbox],[role=tooltip]')) return true;
      // a menu or popover that the steps opened (verify.mjs notes what was visible before them)
      if (window.__before && !window.__before.has(e) && s.position === 'absolute') return true;
      if (/fixed|sticky/.test(s.position)) {
        const r = e.getBoundingClientRect();
        if (el.getBoundingClientRect().bottom > r.bottom + 1) return true; // a menu hanging from the header
        return !(mode === 'full' && scrollY === 0 && r.top <= 1 && r.height < innerHeight * 0.4);
      }
    }
    return false;
  };
  for (const t of texts) {
    if (t.shadow) continue; // elementFromPoint does not see inside
    for (const r of t.rects) {
      const x = r.left + r.width / 2;
      const y = r.top + r.height / 2;
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
      inView.push({ ...t, r });
      const top = document.elementFromPoint(x, y);
      if (!top || top === t.el || t.el.contains(top) || top.contains(t.el)) continue;
      const stack = document.elementsFromPoint(x, y);
      const at = stack.indexOf(t.el);
      if (at < 0) continue; // clipped or pointer-events:none: not decidable here
      const cover = stack.slice(0, at).find((e) => !e.contains(t.el) && !t.el.contains(e) && opaque(e));
      if (!cover) continue;
      add('texto-tapado', floats(cover) ? 'warn' : 'error', t.el, `«${quote(t.txt, 60)}» queda debajo de ${sel(cover)}`);
    }
  }
  const visibleAt = (el, x, y) => {
    for (const e of document.elementsFromPoint(x, y)) {
      if (e === el) return true;
      if (opaque(e) && !e.contains(el)) return false;
    }
    return false;
  };
  const list = inView.slice(0, 1500).sort((a, b) => a.r.top - b.r.top);
  for (let i = 0; i < list.length; i++) {
    for (let j = i + 1; j < list.length && list[j].r.top < list[i].r.bottom; j++) {
      const a = list[i];
      const b = list[j];
      if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const l = Math.max(a.r.left, b.r.left);
      const rr = Math.min(a.r.right, b.r.right);
      const t = Math.max(a.r.top, b.r.top);
      const bt = Math.min(a.r.bottom, b.r.bottom);
      const area = Math.max(0, rr - l) * Math.max(0, bt - t);
      if (area < 0.25 * Math.min(a.r.width * a.r.height, b.r.width * b.r.height)) continue;
      const x = (l + rr) / 2;
      // both visible at two heights: on the edge of a clipped list one point can touch both without any overlap
      if ([0.25, 0.75].every((k) => visibleAt(a.el, x, t + (bt - t) * k) && visibleAt(b.el, x, t + (bt - t) * k))) {
        add('texto-encimado', floats(a.el) || floats(b.el) ? 'warn' : 'error', b.el, `«${quote(b.txt, 40)}» se imprime sobre «${quote(a.txt, 40)}» (${sel(a.el)})`);
      }
    }
  }
  return out;
}
