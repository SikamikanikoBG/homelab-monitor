// Lift the two chart renderers from the dashboard, without a Chart.js dependency.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(__dirname + '/../../static/dashboard.html', 'utf8');
const nodes = {};
for (const id of ['gpumetric', 'gpucombined']) {
  const tag = html.match(new RegExp('<canvas id="' + id + '"[^>]*>'))[0];
  assert.match(tag, /role="img"/);
  assert.ok(tag.includes('aria-describedby="' + id + '-summary"'));
  assert.ok(html.includes('id="' + id + '-summary"'));
  nodes[id] = {setAttribute(k, v) { this[k] = v; }};
  nodes[id + '-summary'] = {};
}
const ctx = {
  document: {getElementById: id => nodes[id]},
  I18N: {t: (_, fallback) => fallback},
  mk() {}, cv() {}, gpuCardColor() {}, fmtLabels() {},
  GPU_SEL_CARD: null, GPU_METRIC: 'temp',
  GPU_METRICS: {
    temp: {label: () => 'Temp', fmt: v => v + '°'},
    util: {label: () => 'Util', fmt: v => v + '%'},
  },
};
for (const name of ['gpuNow', 'gpuChartSummary', 'renderGpuMetricChart', 'renderGpuCombined']) {
  const start = html.indexOf('function ' + name + '(');
  vm.runInNewContext(html.slice(start, html.indexOf('\n}', start) + 2), ctx);
}
const d = {online: true, cards: [{idx: 2, present: true, series: {
  temp: [null, -2, -5], util: [80, 0], vram: [2048, 1024], temp_max: [65, null],
}}], combined: {temp_max: [65, null]}};
ctx.renderGpuMetricChart(d);
assert.match(nodes.gpumetric['aria-label'], /Temp/);
assert.match(nodes['gpumetric-summary'].textContent, /GPU 2.*Peak -2°.*Now -5°/);
ctx.GPU_METRIC = 'util';
ctx.renderGpuMetricChart(d);
assert.match(nodes.gpumetric['aria-label'], /Util/);
assert.match(nodes['gpumetric-summary'].textContent, /Peak 80%.*Now 0%/);
ctx.renderGpuCombined(d);
assert.match(nodes.gpucombined['aria-label'], /All cards combined/);
const combined = nodes['gpucombined-summary'].textContent;
assert.match(combined, /GPU 2 VRAM.*Peak 2.00 GB.*Now 1.00 GB/);
assert.match(combined, /Hottest card.*Peak 65/);
assert.doesNotMatch(combined, /Now 65/);
// Every mix of two cards and a host. The second card is the hotter one, so a stopped
// card's last sample would win if it were taken for a current one.
const states = {
  running: {present: true, tail: true},
  skipped: {present: true, tail: false},   // running, newest sample missing
  stopped: {present: false, tail: true},   // history ends on its last sample
  gone: {present: false, tail: false},     // history has gone on without it
};
const line = (id, label) => nodes[id + '-summary'].textContent.split('. ').find(l => l.startsWith(label + ':'));
ctx.GPU_METRIC = 'temp';
for (const [a, first] of Object.entries(states)) for (const [b, second] of Object.entries(states)) {
  for (const online of [true, false]) {
    const where = `${a}, ${b}, online=${online}`;
    const cards = [[first, 50], [second, 99]].map(([state, t], idx) => {
      const end = v => [v, state.tail ? v : null];
      return {idx, present: state.present, series: {temp: end(t), temp_max: end(t), vram: end(1024 * (idx + 1))}};
    });
    const lasts = cards.map(c => c.series.temp_max[1]).filter(v => v != null);
    const mix = {online, cards, combined: {temp_max: [99, lasts.length ? Math.max(...lasts) : null]}};
    ctx.renderGpuMetricChart(mix);
    ctx.renderGpuCombined(mix);
    [[first, 50, '1.00'], [second, 99, '2.00']].forEach(([state, t, gb], idx) => {
      const now = online && state.present && state.tail;
      assert.equal(line('gpumetric', `GPU ${idx}`), `GPU ${idx}: Peak ${t}°` + (now ? `, Now ${t}°` : ''), where);
      assert.equal(line('gpucombined', `GPU ${idx} VRAM`),
        `GPU ${idx} VRAM: Peak ${gb} GB` + (now ? `, Now ${gb} GB` : ''), where);
    });
    const on = [first, second].filter(s => s.present);
    const known = online && on.length > 0 && on.every(s => s.tail);
    assert.equal(line('gpucombined', 'Hottest card (°C)'),
      'Hottest card (°C): Peak 99°C' + (known ? `, Now ${second.present ? 99 : 50}°C` : ''), where);
  }
}
// A running card that has never reported a temperature doesn't hide the others' reading.
ctx.renderGpuCombined({online: true, combined: {temp_max: [50]}, cards: [
  {idx: 0, present: true, series: {temp_max: [50], vram: [1024]}},
  {idx: 1, present: true, series: {temp_max: [null], vram: [1024]}},
]});
assert.match(line('gpucombined', 'Hottest card (°C)'), /Now 50°C/);
d.cards = [];
d.combined.temp_max = [null];
ctx.renderGpuMetricChart(d);
ctx.renderGpuCombined(d);
for (const id of ['gpumetric', 'gpucombined']) {
  assert.equal(nodes[id + '-summary'].textContent, 'No data yet.');
}
