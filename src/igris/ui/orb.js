// The living orb: a canvas plasma sphere whose colour, speed and rings follow the assistant's state.
import { REDUCED } from './core.js';
import { palette, hexToRgb, rgba, light, dark, startLoop } from './fx.js';
const STATE = {
  idle: { c: 'cyan', speed: .55, ring: null }, thinking: { c: 'cyan', speed: 2.2, ring: 'dash' }, acting: { c: 'blue', speed: 1.5, ring: 'spin' },
  awaiting_approval: { c: 'amber', speed: 1.1, ring: 'ripple' }, listening: { c: 'green', speed: 1.2, ring: 'ripple' },
  error: { c: 'red', speed: .9, ring: 'pulse' }, panic: { c: 'red', speed: 3, ring: 'pulse' }, offline: { c: 'faint', speed: 0, ring: null },
};
export function createOrb(size, state = 'idle') {
  const dpr = Math.min(2, window.devicePixelRatio || 1), S = Math.round(size * dpr);
  const canvas = document.createElement('canvas'); canvas.width = canvas.height = S; canvas.setAttribute('aria-hidden', 'true');
  const ctx = canvas.getContext('2d');
  let st = STATE[state] || STATE.idle, ph = Math.random() * 10;
  let cur = hexToRgb(palette()[st.c]), tgt = cur.slice();
  function draw(_, dt = 16) {
    ph += (dt || 16) * st.speed * .001;
    for (let i = 0; i < 3; i++) cur[i] += (tgt[i] - cur[i]) * .12;
    const c = S / 2, R = S * .33, pulse = 1 + .035 * Math.sin(ph * 2.2), Rb = R * pulse;
    ctx.clearRect(0, 0, S, S);
    let g = ctx.createRadialGradient(c, c, R * .7, c, c, R * 1.42);        // fades to nothing BEFORE the canvas edge (no square) g.addColorStop(0, rgba(cur, .4)); g.addColorStop(1, rgba(cur, 0)); ctx.fillStyle = g; ctx.fillRect(0, 0, S, S);
    g = ctx.createRadialGradient(c - Rb * .3, c - Rb * .35, Rb * .05, c, c, Rb);
    g.addColorStop(0, rgba(light(cur, .8), 1)); g.addColorStop(.42, rgba(cur, 1)); g.addColorStop(1, rgba(dark(cur, .6), 1));
    ctx.fillStyle = g; ctx.beginPath(); ctx.arc(c, c, Rb, 0, 6.283); ctx.fill();
    ctx.save(); ctx.beginPath(); ctx.arc(c, c, Rb, 0, 6.283); ctx.clip(); ctx.globalCompositeOperation = 'lighter';
    for (let i = 0; i < 4; i++) {
      const a = ph * (i + 1) * .7 * (i % 2 ? -1 : 1) + i * 2.1, bx = c + Math.cos(a) * Rb * .48, by = c + Math.sin(a * 1.3) * Rb * .48;
      const b = ctx.createRadialGradient(bx, by, 0, bx, by, Rb * .75); b.addColorStop(0, rgba(light(cur, .35), .34)); b.addColorStop(1, rgba(cur, 0)); ctx.fillStyle = b; ctx.fillRect(0, 0, S, S);
    }
    ctx.restore();
    g = ctx.createRadialGradient(c - Rb * .35, c - Rb * .45, 0, c - Rb * .35, c - Rb * .45, Rb * .5); g.addColorStop(0, 'rgba(255,255,255,.6)'); g.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = g; ctx.beginPath(); ctx.arc(c, c, Rb, 0, 6.283); ctx.fill();
    ctx.lineWidth = Math.max(1, S * .012); ctx.strokeStyle = rgba(light(cur, .5), .35); ctx.beginPath(); ctx.arc(c, c, Rb, 0, 6.283); ctx.stroke();
    if (st.ring === 'spin') { ctx.lineWidth = S * .022; ctx.lineCap = 'round'; ctx.strokeStyle = rgba(light(cur, .3), .9); for (let i = 0; i < 3; i++) { const a = ph * 3 + i * 2.094; ctx.beginPath(); ctx.arc(c, c, R * 1.2, a, a + .9); ctx.stroke(); } }
    else if (st.ring === 'dash') { ctx.lineWidth = S * .016; ctx.setLineDash([S * .018, S * .03]); ctx.lineDashOffset = -ph * S * .05; ctx.strokeStyle = rgba(cur, .7); ctx.beginPath(); ctx.arc(c, c, R * 1.2, 0, 6.283); ctx.stroke(); ctx.setLineDash([]); }
    else if (st.ring === 'ripple') { ctx.lineWidth = S * .014; for (let i = 0; i < 2; i++) { const k = (ph * .5 + i * .5) % 1; ctx.strokeStyle = rgba(cur, (1 - k) * .55); ctx.beginPath(); ctx.arc(c, c, R * (1.04 + k * .36), 0, 6.283); ctx.stroke(); } }
    else if (st.ring === 'pulse') { ctx.lineWidth = S * .02; ctx.strokeStyle = rgba(cur, .35 + .35 * Math.sin(ph * 4)); ctx.beginPath(); ctx.arc(c, c, R * 1.2, 0, 6.283); ctx.stroke(); }
  }
  draw(0, 0);
  const stop = REDUCED ? () => {} : startLoop(draw, { fps: size > 100 ? 40 : 30 });
  return {
    canvas, destroy: stop,
    setState(name) { st = STATE[name] || STATE.idle; tgt = hexToRgb(palette()[st.c]); if (REDUCED) { cur = tgt.slice(); draw(0, 0); } },
    refreshTheme() { tgt = hexToRgb(palette()[st.c]); if (REDUCED) { cur = tgt.slice(); draw(0, 0); } },
  };
}
