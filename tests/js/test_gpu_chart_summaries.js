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
for (const name of ['gpuChartSummary', 'renderGpuMetricChart', 'renderGpuCombined']) {
  const start = html.indexOf('function ' + name + '(');
  vm.runInNewContext(html.slice(start, html.indexOf('\n}', start) + 2), ctx);
}
const d = {cards: [{idx: 2, series: {
  temp: [null, -2, -5], util: [80, 0], vram: [2048, 1024],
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
d.cards = [];
d.combined.temp_max = [null];
ctx.renderGpuMetricChart(d);
ctx.renderGpuCombined(d);
for (const id of ['gpumetric', 'gpucombined']) {
  assert.equal(nodes[id + '-summary'].textContent, 'No data yet.');
}
