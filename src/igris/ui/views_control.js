import { S, h, api, hooks, fmtTime, fmtNum, stagger } from './core.js';
import { icon } from './icons.js';
import { toast, fail } from './toast.js';

const sw = (checked, onchange, { disabled = false, label = '', aria = '' } = {}) =>
  h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked, disabled, 'aria-label': aria || label, onchange }), h('span', { class: 'track' }), label ? h('span', { class: 'lbl' }, label) : null);
const skeleton = (n = 3) => Array.from({ length: n }, () => h('div', { class: 'skeleton' }));
const title = (t, s) => [h('h2', { class: 'title' }, t), h('p', { class: 'sub' }, s)];

function tagEditor(ttl, help, items, onChange, placeholder) {
  const input = h('input', { type: 'text', placeholder, 'aria-label': ttl });
  const add = () => { const v = input.value.trim(); if (!v) return; input.value = ''; onChange([...items, v]); };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
  return h('div', { class: 'card' }, h('strong', null, ttl), help ? h('div', { class: 'muted small' }, help) : null,
    h('div', { class: 'tags' }, items.length ? items.map((it, i) => h('span', { class: 'tag' }, it, h('button', { 'aria-label': 'Remove ' + it, onclick: () => onChange(items.filter((_, j) => j !== i)) }, icon('x')))) : h('span', { class: 'muted small' }, 'None')),
    h('div', { class: 'row' }, input, h('button', { class: 'btn sm', onclick: add }, icon('plus'), 'Add')));
}
function dictEditor(ttl, help, obj, onChange, ph1, ph2) {
  const a = h('input', { type: 'text', placeholder: ph1, 'aria-label': ph1 }), b = h('input', { type: 'text', placeholder: ph2, 'aria-label': ph2 });
  const add = () => { const k = a.value.trim().toLowerCase(), v = b.value.trim(); if (!k || !v) return; onChange({ ...obj, [k]: v }); };
  return h('div', { class: 'card' }, h('strong', null, ttl), help ? h('div', { class: 'muted small' }, help) : null,
    h('div', { class: 'tags' }, Object.entries(obj).map(([k, v]) => h('span', { class: 'tag' }, `${k} → ${v}`, h('button', { 'aria-label': 'Remove ' + k, onclick: () => { const c = { ...obj }; delete c[k]; onChange(c); } }, icon('x'))))),
    h('div', { class: 'row' }, a, b, h('button', { class: 'btn sm', onclick: add }, icon('plus'), 'Add')));
}

export const permissions = {
  mount(el) { this.el = el; this.draw(); },
  async put(patch) { try { const r = await api('PUT', '/api/permissions', patch); S.data.policy = r.policy; S.data.tools = r.tools; this.draw(); toast('Saved.', 'ok', 2200); } catch (e) { fail(e); } },
  draw() {
    const P = S.data.policy, T = S.data.tools, sc = document.querySelector('.main'), scroll = sc ? sc.scrollTop : 0;
    const tiers = [[0, 'Read-only', 'Runs immediately.'], [1, 'Reversible tweaks', 'Runs immediately (rate-limited).'], [2, 'Recoverable changes', 'Asks for approval; can be remembered for a while.'], [3, 'Destructive or external', 'Always asks, every time. Only a click can approve it.']];
    const rows = (t) => h('tr', null, h('td', { class: 'mono small' }, t.name), h('td', null, h('span', { class: 'tier t' + t.tier }, 'T' + t.tier)),
      h('td', { class: 'small' }, t.description + (t.untrusted_output ? ' (reads outside content)' : '')),
      h('td', null, sw(t.enabled, (ev) => this.put({ disabled_tools: ev.target.checked ? P.disabled_tools.filter((x) => x !== t.name) : [...P.disabled_tools, t.name] }), { disabled: t.needs_injection && !P.input_injection, label: t.enabled ? 'on' : 'off', aria: 'Enable ' + t.name })));
    const view = h('div', { class: 'view' }, ...title('Permissions', 'What Igris may touch. Everything not listed is refused. The executor process enforces these rules itself, even if the assistant is wrong or manipulated.'),
      h('div', { class: 'card row' }, icon('shield'), h('strong', null, 'Keyboard & mouse control'), h('span', { class: P.input_injection ? 'warn-text' : 'muted' }, P.input_injection ? 'ENABLED: typing and clicks land in whatever window is active' : 'Off (recommended)'), h('span', { class: 'spacer' }),
        h('button', { class: 'btn ' + (P.input_injection ? '' : 'danger'), id: 'injectionBtn', onclick: () => { if (!P.input_injection && !confirm('Enable keyboard and mouse control?\n\nThe assistant could type or click in whatever window is active. Every such action will still ask for your approval.')) return; this.put({ input_injection: !P.input_injection }); } }, P.input_injection ? 'Turn off' : 'Turn on…')),
      tagEditor('Allowed folders', 'File tools may only read or change things inside these folders (never system folders or Igris’ own data).', P.allowed_folders, (v) => this.put({ allowed_folders: v }), 'C:\\Users\\you\\Documents\\Projects'),
      tagEditor('Script folders', 'Python scripts may only be run from here, after you approve each run.', P.script_dirs, (v) => this.put({ script_dirs: v }), 'C:\\Users\\you\\scripts'),
      tagEditor('Files Igris will never read', 'Name patterns (such as *.kdbx or id_rsa*). Credential-style files are blocked even inside allowed folders.', P.sensitive_globs || [], (v) => this.put({ sensitive_globs: v }), '*.kdbx'),
      dictEditor('Applications Igris may open or close', 'Name you say → program file (no paths).', P.apps, (v) => this.put({ apps: v }), 'name', 'program.exe'),
      dictEditor('Websites by name', 'Name you say → https address.', P.sites, (v) => this.put({ sites: v }), 'name', 'https://…'),
      tagEditor('Restrict to these domains (optional)', 'Empty = any public https site. Local and internal addresses are always blocked.', P.allowed_domains, (v) => this.put({ allowed_domains: v }), 'example.com'),
      h('div', { class: 'card row' }, h('label', { class: 'row' }, 'Approval window (seconds)', h('input', { type: 'number', min: '10', max: '600', value: String(P.confirm_ttl), id: 'ttlInput', 'aria-label': 'Approval window', onchange: (e) => this.put({ confirm_ttl: +e.target.value }) }))),
      h('h3', { class: 'sect' }, 'All tools'),
      ...tiers.map(([n, label, help]) => h('div', { class: 'card' }, h('div', { class: 'row' }, h('span', { class: 'tier t' + n }, 'T' + n), h('strong', null, label), h('span', { class: 'muted small' }, help)),
        h('table', { class: 'tooltbl' }, h('tbody', null, T.filter((t) => t.tier === n).map(rows))))));
    this.el.replaceChildren(view); if (sc) sc.scrollTop = scroll;
  },
};

export const memory = {
  mount(el) {
    this.items = []; this.q = '';
    this.list = h('div', { class: 'grid wide' }, ...skeleton(2));
    this.text = h('input', { type: 'text', id: 'memText', maxlength: '500', placeholder: 'A fact for Igris to remember…', 'aria-label': 'New memory' });
    this.cat = h('select', { 'aria-label': 'Category' }, ['note', 'profile', 'preference', 'task'].map((c) => h('option', { value: c }, c)));
    const add = async () => { const t = this.text.value.trim(); if (!t) return; try { await api('POST', '/api/memory', { text: t, category: this.cat.value }); this.text.value = ''; this.load(); } catch (e) { fail(e); } };
    this.text.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
    const search = h('input', { type: 'text', placeholder: 'Search memories…', 'aria-label': 'Search memories', oninput: (e) => { this.q = e.target.value.toLowerCase(); this.draw(); } });
    el.append(h('div', { class: 'view' }, ...title('Memory', 'Only what you ask Igris to remember, stored encrypted. Passwords, API keys, card and ID numbers are refused. Nothing is inferred about you.'),
      h('div', { class: 'card row' }, this.text, this.cat, h('button', { class: 'btn primary', id: 'memAdd', onclick: add }, icon('plus'), 'Remember')),
      h('div', { class: 'row' }, search, h('button', { class: 'btn', onclick: () => this.exportAll() }, icon('download'), 'Export JSON')), this.list));
    this.load();
  },
  async load() { try { this.items = (await api('GET', '/api/memory')).items; this.draw(); } catch (e) { fail(e); } },
  draw() {
    const items = this.items.filter((m) => !this.q || m.text.toLowerCase().includes(this.q));
    this.list.replaceChildren(...(items.length ? items.map((m, i) => { const c = h('div', { class: 'card hover', 'data-mem': m.id },
      h('div', { class: 'row' }, h('span', { class: 'pill s-declined' }, m.category), h('span', { class: 'spacer' }),
        h('button', { class: 'iconbtn' + (m.pinned ? ' on' : ''), 'aria-label': m.pinned ? 'Unpin' : 'Pin', title: m.pinned ? 'Unpin' : 'Pin', onclick: async () => { try { await api('PATCH', '/api/memory/' + m.id, { pinned: !m.pinned }); this.load(); } catch (e) { fail(e); } } }, icon('star'))),
      h('div', null, m.text), h('div', { class: 'row' }, h('span', { class: 'spacer' }), h('button', { class: 'btn sm danger', onclick: async () => { try { await api('DELETE', '/api/memory/' + m.id); this.load(); } catch (e) { fail(e); } } }, icon('trash'), 'Forget'))); c.style.setProperty('animation-delay', i * 40 + 'ms'); return c; })
      : [h('div', { class: 'empty card' }, icon('memory'), h('div', null, this.q ? 'No memory matches that search.' : 'Nothing stored yet. Say “remember that…” in chat, or add a fact above.'))]));
  },
  async exportAll() {
    try { const r = await api('GET', '/api/memory/export'); const a = h('a', { href: URL.createObjectURL(new Blob([JSON.stringify(r.items, null, 2)], { type: 'application/json' })), download: 'igris-memory.json' }); document.body.append(a); a.click(); a.remove(); } catch (e) { fail(e); }
  },
};

export const automations = {
  mount(el) {
    this.box = h('div', { class: 'grid wide' }, ...skeleton(2)); this.rem = h('div'); this.out = h('div');
    el.append(h('div', { class: 'view' }, ...title('Automations', 'Routines are saved lists of ordinary actions. Every step still goes through the permission rules and asks for approval where needed. A dry run shows what each step would do without doing it.'),
      this.box, this.out, h('h3', { class: 'sect' }, 'Reminders'), this.rem, h('div', { class: 'muted small' }, 'Create one by saying: “remind me to stretch in 10 minutes” or “set a timer for five minutes”.')));
    this.load(); const t = setInterval(() => this.load(), 20000); return () => clearInterval(t);
  },
  async load() {
    try {
      const [r, rm] = await Promise.all([api('GET', '/api/routines'), api('GET', '/api/reminders')]);
      this.box.replaceChildren(...Object.entries(r.routines).map(([name, rt]) => h('div', { class: 'card hover', 'data-routine': name },
        h('div', { class: 'row' }, icon('zap'), h('strong', null, name), h('span', { class: 'spacer' }), h('button', { class: 'btn sm', onclick: () => this.run(name, true) }, 'Dry run'), h('button', { class: 'btn sm primary', onclick: () => this.run(name, false) }, icon('play'), 'Run')),
        h('div', { class: 'muted small' }, rt.description || ''),
        h('div', { class: 'pipeline' }, rt.steps.flatMap((s, i) => [i ? h('span', { class: 'arrow' }, '→') : null, h('span', { class: 'step' }, s.tool + (Object.keys(s.args || {}).length ? '(' + Object.values(s.args).join(', ') + ')' : ''))])))));
      const mins = (due) => Math.max(0, Math.round((due * 1000 - Date.now()) / 60000));
      this.rem.replaceChildren(...(rm.reminders.length ? rm.reminders.map((x) => h('div', { class: 'card row' }, icon('bell'), h('span', null, x.text), h('span', { class: 'muted small' }, `in ${mins(x.due)} min (${fmtTime(x.due)})`), h('span', { class: 'spacer' }),
        h('button', { class: 'btn sm danger', onclick: async () => { try { await api('DELETE', '/api/reminders/' + x.id); this.load(); } catch (e) { fail(e); } } }, 'Cancel'))) : [h('div', { class: 'muted' }, 'No pending reminders.')]));
    } catch (e) { fail(e); }
  },
  async run(name, dry) {
    try {
      const r = await api('POST', `/api/routines/${encodeURIComponent(name)}/run`, { dry_run: dry });
      if (!dry) { toast(`Running “${name}”. Approvals (if any) appear in Chat.`, 'ok'); return; }
      this.out.replaceChildren(h('div', { class: 'card', id: 'dryRun' }, h('strong', null, `Dry run of “${name}” (nothing was changed)`),
        h('table', null, h('tbody', null, r.steps.map((s) => h('tr', null, h('td', { class: 'mono small' }, s.tool), h('td', null, s.summary), h('td', null, h('span', { class: 'pill ' + (s.decision === 'allow' ? 's-verified' : s.decision === 'confirm' ? 's-unverified' : 's-failed') }, s.decision === 'confirm' ? 'asks first' : s.decision)), h('td', { class: 'muted small' }, (s.reasons || []).join(' '))))))));
    } catch (e) { fail(e); }
  },
};

export const models = {
  mount(el) { this.el = el; this.found = {}; this.draw(); this.refresh(); },                    // draw now, then fetch fresh usage/status
  async refresh() { try { S.data = await api('GET', '/api/state'); hooks.updateHeader(); this.draw(); } catch (e) { fail(e); } },
  draw() {
    const D = S.data, order = D.settings.provider_order, rid = Object.fromEntries(D.providers.map((p) => [p.id, p])), u = D.usage || { tokens_today: 0, limit: 0 };
    const pct = u.limit ? Math.min(100, Math.round((u.tokens_today / u.limit) * 100)) : 0, fill = h('b');
    requestAnimationFrame(() => fill.style.setProperty('width', pct + '%'));
    const cards = D.settings.providers.map((p) => {
      const k = D.keys[p.id] || {}, r = rid[p.id], inChain = order.includes(p.id), found = this.found[p.id];
      const keyIn = h('input', { type: 'password', autocomplete: 'off', placeholder: k.saved ? '•••••••• saved (enter a new key to replace)' : 'Paste API key', 'aria-label': p.id + ' API key', id: 'key-' + p.id });
      const sel = h('select', { 'aria-label': p.id + ' model', id: 'model-' + p.id }, h('option', { value: '' }, p.model || '— choose a model —'));
      if (found) sel.replaceChildren(h('option', { value: '' }, '— choose a model —'), ...found.models.map((m) => h('option', { value: m, selected: m === p.model }, m + (m === found.suggested ? '  (suggested)' : ''))));
      const statusCls = !r || r.skipped ? 'muted' : r.last_error ? 'err-text' : 'ok-text';
      return h('div', { class: 'card hover', 'data-provider': p.id },
        h('div', { class: 'row' }, icon('key'), h('strong', null, p.id), h('span', { class: 'muted small mono' }, p.kind), h('span', { class: 'spacer' }), sw(inChain, (e) => this.setOrder(e.target.checked ? [...order, p.id] : order.filter((x) => x !== p.id)), { label: 'in use', aria: 'Use ' + p.id }),
          inChain && order.indexOf(p.id) > 0 ? h('button', { class: 'btn sm', onclick: () => this.setOrder(this.move(order, p.id, -1)) }, '↑ earlier') : null),
        h('div', { class: 'kv' }, h('span', null, 'Address'), h('span', { class: 'mono' }, p.base_url), h('span', null, 'Model'), h('span', { class: 'mono' }, p.model || 'not chosen'),
          h('span', null, 'Key'), h('span', { class: k.saved ? 'ok-text' : (p.needs_key ? 'warn-text' : 'muted') }, !p.needs_key ? 'not needed (local)' : k.saved ? `saved in ${k.backend}${k.secure ? '' : ' (NOT secure)'}` : 'not saved'),
          h('span', null, 'Status'), h('span', { class: statusCls }, r ? (r.skipped ? 'inactive: ' + r.skipped : r.breaker_open ? 'paused after errors (' + r.last_error + ')' : r.last_ok ? `working (${r.latency_ms} ms)` : 'ready') : 'inactive')),
        p.needs_key ? h('div', { class: 'row' }, keyIn, h('button', { class: 'btn sm primary', onclick: () => this.saveKey(p.id, keyIn) }, 'Save key'), k.saved ? h('button', { class: 'btn sm danger', onclick: () => this.delKey(p.id) }, 'Delete key') : null) : null,
        h('div', { class: 'row' }, sel, h('button', { class: 'btn sm', onclick: () => this.fetchModels(p.id) }, icon('refresh'), 'Fetch model list'), h('button', { class: 'btn sm primary', onclick: () => this.useModel(p.id, sel.value) }, 'Use this model'), h('button', { class: 'btn sm', onclick: () => this.test(p.id) }, 'Test connection')),
        h('div', { class: 'small', id: 'test-' + p.id }));
    });
    this.el.replaceChildren(h('div', { class: 'view' }, ...title('Models & Keys', 'Igris tries the providers in order and falls back to the next on errors. Keys are write-only: once saved they are never shown again. Model names change often, so pick one from the live list instead of typing it.'),
      !D.secure_secrets ? h('div', { class: 'banner' }, icon('alert'), 'No secure credential store is available, so keys cannot be saved safely. Install it with: python -m pip install keyring') : null,
      h('div', { class: 'card' }, h('div', { class: 'row' }, icon('activity'), h('strong', null, `Today: ${fmtNum(u.tokens_today)} tokens`), h('span', { class: 'muted small' }, u.limit ? `of your ${fmtNum(u.limit)} daily limit (local models are never counted)` : 'no daily limit set (Settings)')),
        u.limit ? h('div', { class: 'bar' }, fill) : null),
      h('div', { class: 'small muted' }, 'Order tried: ' + (order.length ? order.join(' → ') : 'none')), h('div', { class: 'grid wide stagger' }, ...cards)));
    stagger(this.el.querySelector('.stagger'));
  },
  move(order, id, d) { const a = order.slice(), i = a.indexOf(id), j = i + d; if (j < 0 || j >= a.length) return a; [a[i], a[j]] = [a[j], a[i]]; return a; },
  async setOrder(o) { try { await api('PUT', '/api/provider-order', { order: o }); await this.refresh(); } catch (e) { fail(e); } },
  async saveKey(id, input) { const v = input.value.trim(); if (!v) return; try { const r = await api('PUT', '/api/keys/' + id, { key: v }); input.value = ''; toast('Key saved in ' + r.backend + '.', 'ok'); await this.refresh(); } catch (e) { fail(e); } },
  async delKey(id) { try { await api('DELETE', '/api/keys/' + id); await this.refresh(); } catch (e) { fail(e); } },
  async fetchModels(id) { try { this.found[id] = await api('GET', '/api/models/' + id); this.draw(); toast(`${this.found[id].models.length} models found.`, 'ok'); } catch (e) { fail(e); } },
  async useModel(id, m) { if (!m) { toast('Choose a model first.', 'err'); return; } try { await api('PUT', '/api/providers/' + id, { model: m }); toast('Model set.', 'ok'); await this.refresh(); } catch (e) { fail(e); } },
  async test(id) {
    const out = document.getElementById('test-' + id); out.textContent = 'Testing…'; out.className = 'small muted';
    try { const r = await api('POST', `/api/providers/${id}/test`); out.className = 'small ' + (r.ok ? 'ok-text' : 'err-text'); out.textContent = r.ok ? `✔ reachable, key accepted, model found (${r.latency_ms} ms)` : `✘ ${r.message || r.code}`; }
    catch (e) { out.className = 'small err-text'; out.textContent = '✘ ' + e.message; }
  },
};
