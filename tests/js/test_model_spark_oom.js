#!/usr/bin/env node
/*
 * The AI Models VRAM sparkline must mark and count OOM events only. The event
 * feed also contains other alert kinds (for example disk I/O and host alerts),
 * which must not be presented as OOMs.
 *
 * Lift the shipped modelSpark() from static/dashboard.html so these assertions
 * exercise the production function rather than a reimplementation.
 *
 * Run: node tests/js/test_model_spark_oom.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const DASH = process.env.DASHBOARD_HTML
  || path.join(__dirname, '..', '..', 'static', 'dashboard.html');
const SRC = fs.readFileSync(DASH, 'utf8');

function takeFunction(name) {
  const start = SRC.indexOf(`\nfunction ${name}(`);
  if (start < 0) throw new Error(`function ${name}() was not found in ${DASH}.`);
  const end = SRC.indexOf('\n}', start);
  if (end < 0) throw new Error(`could not find the end of ${name}()`);
  return SRC.slice(start + 1, end + 2);
}

function build(events) {
  const ctx = {
    D: {
      services: { ollama: [100, 200, 150] },
      labels: [1000, 2000, 3000],
      events,
    },
    I18N: {
      t: (key, fallback) => (fallback != null ? fallback : key),
      tf(key, fallback, vars) {
        let value = this.t(key, fallback);
        if (vars) for (const name in vars) value = value.split('{' + name + '}').join(vars[name]);
        return value;
      },
    },
    colorFor: () => '#fff',
    esc: value => String(value),
    fmtMB: value => String(value),
  };
  vm.createContext(ctx);
  vm.runInContext(takeFunction('modelSpark'), ctx);
  return ctx;
}

function markers(html) {
  return (html.match(/<line\b/g) || []).length;
}

const mixed = build([
  { kind: 'oom', ts: 1000 },
  { kind: 'disk_io', ts: 2000 },
  { kind: 'alert:critical', ts: 3000 },
  { kind: 'oom', ts: 3000 },
]).modelSpark('ollama', 250);
assert.strictEqual(markers(mixed), 2, 'only the two OOM events should draw red markers');
assert.ok(mixed.includes('▲ 2 OOM events'), 'the caption should count only OOM events');

const nonOom = build([
  { kind: 'disk_io', ts: 1000 },
  { kind: 'alert:warning', ts: 2000 },
  { kind: 'host_down', ts: 3000 },
]).modelSpark('ollama', 250);
assert.strictEqual(markers(nonOom), 0, 'non-OOM alerts must not draw OOM markers');
assert.ok(!nonOom.includes('OOM event'), 'non-OOM alerts must not appear in the OOM count');

const empty = build([]).modelSpark('ollama', 250);
assert.strictEqual(markers(empty), 0, 'an empty event feed has no markers');
assert.ok(!empty.includes('OOM event'), 'an empty event feed has no OOM caption');

console.log('modelSpark OOM filtering: 3 passed');
