#!/usr/bin/env node
/*
 * The range selector's state lives in the URL hash, so a link reopens the same
 * chart (#335). Lifts the hash and range helpers out of static/dashboard.html
 * and runs them as shipped; see test_refresh_loop.js for why.
 *
 * Run: node tests/js/test_range_permalink.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const DASH = process.env.DASHBOARD_HTML || path.join(__dirname, '..', '..', 'static', 'dashboard.html');
const SRC = fs.readFileSync(DASH, 'utf8');

function take(re, what) {
  const m = SRC.match(re);
  if (!m) throw new Error(`${what} was not found in ${DASH}`);
  return m[0];
}
const takeFunction = name => take(new RegExp(`^function ${name}\\([\\s\\S]*?\\n\\}`, 'm'), `function ${name}()`);
const takeLine = start => take(new RegExp(`^${start.replace(/[$()]/g, '\\$&')}.*$`, 'm'), start);

// A page opened at `hash` by a browser that remembers `stored`.
function open(hash, stored = {}) {
  const el = { hidden: true, textContent: '' };
  const ctx = {
    URLSearchParams, Date, Set, String, Math, encodeURIComponent,
    location: { hash }, localStorage: { getItem: k => stored[k] ?? null },
    INITIAL_TAB: 'overview', D: null, el,
    document: { getElementById: () => el },
    I18N: { tf: (_k, en, v) => en.replace(/\{(\w+)\}/g, (_m, k) => v[k]) },
    merged: [], mergeLiveTail: () => ctx.merged.push('hub'), mergeGpuTail: () => ctx.merged.push('gpu'),
  };
  ctx.history = { replaceState: (_s, _t, h) => { ctx.location.hash = h; } };
  vm.createContext(ctx);
  vm.runInContext([
    takeLine('const RANGE_KEYS'), takeLine('const RANGE_TABS'),
    ...['exactRange', 'rangeQuery', 'rangeLabel', 'parseHash', 'syncHash'].map(takeFunction),
    takeLine('const LINK'), takeLine('let R ='), takeLine('let TAB ='), takeLine('let CURRENT_HOST ='),
    takeLine('let RESOLUTION'), takeLine('function setResolution'), takeFunction('paintResolution'),
    'const j = {now: 1};\nfunction liveFrame(){\n' + take(/^ *if\(!exactRange\(R\)\)\{ mergeLiveTail.*$/m, 'the live-tail guard') + '\n}',
  ].join('\n'), ctx);
  ctx.run = code => vm.runInContext(code, ctx);
  return ctx;
}

let failures = 0;
function check(label, fn) {
  try { fn(); console.log('  ok   ' + label); }
  catch (e) { failures++; console.log('  FAIL ' + label + '\n       ' + e.message); }
}
const state = c => c.run('[TAB, CURRENT_HOST, R].join(" ")');

console.log('Opening a link');
check('a preset, on the hub', () => assert.equal(state(open('#costs?range=7d')), 'costs local 7d'));
check('an exact window, on a remote', () =>
  assert.equal(state(open('#gpu?host=lab-1&from=1700000000&to=1700007200')), 'gpu lab-1 1700000000-1700007200'));
check('a link beats what this browser remembers', () =>
  assert.equal(state(open('#gpu?range=24h', { hl_range: '1h', hl_host: 'other' })), 'gpu local 24h'));
check('a bare tab keeps what this browser remembers', () =>
  assert.equal(state(open('#gpu', { hl_range: '1h', hl_host: 'other' })), 'gpu other 1h'));
check('a link with only a host keeps the remembered range', () =>
  assert.equal(state(open('#containers?host=lab1', { hl_range: '1h' })), 'containers lab1 1h'));
check('no hash at all', () => assert.equal(state(open('')), 'overview local 6h'));
for (const bad of ['range=9y', 'from=5&to=5', 'from=9&to=5', 'from=5', 'to=5', 'from=x&to=y', 'from=-9&to=5', 'from=1e3&to=5000'])
  check(`"${bad}" is ignored`, () => assert.equal(state(open('#gpu?' + bad, { hl_range: '1h' })), 'gpu local 1h'));
check('a host name that could carry markup is ignored', () =>
  assert.equal(state(open('#gpu?range=1h&host=%3Cimg%20src%3Dx%3E')), 'gpu local 1h'));

console.log('Writing the link');
for (const hash of ['#gpu?range=24h', '#gpu?host=lab1&range=all', '#network?from=1700000000&to=1700007200',
                    '#host?host=lab1&from=1700000000&to=1700007200'])
  check(`${hash} survives a round trip`, () => {
    const c = open(hash);
    c.run('syncHash()');
    assert.equal(c.location.hash, hash);
  });
check('a tab without a range stays a bare hash', () => {
  const c = open('#containers?host=lab1&range=1h');
  c.run('syncHash()');
  assert.equal(c.location.hash, '#containers');
});

console.log('What the window asks the server for');
check('a preset', () => assert.equal(open('').run('rangeQuery("24h")'), 'range=24h'));
check('an exact window', () => assert.equal(open('').run('rangeQuery("5-9")'), 'since=5&until=9'));
check('live samples join a preset', () => {
  const c = open('#gpu?range=1h'); c.run('liveFrame()'); assert.equal(c.merged.join(), 'hub,gpu');
});
check('live samples stay out of an exact window', () => {
  const c = open('#gpu?from=5&to=9'); c.run('liveFrame()'); assert.equal(c.merged.join(), '');
});

console.log('Resolution label');
for (const [sec, text] of [[10, '10 s'], [90, '1.5 min'], [3600, '1 h'], [15709, '4.4 h'], [86400, '1 d']])
  check(`${sec} s reads "${text} per point"`, () => {
    const c = open('#gpu'); c.run(`setResolution('gpu', ${sec})`);
    assert.equal(c.el.hidden, false); assert.equal(c.el.textContent, `${text} per point`);
  });
check('the hub charts use the shared feed, a remote its own', () => {
  const c = open('#host'); c.run('D = {bucket_sec: 60}; paintResolution()');
  assert.equal(c.el.textContent, '1 min per point');
  c.run('CURRENT_HOST = "lab1"; paintResolution()');
  assert.equal(c.el.hidden, true);
  c.run('setResolution("host", 3600)');
  assert.equal(c.el.textContent, '1 h per point');
});
check('a tab with no charted resolution shows none', () => {
  const c = open('#hof'); c.run('D = {bucket_sec: 60}; paintResolution()'); assert.equal(c.el.hidden, true);
});

console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed');
process.exit(failures ? 1 : 0);
