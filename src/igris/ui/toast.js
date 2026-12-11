import { h } from './core.js';
import { icon } from './icons.js';
export function toast(msg, kind = '', ms) {
  let box = document.querySelector('.toasts');
  if (!box) { box = h('div', { class: 'toasts', 'aria-live': 'polite' }); document.body.append(box); }
  while (box.children.length >= 4) box.firstChild.remove();                              // never let toasts pile up
  const life = ms || (kind === 'err' ? 8000 : 4800);
  const life_ = h('i', { class: 'life' }); life_.style.setProperty('--ms', life + 'ms');
  const t = h('div', { class: 'toast ' + kind, role: kind === 'err' ? 'alert' : 'status' }, icon(kind === 'err' ? 'alert' : kind === 'ok' ? 'check' : 'info'), h('span', null, msg), life_);
  box.append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 320); }, life);
}
export const fail = (e) => { if (e && e.message !== 'unauthorized') toast(e.message || String(e), 'err'); };
