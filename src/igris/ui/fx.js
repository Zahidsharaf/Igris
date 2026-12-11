// Animation engine: ONE requestAnimationFrame driver for every loop, paused when the tab is hidden.
import { REDUCED } from './core.js';
const loops = new Set(); let raf = 0;
function frame(t) {
  raf = 0;
  if (document.hidden) return;
  for (const l of [...loops]) {
    const dt = t - l.last;
    if (l.fps && dt < 1000 / l.fps - 2) continue;
    l.last = t; l.fn(t, dt);
  }
  if (loops.size) raf = requestAnimationFrame(frame);
}
export function startLoop(fn, { fps = 0 } = {}) {
  const l = { fn, fps, last: performance.now() };
  loops.add(l);
  if (!raf && !document.hidden) raf = requestAnimationFrame(frame);
  return () => loops.delete(l);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && loops.size && !raf) raf = requestAnimationFrame(frame); });
export const activeLoops = () => loops.size;

// colours: canvases read the same CSS variables as the stylesheet, so themes just work
let pal = null;
export const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
export function palette() {
  if (!pal) pal = Object.fromEntries(['cyan', 'blue', 'violet', 'green', 'amber', 'red', 'text', 'muted', 'faint', 'line2', 'bg0', 'solid'].map((k) => [k, cssVar('--' + k)]));
  return pal;
}
export const invalidatePalette = () => { pal = null; };
export const hexToRgb = (hex) => { const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim()); const n = m ? parseInt(m[1], 16) : 0x8899aa; return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
export const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
export const light = (c, k) => c.map((v) => v + (255 - v) * k);
export const dark = (c, k) => c.map((v) => v * (1 - k));

export const easeOut = (t) => 1 - Math.pow(1 - t, 3);
export function countTo(el, to, { decimals = 0, suffix = '', ms = 600 } = {}) {
  const from = parseFloat(el.dataset.v ?? '0') || 0; el.dataset.v = String(to);
  if (REDUCED || ms <= 0) { el.textContent = to.toFixed(decimals) + suffix; return; }
  const t0 = performance.now();
  const step = (now) => { const k = Math.min(1, (now - t0) / ms); el.textContent = (from + (to - from) * easeOut(k)).toFixed(decimals) + suffix; if (k < 1 && el.isConnected) requestAnimationFrame(step); else el.textContent = to.toFixed(decimals) + suffix; };
  requestAnimationFrame(step);
}
export function ripple(btn, ev) {
  if (REDUCED) return;
  const r = btn.getBoundingClientRect(), s = document.createElement('span'); s.className = 'ripple';
  s.style.left = (ev.clientX - r.left) + 'px'; s.style.top = (ev.clientY - r.top) + 'px';
  btn.append(s); setTimeout(() => s.remove(), 650);
}

// ambient background: drifting colour fields and a faint star-dust, drawn at half resolution at 20 fps
export function startBackground(canvas) {
  const ctx = canvas.getContext('2d'); let w = 2, hh = 2;
  const dots = Array.from({ length: 48 }, () => ({ x: Math.random(), y: Math.random(), r: .5 + Math.random() * 1.5, p: Math.random() * 6.28, s: .2 + Math.random() * .6 }));
  const blobs = [{ x: .15, y: .1, r: .6, c: 'cyan', s: .00007, p: 0 }, { x: .9, y: .3, r: .55, c: 'violet', s: .00005, p: 2 }, { x: .5, y: 1, r: .65, c: 'blue', s: .00006, p: 4 }];
  const resize = () => { w = canvas.width = Math.max(2, (innerWidth * .5) | 0); hh = canvas.height = Math.max(2, (innerHeight * .5) | 0); };
  function draw(t) {
    const P = palette(), lightTheme = document.documentElement.dataset.theme === 'light';
    ctx.fillStyle = P.bg0; ctx.fillRect(0, 0, w, hh);
    for (const b of blobs) {
      const x = (b.x + Math.sin(t * b.s + b.p) * .08) * w, y = (b.y + Math.cos(t * b.s * 1.3 + b.p) * .08) * hh, r = b.r * Math.max(w, hh);
      const g = ctx.createRadialGradient(x, y, 0, x, y, r), c = hexToRgb(P[b.c]);
      g.addColorStop(0, rgba(c, lightTheme ? .16 : .17)); g.addColorStop(1, rgba(c, 0)); ctx.fillStyle = g; ctx.fillRect(0, 0, w, hh);
    }
    const dc = hexToRgb(lightTheme ? P.blue : P.text);
    for (const d of dots) { const a = (lightTheme ? .12 : .16) + .12 * Math.sin(t * .0007 * d.s + d.p); ctx.fillStyle = rgba(dc, Math.max(0, a)); ctx.beginPath(); ctx.arc(d.x * w, ((d.y + t * .000004 * d.s) % 1) * hh, d.r, 0, 6.283); ctx.fill(); }
  }
  resize(); addEventListener('resize', () => { resize(); draw(performance.now()); });
  draw(0);
  return REDUCED ? () => {} : startLoop(draw, { fps: 20 });
}
