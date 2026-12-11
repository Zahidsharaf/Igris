import { S, h, api, stagger, fmtBytes } from './core.js';
import { icon } from './icons.js';
import { fail } from './toast.js';
import { LineChart, Gauge } from './charts.js';
import { countTo } from './fx.js';

function gaugeCard(id, label, opts) {
  const canvas = h('canvas', { id: id + 'Gauge' }), val = h('div', { class: 'val', id: id + 'Val' }, '—'), sub = h('div', { class: 'small muted', id: id + 'Sub' });
  return { card: h('div', { class: 'card gauge' }, h('div', { class: 'wrap' }, canvas, val), h('div', { class: 'lab' }, label), sub), gauge: new Gauge(canvas, opts), val, sub };
}
export const system = {
  mount(el) {
    const cpu = gaugeCard('cpu', 'CPU'), mem = gaugeCard('mem', 'Memory'), disk = gaugeCard('disk', 'Disk', { thresholds: [75, 92] }), bat = gaugeCard('bat', 'Battery', { thresholds: [60, 85], invert: true });
    const c1 = h('canvas', { class: 'chart', id: 'cpuSpark' }), c2 = h('canvas', { class: 'chart', id: 'netSpark' });
    const procs = h('tbody');
    el.append(h('div', { class: 'view' },
      h('h2', { class: 'title' }, 'System'), h('p', { class: 'sub' }, 'Live readings measured on this computer. Network figures are current traffic through your adapters, not the maximum speed of your connection. Hover a chart for exact values.'),
      stagger(h('div', { class: 'gauges stagger' }, cpu.card, mem.card, disk.card, bat.card)),
      h('div', { class: 'grid wide' },
        h('div', { class: 'card' }, h('div', { class: 'legend' }, h('span', null, h('i', { class: 'lg-cpu' }), 'CPU %'), h('span', null, h('i', { class: 'lg-mem' }), 'Memory %')), c1),
        h('div', { class: 'card' }, h('div', { class: 'legend' }, h('span', null, h('i', { class: 'lg-down' }), 'Download'), h('span', null, h('i', { class: 'lg-up' }), 'Upload'), h('span', { id: 'netNow', class: 'tab' }, '')), c2)),
      h('h3', { class: 'sect' }, 'Top processes by memory'),
      h('div', { class: 'card' }, h('table', null, h('thead', null, h('tr', null, h('th', null, 'Process'), h('th', null, 'Share'), h('th', null, 'Memory'))), procs))));
    const lg = (cls, v) => { const i = el.querySelector('.' + cls); if (i) i.style.setProperty('background', `var(--${v})`); };
    lg('lg-cpu', 'cyan'); lg('lg-mem', 'violet'); lg('lg-down', 'green'); lg('lg-up', 'amber');
    const chart1 = new LineChart(c1, { series: [{ key: 'cpu', label: 'CPU', color: 'cyan' }, { key: 'mem', label: 'Mem', color: 'violet' }], max: 100, unit: '%', decimals: 0 });
    const chart2 = new LineChart(c2, { series: [{ key: 'down', label: 'Down', color: 'green' }, { key: 'up', label: 'Up', color: 'amber' }], minMax: 1, unit: ' Mb/s', decimals: 2 });
    let n = 0, dead = false;
    const poll = async () => {
      try {
        const s = await api('GET', '/api/stats' + (n++ % 3 === 0 ? '?procs=1' : '')); if (dead) return;
        chart1.push({ cpu: s.cpu, mem: s.mem }); chart2.push({ down: s.net_down_mbps, up: s.net_up_mbps });
        cpu.gauge.set(s.cpu); countTo(cpu.val, s.cpu, { suffix: '%' }); cpu.sub.textContent = '';
        mem.gauge.set(s.mem); countTo(mem.val, s.mem, { suffix: '%' }); mem.sub.textContent = `${s.mem_used_gb} / ${s.mem_total_gb} GB`;
        if (s.disk != null) { disk.gauge.set(s.disk); countTo(disk.val, s.disk, { suffix: '%' }); } else disk.val.textContent = 'n/a';
        if (s.battery != null) { bat.gauge.set(s.battery); countTo(bat.val, s.battery, { suffix: '%' }); bat.sub.textContent = s.plugged ? 'plugged in' : 'on battery'; } else { bat.gauge.set(null); bat.val.textContent = '—'; bat.sub.textContent = 'no battery'; }
        el.querySelector('#netNow').textContent = `↓ ${s.net_down_mbps.toFixed(2)}  ↑ ${s.net_up_mbps.toFixed(2)} Mb/s`;
        if (s.processes) { const top = Math.max(1, ...s.processes.map((p) => p.mem_mb)); procs.replaceChildren(...s.processes.map((p) => { const b = h('b'); requestAnimationFrame(() => b.style.setProperty('width', Math.round((p.mem_mb / top) * 100) + '%')); return h('tr', null, h('td', null, p.name), h('td', null, h('div', { class: 'bar' }, b)), h('td', { class: 'mono tab' }, p.mem_mb + ' MB')); })); }
      } catch (e) { if (e.message !== 'unauthorized') { /* offline: keep the last picture */ } }
    };
    poll(); const t = setInterval(poll, 2000);
    return () => { dead = true; clearInterval(t); chart1.destroy(); chart2.destroy(); [cpu, mem, disk, bat].forEach((g) => g.gauge.destroy()); };
  },
};
