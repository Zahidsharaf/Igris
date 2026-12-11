import { h } from './core.js';
import { icon } from './icons.js';
let closeFn = null;
const score = (q, s) => {                                       // subsequence match; tighter matches score higher
  q = q.toLowerCase(); s = s.toLowerCase(); if (!q) return 1;
  let last = -1, sc = 0;
  for (const ch of q) { const j = s.indexOf(ch, last + 1); if (j < 0) return 0; sc += 1 / (1 + (j - last - 1)); last = j; }
  return s.includes(q) ? sc + 5 : sc;
};
export function openPalette(items) {
  if (closeFn) { closeFn(); return; }
  const prev = document.activeElement;
  const input = h('input', { type: 'text', id: 'paletteInput', placeholder: 'Type a command or jump to a page…', 'aria-label': 'Command palette', autocomplete: 'off', spellcheck: 'false' });
  const list = h('div', { class: 'pal-list', role: 'listbox' });
  const overlay = h('div', { class: 'overlay', id: 'palette', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Command palette' }, h('div', { class: 'palette' }, input, list));
  let shown = [], btns = [], sel = 0;
  const close = () => { overlay.remove(); closeFn = null; if (prev && prev.focus) prev.focus(); };
  closeFn = close;
  const run = (it) => { close(); it.run(); };
  const mark = () => btns.forEach((b, i) => { b.classList.toggle('sel', i === sel); b.setAttribute('aria-selected', i === sel ? 'true' : 'false'); if (i === sel) b.scrollIntoView({ block: 'nearest' }); });
  function render() {
    const q = input.value.trim();
    shown = items.map((it) => ({ it, sc: score(q, it.label + ' ' + (it.hint || '')) })).filter((x) => x.sc > 0).sort((a, b) => b.sc - a.sc).map((x) => x.it).slice(0, 40);
    sel = 0; btns = []; let group = ''; const nodes = [];
    shown.forEach((it, i) => {
      if (it.group !== group) { nodes.push(h('div', { class: 'pal-group' }, it.group)); group = it.group; }
      const b = h('button', { class: 'pal-item', role: 'option', onclick: () => run(it), onmouseenter: () => { sel = i; mark(); } }, icon(it.icon || 'command'), it.label, it.hint ? h('small', null, it.hint) : null);
      btns.push(b); nodes.push(b);
    });
    if (!shown.length) nodes.push(h('div', { class: 'empty' }, 'No matches'));
    list.replaceChildren(...nodes); mark();
  }
  input.addEventListener('input', render);
  overlay.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(shown.length - 1, sel + 1); mark(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); mark(); }
    else if (e.key === 'Enter') { e.preventDefault(); if (shown[sel]) run(shown[sel]); }
    else if (e.key === 'Tab') { e.preventDefault(); }
  });
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  document.body.append(overlay); render(); input.focus();
}
export const paletteOpen = () => !!closeFn;
