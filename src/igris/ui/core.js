// Shared state, DOM helpers and the API client. No other module talks to fetch() directly.
export const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
export const S = { token: null, data: null, pending: new Map(), transcript: [], status: 'idle', conn: false, view: 'chat',
                   lastId: 0, undone: new Set(), voice: { enabled: false }, heard: '' };
export const hooks = { go() {}, updateHeader() {}, openPalette() {}, lock() {} };       // app.js fills these in

export const $ = (s, r = document) => r.querySelector(s);
export function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else e.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) { if (kid == null || kid === false) continue; e.append(kid.nodeType ? kid : document.createTextNode(String(kid))); }
  return e;
}
export function svgEl(tag, attrs, ...kids) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null && v !== false) e.setAttribute(k, v);
  for (const kid of kids.flat()) if (kid) e.append(kid);
  return e;
}
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
export const lerp = (a, b, t) => a + (b - a) * t;
export const fmtTime = (t) => { const d = typeof t === 'number' ? new Date(t * 1000) : new Date(t); return isNaN(d) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); };
export const fmtNum = (n) => { n = +n || 0; return n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(Math.round(n)); };
export const fmtBytes = (b) => (b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : b >= 1e6 ? (b / 1e6).toFixed(1) + ' MB' : b >= 1e3 ? Math.round(b / 1e3) + ' KB' : (b || 0) + ' B');
export const stagger = (el) => { [...el.children].forEach((c, i) => c.style.setProperty('--i', i)); return el; };   // CSSOM is allowed by the CSP

export async function api(method, path, body) {
  const headers = { Authorization: 'Bearer ' + S.token };
  const opts = { method, headers };
  if (body !== undefined || method !== 'GET') { headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body === undefined ? {} : body); }
  const r = await fetch(path, opts);
  let data = null; try { data = await r.json(); } catch (e) { /* empty body */ }
  if (r.status === 401) { hooks.lock('The session was rejected. Open a fresh link from the terminal where Igris runs.'); throw new Error('unauthorized'); }
  if (!r.ok) { const err = new Error((data && data.error) || `HTTP ${r.status}`); err.status = r.status; err.data = data; throw err; }
  return data;
}
