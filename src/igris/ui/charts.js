// Smooth, GPU-free charts: a scrolling monotone-curve line chart with hover tooltips, and an animated arc gauge.
import { REDUCED, clamp } from './core.js';
import { palette, cssVar, hexToRgb, rgba, startLoop } from './fx.js';

function monotone(ctx, xs, ys) {                                  // Fritsch-Carlson: smooth, never overshoots the data
  const n = xs.length; ctx.moveTo(xs[0], ys[0]);
  if (n < 3) { for (let i = 1; i < n; i++) ctx.lineTo(xs[i], ys[i]); return; }
  const dx = [], m = [], t = new Array(n);
  for (let i = 0; i < n - 1; i++) { dx[i] = xs[i + 1] - xs[i]; m[i] = dx[i] ? (ys[i + 1] - ys[i]) / dx[i] : 0; }
  t[0] = m[0]; t[n - 1] = m[n - 2];
  for (let i = 1; i < n - 1; i++) t[i] = m[i - 1] * m[i] <= 0 ? 0 : (m[i - 1] + m[i]) / 2;
  for (let i = 0; i < n - 1; i++) {
    if (m[i] === 0) { t[i] = t[i + 1] = 0; continue; }
    const a = t[i] / m[i], b = t[i + 1] / m[i], s = a * a + b * b;
    if (s > 9) { const k = 3 / Math.sqrt(s); t[i] = k * a * m[i]; t[i + 1] = k * b * m[i]; }
  }
  for (let i = 0; i < n - 1; i++) ctx.bezierCurveTo(xs[i] + dx[i] / 3, ys[i] + t[i] * dx[i] / 3, xs[i + 1] - dx[i] / 3, ys[i + 1] - t[i + 1] * dx[i] / 3, xs[i + 1], ys[i + 1]);
}

export class LineChart {
  constructor(canvas, { series, windowMs = 60000, max = null, minMax = 1, unit = '', decimals = 1 }) {
    Object.assign(this, { c: canvas, series, windowMs, fixedMax: max, minMax, unit, decimals });
    this.data = series.map(() => []); this.curMax = max || minMax; this.hover = null; this.dpr = 1;
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(canvas);
    canvas.addEventListener('mousemove', (e) => { this.hover = e.clientX - canvas.getBoundingClientRect().left; if (REDUCED) this.draw(Date.now()); });
    canvas.addEventListener('mouseleave', () => { this.hover = null; if (REDUCED) this.draw(Date.now()); });
    this.resize();
    this.stop = REDUCED ? () => {} : startLoop(() => this.draw(Date.now()), { fps: 30 });
  }
  resize() { const d = Math.min(2, window.devicePixelRatio || 1), w = this.c.clientWidth, h = this.c.clientHeight; if (!w || !h) return; this.dpr = d; this.c.width = Math.round(w * d); this.c.height = Math.round(h * d); this.W = w; this.H = h; }
  push(values, t = Date.now()) {
    this.series.forEach((s, i) => { const v = values[s.key]; if (v == null) return; this.data[i].push({ t, v }); while (this.data[i].length > 2 && this.data[i][0].t < t - this.windowMs - 6000) this.data[i].shift(); });
    if (REDUCED) this.draw(t);
  }
  draw(now) {
    if (!this.W) { this.resize(); if (!this.W) return; }
    const ctx = this.c.getContext('2d'), d = this.dpr, W = this.W, H = this.H, P = palette();
    ctx.setTransform(d, 0, 0, d, 0, 0); ctx.clearRect(0, 0, W, H);
    const L = 38, R = 12, T = 12, B = 20, pw = W - L - R, ph = H - T - B, mono = cssVar('--mono');
    let peak = 0; for (const arr of this.data) for (const p of arr) peak = Math.max(peak, p.v);
    const want = this.fixedMax || Math.max(this.minMax, peak * 1.3); this.curMax += (want - this.curMax) * .08;
    ctx.font = `10px ${mono}`; ctx.textBaseline = 'middle'; ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = T + ph - (ph * i) / 4; ctx.strokeStyle = rgba(hexToRgb(P.line2), .35); ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + pw, y); ctx.stroke();
      ctx.fillStyle = P.faint; ctx.textAlign = 'right'; const lv = (this.curMax * i) / 4; ctx.fillText(lv.toFixed(this.curMax < 2 ? 2 : this.curMax < 20 ? 1 : 0), L - 6, y);
    }
    const X = (t) => L + pw - ((now - t) / this.windowMs) * pw, Y = (v) => T + ph - clamp(v / this.curMax, 0, 1.02) * ph;
    ctx.save(); ctx.beginPath(); ctx.rect(L, 0, pw + R, H); ctx.clip();
    this.series.forEach((s, i) => {
      const pts = this.data[i].filter((p) => X(p.t) > L - 30); if (pts.length < 2) return;
      const xs = pts.map((p) => X(p.t)), ys = pts.map((p) => Y(p.v)), col = hexToRgb(P[s.color]);
      ctx.beginPath(); monotone(ctx, xs, ys); ctx.lineTo(xs[xs.length - 1], T + ph); ctx.lineTo(xs[0], T + ph); ctx.closePath();
      const g = ctx.createLinearGradient(0, T, 0, T + ph); g.addColorStop(0, rgba(col, .32)); g.addColorStop(1, rgba(col, 0)); ctx.fillStyle = g; ctx.fill();
      ctx.beginPath(); monotone(ctx, xs, ys); ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.strokeStyle = P[s.color]; ctx.shadowColor = P[s.color]; ctx.shadowBlur = 9; ctx.stroke(); ctx.shadowBlur = 0;
      const lx = xs[xs.length - 1], ly = ys[ys.length - 1], pulse = REDUCED ? 0 : (now % 1600) / 1600;
      ctx.fillStyle = rgba(col, (1 - pulse) * .4); ctx.beginPath(); ctx.arc(lx, ly, 4 + pulse * 9, 0, 6.283); ctx.fill(); ctx.fillStyle = P[s.color]; ctx.beginPath(); ctx.arc(lx, ly, 3.2, 0, 6.283); ctx.fill();
    });
    ctx.restore();
    if (this.hover != null && this.hover >= L && this.hover <= L + pw) {
      const tHover = now - ((L + pw - this.hover) / pw) * this.windowMs; let best = null;
      const rows = this.series.map((s, i) => { let b = null; for (const p of this.data[i]) if (!b || Math.abs(p.t - tHover) < Math.abs(b.t - tHover)) b = p; if (b && (!best || Math.abs(b.t - tHover) < Math.abs(best.t - tHover))) best = b; return [s, b]; }).filter((r) => r[1]);
      if (best) {
        const x = clamp(X(best.t), L, L + pw); ctx.strokeStyle = rgba(hexToRgb(P.text), .3); ctx.setLineDash([4, 4]); ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + ph); ctx.stroke(); ctx.setLineDash([]);
        const lines = rows.map(([s, b]) => `${s.label}  ${b.v.toFixed(this.decimals)}${this.unit}`), bw = Math.max(...lines.map((l) => ctx.measureText(l).width)) + 22, bh = lines.length * 16 + 10;
        const bx = x + 12 + bw > W ? x - 12 - bw : x + 12, by = T + 6;
        ctx.fillStyle = rgba(hexToRgb(P.solid), .96); ctx.strokeStyle = rgba(hexToRgb(P.line2), .9); ctx.beginPath(); ctx.roundRect(bx, by, bw, bh, 8); ctx.fill(); ctx.stroke();
        ctx.textAlign = 'left'; rows.forEach(([s, b], i) => { ctx.fillStyle = P[s.color]; ctx.fillRect(bx + 8, by + 10 + i * 16 - 3, 6, 6); ctx.fillStyle = P.text; ctx.fillText(lines[i], bx + 20, by + 10 + i * 16); });
        rows.forEach(([s, b]) => { ctx.fillStyle = P[s.color]; ctx.beginPath(); ctx.arc(clamp(X(b.t), L, L + pw), Y(b.v), 4, 0, 6.283); ctx.fill(); });
      }
    }
  }
  destroy() { this.stop(); this.ro.disconnect(); }
}

export class Gauge {
  constructor(canvas, { thresholds = [60, 85], invert = false } = {}) {
    Object.assign(this, { c: canvas, thr: thresholds, invert, shown: 0, target: null, dirty: true });
    this.ro = new ResizeObserver(() => { this.size(); this.dirty = true; }); this.ro.observe(canvas); this.size();
    this.stop = REDUCED ? () => {} : startLoop(() => this.tick(), { fps: 30 });
  }
  size() { const d = Math.min(2, window.devicePixelRatio || 1), w = this.c.clientWidth; if (!w) return; this.d = d; this.W = w; this.c.width = this.c.height = Math.round(w * d); }
  set(v) { this.target = v == null ? null : clamp(v, 0, 100); this.dirty = true; if (REDUCED) { this.shown = this.target || 0; this.draw(); } }
  tick() { if (this.target != null && Math.abs(this.shown - this.target) > .05) { this.shown += (this.target - this.shown) * .12; this.dirty = true; } if (this.dirty) { this.dirty = false; this.draw(); } }
  draw() {
    if (!this.W) return;
    const ctx = this.c.getContext('2d'), d = this.d, W = this.W, P = palette(), cx = W / 2, r = W * .37, lw = W * .08, a0 = Math.PI * .75, sweep = Math.PI * 1.5;
    ctx.setTransform(d, 0, 0, d, 0, 0); ctx.clearRect(0, 0, W, W); ctx.lineCap = 'round';
    ctx.lineWidth = lw; ctx.strokeStyle = rgba(hexToRgb(P.line2), .45); ctx.beginPath(); ctx.arc(cx, cx, r, a0, a0 + sweep); ctx.stroke();
    ctx.lineWidth = 1.2; for (let i = 0; i <= 10; i++) { const a = a0 + (sweep * i) / 10, r1 = r + lw * .95, r2 = r1 + (i % 5 ? 3 : 6); ctx.strokeStyle = rgba(hexToRgb(P.faint), .5); ctx.beginPath(); ctx.moveTo(cx + Math.cos(a) * r1, cx + Math.sin(a) * r1); ctx.lineTo(cx + Math.cos(a) * r2, cx + Math.sin(a) * r2); ctx.stroke(); }
    if (this.target == null) return;
    const v = this.shown, bad = this.invert ? 100 - v : v, col = bad < this.thr[0] ? P.green : bad < this.thr[1] ? P.amber : P.red, end = a0 + sweep * (v / 100);
    if (v > .3) { ctx.lineWidth = lw; ctx.strokeStyle = col; ctx.shadowColor = col; ctx.shadowBlur = 12; ctx.beginPath(); ctx.arc(cx, cx, r, a0, end); ctx.stroke(); ctx.shadowBlur = 0; }
    ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(cx + Math.cos(end) * r, cx + Math.sin(end) * r, lw * .22, 0, 6.283); ctx.fill();
  }
  destroy() { this.stop(); this.ro.disconnect(); }
}
