import { S, h, $, api, hooks, REDUCED, fmtNum } from './core.js';
import { icon } from './icons.js';
import { toast, fail } from './toast.js';
import { createOrb } from './orb.js';
import { startBackground, invalidatePalette, ripple, activeLoops } from './fx.js';
import { openPalette, paletteOpen } from './palette.js';
import { chat, sendText } from './views_chat.js';
import { system } from './views_system.js';
import { permissions, memory, automations, models } from './views_control.js';
import { activity, doctor, settings } from './views_misc.js';

const NAV = [['chat', 'Chat', 'chat'], ['activity', 'Activity', 'activity'], ['system', 'System', 'system'], ['sep'], ['permissions', 'Permissions', 'shield'], ['memory', 'Memory', 'memory'],
             ['automations', 'Automations', 'zap'], ['models', 'Models & Keys', 'key'], ['doctor', 'Doctor', 'doctor'], ['settings', 'Settings', 'settings']];
const views = { chat, activity, system, permissions, memory, automations, models, doctor, settings };
const STATUS_TEXT = { idle: 'Standby', thinking: 'Thinking', acting: 'Acting', awaiting_approval: 'Needs your approval', error: 'Error', panic: 'PANIC MODE' };
let mainEl, headerOrb, indicator, cleanup = null; const navBtns = {};

// ── theme ──────────────────────────────────────────────────────────────────
const effectiveTheme = (pref) => (pref === 'auto' ? (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark') : pref || 'dark');
function applyTheme(pref) {
  document.documentElement.dataset.theme = effectiveTheme(pref); invalidatePalette();
  if (headerOrb) headerOrb.refreshTheme();
  const b = $('#themeBtn'); if (b) b.replaceChildren(icon(document.documentElement.dataset.theme === 'light' ? 'sun' : 'moon'));
}
async function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  applyTheme(next); S.data.theme = next;
  try { await api('PUT', '/api/settings', { theme: next }); } catch (e) { fail(e); }
}
hooks.applyTheme = applyTheme;

// ── session ────────────────────────────────────────────────────────────────
async function initToken() {
  // The address carries a ONE-TIME code, never the session token. Spend it immediately and scrub the address bar.
  const m = location.hash.match(/code=([\w\-]+)/);
  if (m) {
    history.replaceState(null, '', location.pathname);
    try {
      const r = await fetch('/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: m[1] }) });
      if (r.ok) sessionStorage.setItem('igris_token', (await r.json()).token);
      else { showLock('This launch link was already used or has expired. Press Enter in the terminal where Igris runs for a fresh one.'); return false; }
    } catch (e) { showLock('Could not reach Igris: ' + e.message); return false; }
  }
  S.token = sessionStorage.getItem('igris_token');
  return true;
}
function showLock(msg) {
  const orb = createOrb(120, 'offline');
  $('#app').replaceChildren(h('div', { class: 'lock' }, h('div', { class: 'bigorb' }, orb.canvas), h('h2', { class: 'title' }, 'IGRIS is locked'), h('p', { class: 'sub' }, msg || 'No session.'),
    h('p', { class: 'muted' }, 'Open the address printed in the terminal where Igris is running. It works once and changes every time Igris starts.')));
}
hooks.lock = showLock;

// ── state + events ─────────────────────────────────────────────────────────
async function loadState() {
  S.data = await api('GET', '/api/state');
  S.pending = new Map(S.data.pending.map((p) => [p.id, { ...p, received: Date.now() }]));
  S.transcript = S.data.transcript.slice(); S.lastId = S.data.last_event_id || 0;
}
hooks.reload = async () => { await loadState(); updateHeader(); if (S.view === 'chat') { chat.sync(); chat.renderApprovals(); } };
let refreshTimer = null;
function refreshSoon() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => { try { S.data = await api('GET', '/api/state'); updateHeader(); const v = views[S.view]; if (v.onData) v.onData(); } catch (e) { /* ignore */ } }, 250);
}
function onEvent(type, d, id) {
  if (id) S.lastId = Math.max(S.lastId, id);
  switch (type) {
    case 'chat.message': if (!S.transcript.some((m) => m.id === d.id)) S.transcript.push(d); if (S.view === 'chat') chat.sync(); break;
    case 'status': S.status = d.state; updateHeader(); if (S.view === 'chat') chat.setStatus(); break;
    case 'action.needs_approval': S.pending.set(d.id, { ...d, received: Date.now() }); updateHeader(); if (S.view === 'chat') chat.renderApprovals(); else toast('An action needs your approval (open Chat).', ''); break;
    case 'action.approval_resolved': S.pending.delete(d.id); updateHeader(); if (S.view === 'chat') { chat.renderApprovals(); chat.setStatus(); } break;
    case 'action.result': if (S.view === 'activity') activity.refreshSoon(); break;
    case 'panic': if (S.data) S.data.panic = d.on; updateHeader(); toast(d.on ? 'PANIC mode ON: only read-only actions run.' : 'Panic cleared.', d.on ? 'err' : 'ok'); if (S.view === 'chat') chat.renderBanners(); break;
    case 'error': toast(d.message || 'Error', 'err'); break;
    case 'reminder.fired': toast('Reminder: ' + d.text, 'ok', 9000); break;
    case 'voice.state': S.voice.enabled = d.enabled; if (S.view === 'chat') chat.renderVoice(); break;
    case 'voice.heard': S.heard = d.text; if (S.view === 'chat') chat.renderVoice(); break;
    case 'providers.changed': case 'permissions.changed': case 'settings.changed': case 'turn.finished': refreshSoon(); break;
    case 'data.wiped': hooks.reload(); break;
    default: break;
  }
}
async function connectEvents() {
  for (;;) {
    try {
      const r = await fetch('/api/events?since=' + S.lastId, { headers: { Authorization: 'Bearer ' + S.token } });
      if (r.status === 401) { showLock('The session was rejected.'); return; }
      if (!r.ok) throw new Error('events ' + r.status);
      S.conn = true; updateHeader();
      const reader = r.body.getReader(), dec = new TextDecoder(); let buf = '';
      for (;;) {
        const { done, value } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i); buf = buf.slice(i + 2); let ev = 'message', id = 0, data = '';
          for (const line of chunk.split('\n')) { if (line.startsWith('event: ')) ev = line.slice(7); else if (line.startsWith('id: ')) id = +line.slice(4); else if (line.startsWith('data: ')) data += line.slice(6); }
          if (data) { try { onEvent(ev, JSON.parse(data), id); } catch (e) { console.error('event error', e); } }
        }
      }
    } catch (e) { /* reconnect below */ }
    S.conn = false; updateHeader(); await new Promise((r) => setTimeout(r, 2000));
  }
}

// ── shell ──────────────────────────────────────────────────────────────────
function buildShell() {
  headerOrb = createOrb(46, 'idle');
  const orb = h('div', { class: 'orb st-idle', id: 'orb', role: 'img', 'aria-label': 'Assistant status' }, headerOrb.canvas);
  const usageChip = h('div', { class: 'usage-chip', id: 'usageChip', title: 'Tokens used today (remote models)' }, icon('activity'), h('span', { id: 'usageText' }, '0 tokens'));
  const hdr = h('header', { class: 'hdr' },
    h('div', { class: 'brand' }, orb, h('div', null, h('h1', null, 'IGRIS'), h('small', null, 'Permissioned local assistant'))), S.data.demo ? h('span', { class: 'demo-pill' }, 'DEMO') : null, h('div', { class: 'spacer' }),
    h('button', { class: 'palette-btn', id: 'paletteBtn', onclick: () => openPalette(paletteItems()), 'aria-label': 'Open command palette' }, icon('search'), h('span', null, 'Search or run a command'), h('kbd', null, 'Ctrl K')),
    h('div', { class: 'spacer' }), usageChip, h('span', { class: 'badge-pending', id: 'pendBadge', hidden: true }),
    h('div', { class: 'stat' }, h('span', { class: 'dot', id: 'connDot', title: 'connection' }), h('span', { id: 'statusText' }, 'Standby')),
    h('button', { class: 'iconbtn', id: 'themeBtn', title: 'Toggle theme', 'aria-label': 'Toggle theme', onclick: toggleTheme }, icon('moon')),
    h('button', { class: 'panic-btn', id: 'panicBtn', title: 'Stop everything and block all actions except reading', onclick: async () => { try { await api('POST', '/api/panic', { on: !S.data.panic }); } catch (e) { fail(e); } } }, 'PANIC'));
  indicator = h('div', { class: 'nav-indicator' });
  const nav = h('nav', { class: 'nav', 'aria-label': 'Sections' }, indicator);
  for (const [id, label, ic] of NAV) {
    if (id === 'sep') { nav.append(h('div', { class: 'group' }, 'Control')); continue; }
    const b = h('button', { class: 'nav-item', 'data-view': id, title: label, onclick: () => go(id) }, icon(ic), h('span', { class: 'lbl' }, label)); navBtns[id] = b; nav.append(b);
  }
  mainEl = h('main', { class: 'main', id: 'main' });
  $('#app').replaceChildren(h('div', { class: 'app' }, hdr, nav, mainEl));
  applyTheme(S.data.theme);
  window.addEventListener('resize', moveIndicator);
}
function moveIndicator() {
  const b = navBtns[S.view]; if (!b || !indicator) return;
  indicator.style.setProperty('transform', `translateY(${b.offsetTop + (b.offsetHeight - 30) / 2}px)`);
}
export function go(view) {
  if (typeof cleanup === 'function') { try { cleanup(); } catch (e) { /* ignore */ } } cleanup = null;
  S.view = view;
  for (const [id, b] of Object.entries(navBtns)) { b.classList.toggle('active', id === view); if (id === view) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); }
  moveIndicator();
  mainEl.replaceChildren(); mainEl.scrollTop = 0;
  if (S.data.demo) mainEl.append(h('div', { class: 'demo-banner', role: 'status' }, 'DEMO MODE · actions are simulated; nothing here controls your computer'));
  const holder = h('div', { class: 'holder' }); mainEl.append(holder);
  const c = views[view].mount(holder); if (typeof c === 'function') cleanup = c;
}
hooks.go = go;
function updateHeader() {
  const orbEl = $('#orb'); if (!orbEl) return;
  const st = !S.conn ? 'offline' : S.data && S.data.panic ? 'panic' : S.status;
  orbEl.className = 'orb st-' + st; headerOrb.setState(st);
  $('#statusText').textContent = !S.conn ? 'Disconnected' : STATUS_TEXT[st] || st; $('#connDot').className = 'dot ' + (S.conn ? 'on' : 'off');
  const n = S.pending.size, b = $('#pendBadge'); b.hidden = n === 0; b.textContent = `${n} awaiting approval`;
  const pb = $('#panicBtn'), p = !!(S.data && S.data.panic); pb.className = 'panic-btn' + (p ? ' active' : ''); pb.textContent = p ? 'PANIC ON — CLICK TO CLEAR' : 'PANIC';
  const u = S.data && S.data.usage; if (u) { $('#usageText').textContent = u.limit ? `${fmtNum(u.tokens_today)} / ${fmtNum(u.limit)} tokens` : `${fmtNum(u.tokens_today)} tokens`; }
}

// ── command palette + shortcuts ────────────────────────────────────────────
function paletteItems() {
  const items = NAV.filter((n) => n[0] !== 'sep').map(([id, label, ic]) => ({ group: 'Go to', label: label, icon: ic, hint: id === 'chat' ? '/' : '', run: () => go(id) }));
  const cmd = (label, text, ic) => ({ group: 'Run', label, hint: text, icon: ic, run: () => { go('chat'); sendText(text); } });
  items.push(cmd('Set volume to 30', 'set volume to 30', 'volume'), cmd('Mute', 'mute', 'mute'), cmd('Unmute', 'unmute', 'volume'), cmd('System stats', 'system stats', 'system'), cmd('Network speed', 'network speed', 'wifi'),
    cmd('List processes', 'list processes', 'list'), cmd('Take a screenshot', 'take a screenshot', 'camera'), cmd('Lock the screen', 'lock the screen', 'lock'), cmd('What time is it', 'what time is it', 'clock'));
  for (const r of S.data.routines || []) items.push({ group: 'Routines', label: `Run routine: ${r}`, icon: 'zap', run: async () => { try { await api('POST', `/api/routines/${encodeURIComponent(r)}/run`, { dry_run: false }); toast(`Running “${r}”.`, 'ok'); } catch (e) { fail(e); } } });
  items.push({ group: 'App', label: S.data.panic ? 'Clear panic mode' : 'Panic: stop everything', icon: 'stop', run: () => $('#panicBtn').click() }, { group: 'App', label: 'Toggle light / dark theme', icon: 'moon', run: toggleTheme },
    { group: 'App', label: 'Keyboard shortcuts', icon: 'help', hint: '?', run: showHelp });
  return items;
}
function showHelp() {
  const close = () => ov.remove();
  const ov = h('div', { class: 'overlay', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Keyboard shortcuts', onmousedown: (e) => { if (e.target === ov) close(); } },
    h('div', { class: 'modal' }, h('h3', null, 'Keyboard shortcuts'), h('div', { class: 'kv' }, ...[['Ctrl K', 'Command palette'], ['/', 'Focus the chat box'], ['?', 'This help'], ['Esc', 'Close dialogs'], ['Ctrl+Alt+Shift+Esc', 'Panic (global, Windows)']].flatMap(([k, v]) => [h('kbd', null, k), h('span', null, v)])),
      h('div', { class: 'row' }, h('span', { class: 'spacer' }), h('button', { class: 'btn', onclick: close }, 'Close'))));
  ov.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); }); document.body.append(ov); ov.querySelector('button').focus();
}
document.addEventListener('keydown', (e) => {
  if (!S.data) return;
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement && document.activeElement.tagName);
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(paletteItems()); }
  else if (!typing && !paletteOpen() && e.key === '/' && !e.ctrlKey && !e.metaKey) { e.preventDefault(); go('chat'); setTimeout(() => { const i = $('#chatInput'); if (i) i.focus(); }, 30); }
  else if (!typing && !paletteOpen() && e.key === '?') { e.preventDefault(); showHelp(); }
});
document.addEventListener('pointerdown', (e) => { const b = e.target.closest && e.target.closest('.btn'); if (b && !b.disabled) ripple(b, e); });
matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { if (S.data && S.data.theme === 'auto') applyTheme('auto'); });
window.__igrisDebug = { loops: activeLoops, view: () => S.view };                       // read-only, for tests

// ── boot ───────────────────────────────────────────────────────────────────
async function boot() {
  startBackground($('#bg'));
  if (!(await initToken())) return;
  if (!S.token) { showLock('Open the address printed in the terminal where Igris is running.'); return; }
  try { await loadState(); } catch (e) { if (e.message !== 'unauthorized') showLock('Could not reach Igris: ' + e.message); return; }
  buildShell(); updateHeader(); go('chat'); connectEvents();
}
boot();
