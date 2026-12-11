import { S, h, svgEl, api, hooks, fmtTime, REDUCED } from './core.js';
import { icon } from './icons.js';
import { toast, fail } from './toast.js';
import { createOrb } from './orb.js';

const QUICK = [['system', 'Stats', 'system stats'], ['wifi', 'Network speed', 'network speed'], ['list', 'Processes', 'list processes'], ['mute', 'Mute', 'mute'],
               ['volume', 'Unmute', 'unmute'], ['camera', 'Screenshot', 'take a screenshot'], ['lock', 'Lock', 'lock the screen'], ['clock', 'Time', 'what time is it']];
const SUGGEST = [['volume', 'Set the volume', 'set volume to 30'], ['system', 'How is my computer doing?', 'system stats'], ['wifi', 'Check my network speed', 'network speed'],
                 ['camera', 'Take a screenshot', 'take a screenshot'], ['bell', 'Set a reminder', 'remind me to stretch in 10 minutes'], ['globe', 'Open YouTube', 'open youtube']];
const STATUS_ICON = { verified: 'check', unverified: 'alert', failed: 'x', denied: 'x', declined: 'x', expired: 'clock', cancelled: 'x' };
const CIRC = 2 * Math.PI * 24;
export const sendText = async (text) => { try { await api('POST', '/api/chat', { text }); } catch (e) { fail(e); } };

export const chat = {
  mount(el) {
    this.els = new Map(); this.cards = new Map(); this.hero = null; this.heroOrb = null; this.typingEl = null;
    this.banners = h('div'); this.list = h('div', { class: 'msgs', id: 'msgs', 'aria-live': 'polite' }); this.approvals = h('div', { class: 'approvals', id: 'approvals' });
    this.input = h('input', { type: 'text', id: 'chatInput', maxlength: '2000', autocomplete: 'off', placeholder: 'Ask anything, or try “set volume to 30”…', 'aria-label': 'Message' });
    const go = async () => { const t = this.input.value.trim(); if (!t) return; this.input.value = ''; try { await api('POST', '/api/chat', { text: t }); } catch (e) { fail(e); this.input.value = t; } };
    this.input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    this.voiceBtn = h('button', { class: 'iconbtn', id: 'voiceBtn', title: 'Listen for the wake word', 'aria-label': 'Voice', onclick: () => this.toggleVoice() }, icon('mic'));
    this.heard = h('div', { class: 'heard', id: 'heard' });
    const quick = h('div', { class: 'quick' }, QUICK.map(([ic, l, t]) => h('button', { onclick: () => sendText(t) }, icon(ic), l)));
    el.append(h('div', { class: 'chat' }, this.banners, this.list, this.approvals, quick, this.heard,
      h('div', { class: 'composer' }, this.input, this.voiceBtn, h('button', { class: 'send', id: 'sendBtn', 'aria-label': 'Send', onclick: go }, icon('send'))),
      h('div', { class: 'hint' }, 'Enter to send  ·  Ctrl K for commands  ·  anything risky asks you first')));
    this.sync(); this.renderBanners(); this.renderVoice(); this.input.focus();
    const timer = setInterval(() => this.tick(), 1000);
    return () => { clearInterval(timer); if (this.heroOrb) this.heroOrb.destroy(); this.heroOrb = null; this.list = null; };
  },
  onData() { if (this.list) this.renderBanners(); },
  renderBanners() {
    const d = S.data, b = [];
    if (!d.providers.filter((p) => !p.skipped).length && !d.demo) b.push(h('div', { class: 'banner' }, icon('info'), h('span', null, 'No language model is configured. Simple commands (volume, apps, stats, reminders…) still work. For open-ended requests, open '),
      h('a', { href: '#', onclick: (e) => { e.preventDefault(); hooks.go('models'); } }, 'Models & Keys'), '.'));
    if (d.panic) b.push(h('div', { class: 'banner red' }, icon('alert'), 'PANIC mode is on: every action except reading is blocked.'));
    this.banners.replaceChildren(...b);
  },
  scrollEnd(smooth = true) { this.list.scrollTo({ top: this.list.scrollHeight, behavior: smooth && !REDUCED ? 'smooth' : 'instant' }); },     // 'auto' would obey the CSS smooth scrolling
  sync() {                                                       // incremental: existing messages are never re-created (no flicker)
    if (!this.list) return;
    const near = this.list.scrollHeight - this.list.scrollTop - this.list.clientHeight < 160, ids = new Set(S.transcript.map((m) => m.id));
    for (const [id, el] of this.els) if (!ids.has(id)) { el.remove(); this.els.delete(id); }
    let added = false;
    for (const m of S.transcript) if (!this.els.has(m.id)) { const el = this.msgEl(m, true); this.els.set(m.id, el); this.list.insertBefore(el, this.typingEl && this.typingEl.parentNode ? this.typingEl : null); added = true; }
    const empty = S.transcript.length === 0;
    if (empty && !this.hero) this.showHero(); else if (!empty && this.hero) this.hideHero();
    this.typing();
    if (added && (near || S.transcript.length < 3)) this.scrollEnd();
  },
  renderMsgs() { this.sync(); },
  showHero() {
    this.heroOrb = createOrb(168, S.status);
    this.hero = h('div', { class: 'hero' }, h('div', { class: 'bigorb' }, this.heroOrb.canvas), h('h2', null, 'How can I help?'),
      h('p', null, 'I act on your computer, but only inside the limits you set. Anything risky asks you first.'),
      h('div', { class: 'suggest' }, SUGGEST.map(([ic, l, t], i) => { const b = h('button', { onclick: () => sendText(t) }, icon(ic), h('span', null, l)); b.style.setProperty('--i', i); return b; })));
    this.list.prepend(this.hero);
  },
  hideHero() { this.hero.remove(); this.hero = null; if (this.heroOrb) this.heroOrb.destroy(); this.heroOrb = null; },
  typing() {
    const on = ['thinking', 'acting'].includes(S.status) && S.pending.size === 0 && S.transcript.length > 0;
    if (on && !this.typingEl) { this.typingEl = h('div', { class: 'msg', id: 'typing' }, h('div', { class: 'avatar' }), h('div', { class: 'bubble typing' }, h('i'), h('i'), h('i'))); this.list.append(this.typingEl); this.scrollEnd(); }
    else if (!on && this.typingEl) { this.typingEl.remove(); this.typingEl = null; }
  },
  setStatus() { if (this.heroOrb) this.heroOrb.setState(S.status); if (this.list) this.typing(); },
  msgEl(m, animate) {
    const user = m.role === 'user';
    const copy = h('button', { class: 'copy', title: 'Copy', 'aria-label': 'Copy message', onclick: async () => { try { await navigator.clipboard.writeText(m.text); toast('Copied.', 'ok', 1800); } catch (e) { toast('Copying is not available here.', 'err'); } } }, icon('copy'));
    const col = h('div', null, h('div', { class: 'who' }, user ? 'You' : 'Igris', h('span', null, fmtTime(m.ts)), copy), h('div', { class: 'bubble' }, m.text));
    if (m.note) col.append(h('div', { class: 'note' }, 'Model comment (not verified): ' + m.note));
    if (m.outcomes && m.outcomes.length) col.append(h('div', { class: 'chips' }, m.outcomes.map((o) => h('div', { class: 'chip s-' + o.status, title: `${o.tool} (tier ${o.tier})` },
      icon(STATUS_ICON[o.status] || 'info'), h('span', { class: 'pill s-' + o.status }, o.status), h('span', { class: 'tier t' + o.tier }, 'T' + o.tier), h('span', { class: 'mono' }, o.tool),
      o.undoable && !S.undone.has(o.id) ? h('button', { class: 'btn sm', onclick: async (ev) => { ev.target.disabled = true; try { const r = await api('POST', `/api/actions/${o.id}/undo`); toast(r.message, r.ok ? 'ok' : 'err'); if (r.ok) { S.undone.add(o.id); const n = this.msgEl(m, false); this.els.get(m.id).replaceWith(n); this.els.set(m.id, n); } } catch (e) { fail(e); } } }, icon('undo'), 'Undo') : null))));
    return h('div', { class: `msg${user ? ' user' : ''}${m.error ? ' error' : ''}${animate ? '' : ' static'}`, 'data-id': m.id }, user ? [col, h('div', { class: 'avatar' }, 'YOU')] : [h('div', { class: 'avatar' }), col]);
  },
  renderApprovals() {
    if (!this.list) return;
    const before = this.cards.size;
    for (const [id, el] of this.cards) if (!S.pending.has(id)) { el.remove(); this.cards.delete(id); }
    for (const p of S.pending.values()) {
      if (this.cards.has(p.id)) continue;
      p.expiresAt = p.received + p.expires_in * 1000;
      const act = async (verb, remember) => { try { await api('POST', `/api/actions/${p.id}/${verb}`, { remember: !!remember }); } catch (e) { fail(e); } };
      const fg = svgEl('circle', { class: 'fg', cx: 29, cy: 29, r: 24, 'stroke-width': 5, 'stroke-dasharray': CIRC, 'stroke-dashoffset': 0 });
      const num = h('span', null, String(p.expires_in));
      const card = h('div', { class: 'approval', 'data-approval': p.id, role: 'alertdialog', 'aria-label': 'Approval needed: ' + p.summary },
        h('div', { class: 'ringbox' }, svgEl('svg', { viewBox: '0 0 58 58' }, svgEl('circle', { class: 'bg', cx: 29, cy: 29, r: 24, 'stroke-width': 5 }), fg), num),
        h('div', null, h('div', { class: 'row' }, h('span', { class: 'tier t' + p.tier }, 'T' + p.tier), h('strong', null, 'Approval needed')),
          h('div', { class: 'summary' }, p.summary),
          p.reasons && p.reasons.length ? h('ul', null, p.reasons.map((r) => h('li', null, r))) : null,
          h('div', { class: 'row' },
            h('button', { class: 'btn primary', onclick: () => act('approve', false) }, icon('check'), 'Approve'),
            p.grantable ? h('button', { class: 'btn', onclick: () => act('approve', true) }, `Approve & don't ask for ${S.data.policy.grant_minutes} min`) : null,
            h('button', { class: 'btn danger', 'data-deny': true, onclick: () => act('deny') }, icon('x'), 'Deny'),
            p.min_source === 'ui' ? h('span', { class: 'muted small' }, 'Only a click here can approve this; voice cannot.') : null)));
      card._fg = fg; card._num = num; card._p = p; this.cards.set(p.id, card); this.approvals.append(card);
    }
    this.tick();
    if (this.cards.size > before) {
      this.scrollEnd(false);                                      // instantly: the last message must never sit hidden behind the card
      const typing = document.activeElement === this.input && this.input.value.length > 0, deny = this.approvals.querySelector('[data-deny]');
      if (deny && !typing) deny.focus();                          // safe default: a stray Enter or Space can never approve
    }
  },
  tick() {
    for (const c of this.cards.values()) {
      const p = c._p, left = Math.max(0, Math.ceil((p.expiresAt - Date.now()) / 1000));
      c._num.textContent = String(left); c._fg.setAttribute('stroke-dashoffset', String(CIRC * (1 - left / p.expires_in)));
    }
  },
  renderVoice() {
    if (!this.voiceBtn) return;
    this.voiceBtn.classList.toggle('mic-on', !!S.voice.enabled); this.voiceBtn.title = S.voice.enabled ? 'Voice is listening (click to stop)' : 'Listen for the wake word';
    this.heard.textContent = S.voice.enabled && S.heard ? `Last heard: “${S.heard}”  (say “${S.data.settings.wake_word}” first)` : '';
  },
  async toggleVoice() {
    try { const r = await api('POST', '/api/voice', { enabled: !S.voice.enabled }); S.voice.enabled = r.enabled; this.renderVoice(); } catch (e) { fail(e); }
  },
};
