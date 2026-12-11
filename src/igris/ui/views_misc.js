import { S, h, svgEl, api, hooks, fmtTime, fmtBytes, fmtNum, stagger } from './core.js';
import { icon } from './icons.js';
import { toast, fail } from './toast.js';

const title = (t, s) => [h('h2', { class: 'title' }, t), h('p', { class: 'sub' }, s)];
const sw = (checked, onchange, { label = '', id = '', aria = '' } = {}) => h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked, id, 'aria-label': aria || label, onchange }), h('span', { class: 'track' }), label ? h('span', { class: 'lbl' }, label) : null);

function auditSummary(e) {
  const d = e.data || {};
  switch (e.event) {
    case 'input': return `${d.source || '?'} message, ${d.chars} chars${d.injection_hints && d.injection_hints.length ? ' ⚠ ' + d.injection_hints.join(', ') : ''}`;
    case 'decision': return `${d.tool} → ${String(d.kind).toUpperCase()} (T${d.tier})${d.tainted ? ' [after untrusted content]' : ''}${d.reasons && d.reasons[0] ? ': ' + d.reasons[0] : ''}`;
    case 'action.result': return `${d.tool}: ${d.status}${d.result ? ' — ' + d.result : ''}`;
    case 'response': return `${d.provider}/${d.model} ${d.latency_ms} ms${d.tool_calls && d.tool_calls.length ? ' → ' + d.tool_calls.join(', ') : ''}`;
    case 'permissions.changed': case 'settings.changed': return 'changed: ' + (d.keys || []).join(', ');
    default: return JSON.stringify(d).slice(0, 160);
  }
}
const rowClass = (e) => {
  const d = e.data || {};
  if (e.event === 'decision') return d.kind === 'deny' ? 'deny' : d.kind === 'confirm' ? 'confirm' : 'ok';
  if (e.event === 'action.result') return d.status === 'verified' ? 'ok' : ['failed', 'denied'].includes(d.status) ? 'deny' : 'confirm';
  return e.event === 'input' ? 'user' : 'sys';
};
const FILTERS = [['all', 'All', () => true], ['decision', 'Decisions', (e) => e.event === 'decision'], ['result', 'Results', (e) => e.event === 'action.result'], ['input', 'Your messages', (e) => e.event === 'input'],
                 ['response', 'Model calls', (e) => e.event === 'response'], ['change', 'Changes', (e) => /changed|saved|deleted|wiped|panic|export|reset/.test(e.event)]];

export const activity = {
  mount(el) {
    this.filter = 'all'; this.entries = [];
    this.body = h('div', { class: 'tl' }); this.verify = h('span', { id: 'chainStatus', class: 'small' }); this.count = h('span', { class: 'muted small', id: 'auditCount' });
    this.chips = h('div', { class: 'filters' }, FILTERS.map(([k, l]) => h('button', { 'data-f': k, class: k === 'all' ? 'on' : '', onclick: () => { this.filter = k; this.chips.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.f === k)); this.draw(); } }, l)));
    el.append(h('div', { class: 'view' }, ...title('Activity', 'Everything the assistant decided and did. The log is append-only and hash-chained: editing or deleting entries is detectable.'),
      h('div', { class: 'card' }, h('div', { class: 'row' }, this.chips, h('span', { class: 'spacer' }), this.count), h('div', { class: 'row' }, h('button', { class: 'btn', id: 'verifyBtn', onclick: () => this.doVerify() }, icon('shield'), 'Verify chain'), this.verify, h('span', { class: 'spacer' }), h('button', { class: 'btn', onclick: () => this.exportAll() }, icon('download'), 'Export JSON'))),
      h('div', { class: 'card' }, this.body)));
    this.load(); const t = setInterval(() => this.load(), 6000); return () => clearInterval(t);
  },
  refreshSoon() { clearTimeout(this._t); this._t = setTimeout(() => this.load(), 300); },
  async load() { try { const r = await api('GET', '/api/audit?limit=300'); this.entries = r.entries; this.count.textContent = `${r.count} entries total`; this.draw(); } catch (e) { fail(e); } },
  draw() {
    const f = FILTERS.find((x) => x[0] === this.filter)[2], rows = this.entries.filter(f).slice().reverse().slice(0, 200);
    this.body.replaceChildren(...(rows.length ? rows.map((e, i) => { const r = h('div', { class: 'tl-row ' + rowClass(e) }, h('span', { class: 't' }, fmtTime(e.ts)), h('span', { class: 'a' }, e.actor), h('span', null, h('span', { class: 'mono small muted' }, e.event + '  '), auditSummary(e))); r.style.setProperty('--i', Math.min(i, 12)); return r; })
      : [h('div', { class: 'empty' }, icon('activity'), h('div', null, 'Nothing here yet.'))]));
  },
  async doVerify() {
    try { const r = await api('POST', '/api/audit/verify'); this.verify.className = 'small ' + (r.ok ? 'ok-text' : 'err-text'); this.verify.textContent = r.ok ? `✔ chain intact (${r.entries} entries, anchor ${r.anchor})` : `✘ TAMPERING DETECTED at entry ${r.bad_seq}: ${r.reason}`; } catch (e) { fail(e); }
  },
  async exportAll() {
    try { const r = await api('GET', '/api/audit/export'); const a = h('a', { href: URL.createObjectURL(new Blob([JSON.stringify(r.entries, null, 2)], { type: 'application/json' })), download: 'igris-audit.json' }); document.body.append(a); a.click(); a.remove(); toast('Audit log exported.', 'ok', 2500); } catch (e) { fail(e); }
  },
};

export const doctor = {
  mount(el) {
    this.out = h('div'); this.live = h('input', { type: 'checkbox', id: 'liveCheck', 'aria-label': 'Also test model providers' });
    el.append(h('div', { class: 'view' }, ...title('Doctor', 'Real checks of this installation. Every line below was actually tested just now.'),
      h('div', { class: 'card row' }, h('button', { class: 'btn primary', id: 'runDoctor', onclick: () => this.run() }, icon('refresh'), 'Run checks'), h('label', { class: 'switch' }, this.live, h('span', { class: 'track' }), h('span', null, 'Also test model providers over the network'))), this.out));
    this.run();
  },
  async run() {
    this.out.replaceChildren(h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }));
    try {
      const r = await api('GET', '/api/doctor' + (this.live.checked ? '?live=1' : '')), groups = {};
      const sevIcon = { ok: 'check', info: 'info', warn: 'alert', error: 'x' };
      r.findings.forEach((f) => (groups[f.area] = groups[f.area] || []).push(f));
      const total = r.findings.length, okN = r.findings.filter((f) => f.severity === 'ok').length, errs = r.findings.filter((f) => f.severity === 'error').length, warns = r.findings.filter((f) => f.severity === 'warn').length;
      const C = 2 * Math.PI * 40, frac = total ? okN / total : 0, fg = svgEl('circle', { class: 'fg', cx: 48, cy: 48, r: 40, 'stroke-width': 9, 'stroke-dasharray': C, 'stroke-dashoffset': C });
      fg.style.setProperty('stroke', errs ? 'var(--red)' : warns ? 'var(--amber)' : 'var(--green)');
      requestAnimationFrame(() => requestAnimationFrame(() => fg.setAttribute('stroke-dashoffset', String(C * (1 - frac)))));
      let n = 0;
      this.out.replaceChildren(h('div', { class: 'card health', id: 'doctorSummary' }, h('div', { class: 'ringbig' }, svgEl('svg', { viewBox: '0 0 96 96' }, svgEl('circle', { class: 'bg', cx: 48, cy: 48, r: 40, 'stroke-width': 9 }), fg)),
        h('div', null, h('div', { class: 'score ' + (errs ? 'err-text' : warns ? 'warn-text' : 'ok-text') }, errs ? `${errs} problem${errs > 1 ? 's' : ''} need attention` : 'No errors'), h('div', { class: 'muted' }, `${warns} warning(s)  ·  ${okN} passed  ·  ${total} checks`))),
        ...Object.entries(groups).map(([area, fs]) => h('div', { class: 'card' }, h('div', { class: 'muted small mono' }, area.toUpperCase()),
          ...fs.map((f) => { const row = h('div', { class: 'finding', 'data-sev': f.severity }, h('span', { class: 'sev-' + f.severity }, icon(sevIcon[f.severity])), h('div', null, h('div', null, f.title), f.detail ? h('div', { class: 'muted small' }, f.detail) : null, f.fix ? h('div', { class: 'small warn-text' }, 'Fix: ' + f.fix) : null)); row.style.setProperty('--i', n++); return row; }))));
    } catch (e) { fail(e); this.out.replaceChildren(); }
  },
};

export const settings = {
  mount(el) {
    const holder = h('div', { class: 'view' }, ...title('Settings', 'How Igris behaves. Changes apply immediately; the port needs a restart.'), h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }));
    el.append(holder); this.holder = holder; this.load();
  },
  async load() {
    try {
      const [{ settings: s }, d] = await Promise.all([api('GET', '/api/settings'), api('GET', '/api/data')]); this.s = s;
      const field = (id, label, hint, input) => h('label', { class: 'field' }, label, input, hint ? h('span', { class: 'hint' }, hint) : null);
      const range = (id, min, max, val) => { const out = h('span', { class: 'rangeval' }, String(val)); const inp = h('input', { type: 'range', id, min, max, value: String(val), oninput: (e) => { out.textContent = e.target.value; } }); return [inp, out]; };
      const sel = (id, opts, val) => h('select', { id }, opts.map((o) => h('option', { value: o, selected: o === val }, o)));
      const [hist, histOut] = range('set-history_turns', 2, 50, s.history_turns), [steps, stepsOut] = range('set-max_steps', 1, 12, s.max_steps);
      this.f = {
        wake_word: h('input', { type: 'text', id: 'set-wake_word', value: s.wake_word, maxlength: '20' }), stt_model: sel('set-stt_model', ['tiny', 'base', 'small', 'medium'], s.stt_model),
        stt_language: h('input', { type: 'text', id: 'set-stt_language', value: s.stt_language, maxlength: '3' }), history_turns: hist, max_steps: steps,
        daily_token_limit: h('input', { type: 'number', id: 'set-daily_token_limit', min: '0', value: String(s.daily_token_limit) }), theme: sel('set-theme', ['auto', 'dark', 'light'], s.theme),
        log_level: sel('set-log_level', ['DEBUG', 'INFO', 'WARNING', 'ERROR'], s.log_level), port: h('input', { type: 'number', id: 'set-port', min: '0', max: '65535', value: String(s.port) }),
        open_browser: h('input', { type: 'checkbox', id: 'set-open_browser', checked: s.open_browser, 'aria-label': 'Open the browser at start' }),
      };
      const num = new Set(['history_turns', 'max_steps', 'daily_token_limit', 'port']);
      const save = async () => {
        const patch = {};
        for (const [k, el] of Object.entries(this.f)) { const v = el.type === 'checkbox' ? el.checked : num.has(k) ? Number(el.value) : el.value; if (v !== s[k]) patch[k] = v; }
        if (!Object.keys(patch).length) { toast('Nothing changed.', '', 1800); return; }
        try { const r = await api('PUT', '/api/settings', patch); Object.assign(S.data.settings, r.settings); S.data.theme = r.settings.theme; if (patch.theme) hooks.applyTheme(patch.theme); toast('Settings saved.', 'ok', 2200); this.load(); } catch (e) { fail(e); }
      };
      const tile = (label, value) => h('div', { class: 'card' }, h('div', { class: 'muted small mono' }, label), h('div', { class: 'big' }, String(value)));
      const targets = [['chat', 'Chat history', d.chat], ['memory', 'Memories', d.memory], ['reminders', 'Reminders', d.reminders], ['trash', `Trash (${fmtBytes(d.trash_bytes)})`, d.trash_items], ['usage', 'Usage history', d.usage_days], ['audit', 'Audit log (starts a new chain)', d.audit]];
      const boxes = targets.map(([k, l, n]) => ({ k, el: h('input', { type: 'checkbox', 'data-wipe': k, 'aria-label': 'Erase ' + l }), l, n }));
      const confirmIn = h('input', { type: 'text', id: 'wipeConfirm', placeholder: 'Type WIPE to enable', autocomplete: 'off', 'aria-label': 'Type WIPE to confirm' });
      const wipeBtn = h('button', { class: 'btn danger', id: 'wipeBtn', disabled: true, onclick: async () => {
        const what = boxes.filter((b) => b.el.checked).map((b) => b.k);
        try { const r = await api('POST', '/api/data/wipe', { what, confirm: confirmIn.value }); toast('Erased: ' + Object.keys(r.erased).join(', '), 'ok'); await hooks.reload(); this.load(); } catch (e) { fail(e); } } }, icon('trash'), 'Erase selected');
      const refresh = () => { wipeBtn.disabled = !(confirmIn.value === 'WIPE' && boxes.some((b) => b.el.checked)); };
      confirmIn.addEventListener('input', refresh); boxes.forEach((b) => b.el.addEventListener('change', refresh));
      this.holder.replaceChildren(...title('Settings', 'How Igris behaves. Changes apply immediately; the port needs a restart.'),
        h('div', { class: 'card' }, h('div', { class: 'form' },
          field('wake', 'Wake word', 'Say this first to give a voice command.', this.f.wake_word), field('theme', 'Theme', 'Auto follows your system.', this.f.theme),
          field('stt', 'Speech model', 'Bigger = more accurate, slower.', this.f.stt_model), field('lang', 'Speech language', 'Two-letter code, pinned so noise is not “heard” as other languages.', this.f.stt_language),
          h('label', { class: 'field' }, h('span', null, 'Conversation memory (turns)', histOut), this.f.history_turns), h('label', { class: 'field' }, h('span', null, 'Max steps per request', stepsOut), this.f.max_steps),
          field('tok', 'Daily token limit', '0 = unlimited. Counts remote providers only; local models are free.', this.f.daily_token_limit), field('log', 'Log level', null, this.f.log_level),
          field('port', 'Port', '0 = random each start. Needs a restart.', this.f.port), h('label', { class: 'switch' }, this.f.open_browser, h('span', { class: 'track' }), h('span', null, 'Open the browser at start'))),
          h('div', { class: 'row' }, h('span', { class: 'spacer' }), h('button', { class: 'btn primary', id: 'saveSettings', onclick: save }, icon('check'), 'Save settings'))),
        h('h3', { class: 'sect' }, 'Your data'),
        h('div', { class: 'card' }, h('div', { class: 'kv' }, h('span', null, 'Data folder'), h('span', { class: 'mono small' }, d.home), h('span', null, 'Memories'), h('span', null, String(d.memory)), h('span', null, 'Audit entries'), h('span', null, String(d.audit)), h('span', null, 'Trash'), h('span', null, `${d.trash_items} item(s), ${fmtBytes(d.trash_bytes)}`))),
        h('div', { class: 'card danger-zone' }, h('strong', null, 'Erase data'), h('div', { class: 'muted small' }, 'Permanent. Tick what to erase, type WIPE, then confirm. Your settings, permissions and API keys are not touched.'),
          h('div', { class: 'tags' }, boxes.map((b) => h('label', { class: 'switch' }, b.el, h('span', { class: 'track' }), h('span', { class: 'small' }, `${b.l} · ${b.n}`)))), h('div', { class: 'row' }, confirmIn, wipeBtn)),
        h('h3', { class: 'sect' }, 'Keyboard shortcuts'),
        h('div', { class: 'card' }, h('div', { class: 'kv' }, ...[['Ctrl K', 'Command palette'], ['/', 'Focus the chat box'], ['?', 'Show shortcuts'], ['Ctrl+Alt+Shift+Esc', 'Panic (global, works in any app)'], ['Esc', 'Close dialogs']].flatMap(([k, v]) => [h('span', { class: 'mono' }, k), h('span', null, v)]))));
    } catch (e) { fail(e); }
  },
};
