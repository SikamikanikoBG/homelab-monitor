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
const line = (id, label) => nodes[id + '-summary'].textContent.split('. ').find(l => l.startsWith(label + ':'));
const d = {online: true, cards: [{idx: 2, now: {temp: -5, util: 0, mem_used: 1024}, series: {
  temp: [null, -2, -4], util: [80, 10], vram: [2048, 1536],
}}], combined: {temp_max: [65, null]}};
ctx.renderGpuMetricChart(d);
assert.match(nodes.gpumetric['aria-label'], /Temp/);
assert.equal(line('gpumetric', 'GPU 2'), 'GPU 2: Peak -2°, Now -5°');
ctx.GPU_METRIC = 'util';
ctx.renderGpuMetricChart(d);
assert.match(nodes.gpumetric['aria-label'], /Util/);
assert.equal(line('gpumetric', 'GPU 2'), 'GPU 2: Peak 80%, Now 0%');
ctx.renderGpuCombined(d);
assert.match(nodes.gpucombined['aria-label'], /All cards combined/);
assert.equal(line('gpucombined', 'GPU 2 VRAM'), 'GPU 2 VRAM: Peak 2.00 GB, Now 1.00 GB');
assert.equal(line('gpucombined', 'Hottest card (°C)'), 'Hottest card (°C): Peak 65°C, Now -5°C');

// "Now" is the live reading, never the last plotted point. Every mix of two cards
// and a host: the second card's history is the hotter one and ends on a real sample.
const states = {
  running: {now: true},
  warming: {now: true, over: 20},          // live reading above every bucket average
  sensorless: {now: true, noTemp: true},   // reports, but has no temperature
  stopped: {now: false},                   // history ends on its last sample
};
ctx.GPU_METRIC = 'temp';
for (const [a, first] of Object.entries(states)) for (const [b, second] of Object.entries(states)) {
  for (const online of [true, false]) {
    const where = `${a}, ${b}, online=${online}`;
    const want = [[first, 50, 30], [second, 99, 60]].map(([state, peak, cool]) => {
      const live = state.over ? peak + state.over : cool;
      const temp = online && state.now && !state.noTemp ? live : null;
      return {state, peak: state.noTemp ? null : peak, live, temp, vram: online && state.now};
    });
    const cards = want.map((w, idx) => ({idx,
      now: !w.state.now ? null : {mem_used: 512, ...(w.state.noTemp ? {} : {temp: w.live})},
      series: {temp: [w.peak, w.peak], temp_max: [w.peak, w.peak], vram: [1024, 1024]}}));
    const peaks = want.map(w => w.peak).filter(v => v != null);
    const hottest = peaks.length ? Math.max(...peaks) : null;
    const mix = {online, cards, combined: {temp_max: [hottest, hottest]}};
    ctx.renderGpuMetricChart(mix);
    ctx.renderGpuCombined(mix);
    const text = (peak, now, unit) => `Peak ${Math.max(peak, now ?? peak)}${unit}` + (now == null ? '' : `, Now ${now}${unit}`);
    want.forEach((w, idx) => {
      assert.equal(line('gpumetric', `GPU ${idx}`), w.peak == null ? undefined : `GPU ${idx}: ${text(w.peak, w.temp, '°')}`, where);
      assert.equal(line('gpucombined', `GPU ${idx} VRAM`),
        `GPU ${idx} VRAM: Peak 1.00 GB` + (w.vram ? ', Now 0.50 GB' : ''), where);
    });
    const temps = want.map(w => w.temp).filter(v => v != null);
    assert.equal(line('gpucombined', 'Hottest card (°C)'), hottest == null ? undefined
      : 'Hottest card (°C): ' + text(hottest, temps.length ? Math.max(...temps) : null, '°C'), where);
  }
}

// An exact window can lie in the past: today's hotter, fuller card must reach neither
// its peak nor a "Now". The same data on a preset range has both.
const past = {online: true, range: 'custom', combined: {temp_max: [45, 44]}, cards: [
  {idx: 0, now: {temp: 81, mem_used: 7168}, series: {temp: [45, 44], vram: [1024, 512]}}]};
for (const [range, temp, vram, hottest] of [
  ['custom', 'Peak 45°', 'Peak 1.00 GB', 'Peak 45°C'],
  ['24h', 'Peak 81°, Now 81°', 'Peak 7.00 GB, Now 7.00 GB', 'Peak 81°C, Now 81°C'],
]) {
  past.range = range;
  ctx.renderGpuMetricChart(past);
  ctx.renderGpuCombined(past);
  assert.equal(line('gpumetric', 'GPU 0'), 'GPU 0: ' + temp, range);
  assert.equal(line('gpucombined', 'GPU 0 VRAM'), 'GPU 0 VRAM: ' + vram, range);
  assert.equal(line('gpucombined', 'Hottest card (°C)'), 'Hottest card (°C): ' + hottest, range);
}

// Every metric the picker offers has a live reading behind it.
const live = {util: 1, mem_used: 2, temp: 3, fan: 4, power: 5, mem_util: 6, clk_sm: 7, compute: {fp32_now: 8}};
const metrics = html.slice(html.indexOf('const GPU_METRICS = {'), html.indexOf('\n};', html.indexOf('const GPU_METRICS = {')));
const keys = [...metrics.matchAll(/key:'(\w+)'/g)].map(m => m[1]);
assert.equal(keys.length, 8);
for (const key of keys) assert.ok(ctx.gpuNow({online: true}, {now: live}, key) != null, key);
assert.equal(ctx.gpuNow({online: true}, {now: {}}, 'tflops'), null);

d.cards = [];
d.combined.temp_max = [null];
ctx.renderGpuMetricChart(d);
ctx.renderGpuCombined(d);
for (const id of ['gpumetric', 'gpucombined']) {
  assert.equal(nodes[id + '-summary'].textContent, 'No data yet.');
}
