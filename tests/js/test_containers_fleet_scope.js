#!/usr/bin/env node
/*
 * Containers fleet-scope regression tests (#333).
 *
 * These tests lift the production functions directly from static/dashboard.html.
 * They do not duplicate the selector/notice implementation. A deliberately
 * small DOM model exercises the real renderer and lifecycle functions without
 * adding a browser dependency to CI.
 *
 * Run: node tests/js/test_containers_fleet_scope.js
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
  const start = SRC.indexOf('\nfunction ' + name + '(');
  if (start < 0) throw new Error('function ' + name + '() was not found in ' + DASH);
  const end = SRC.indexOf('\n}', start);
  if (end < 0) throw new Error('could not find the end of ' + name + '()');
  return SRC.slice(start + 1, end + 2);
}
function takeLine(re, what) {
  const m = SRC.match(re);
  if (!m) throw new Error(what + ' was not found in ' + DASH);
  return m[0];
}
function takeConst(name) {
  return takeLine(new RegExp('^const ' + name + '\\s*=.*$', 'm'), 'const ' + name);
}

class FakeElement {
  constructor(className = '') {
    this.className = className;
    this.dataset = {};
    this.style = {};
    this.children = [];
    this.parentNode = null;
    this.hidden = false;
    this._innerHTML = '';
    this.table = null;
    this.classList = { toggle() {}, add() {}, remove() {}, contains() { return false; } };
  }
  get firstChild() { return this.children[0] || null; }
  set innerHTML(value) {
    this._innerHTML = String(value);
    if (this.className === 'remote-ct') {
      this.table = { onclick: null, onchange: null };
    }
  }
  get innerHTML() { return this._innerHTML; }
  insertBefore(node, before) {
    if (node.parentNode) node.remove();
    const i = before ? this.children.indexOf(before) : -1;
    if (i < 0) this.children.unshift(node);
    else this.children.splice(i, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node) {
    if (node.parentNode) node.remove();
    this.children.push(node);
    node.parentNode = this;
    return node;
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children = this.parentNode.children.filter(x => x !== this);
    this.parentNode = null;
  }
  querySelector(selector) {
    if (selector === 'table' && this.table) return this.table;
    if (selector === '.scope-notice') return this.children.find(x => x.className === 'scope-notice') || null;
    if (selector === '.remote-ct') return this.children.find(x => x.className === 'remote-ct') || null;
    if (selector === '[data-scope-link]') return null;
    return null;
  }
  querySelectorAll(selector) {
    if (selector === ':scope > .card, :scope > .cols') {
      return this.children.filter(x => x.className === 'card' || x.className === 'cols');
    }
    if (selector === '.remote-gpu, .remote-ct, .remote-models') {
      return this.children.filter(x => ['remote-gpu', 'remote-ct', 'remote-models'].includes(x.className));
    }
    return [];
  }
}
class FakeSection extends FakeElement {
  constructor(tab) {
    super('');
    this.dataset.tab = tab;
    this.hidden = tab !== 'containers';
    this.cards = [new FakeElement('card'), new FakeElement('cols')];
    this.cards.forEach(x => this.appendChild(x));
  }
}
class FakeHostBar extends FakeElement {
  constructor(getFleet) { super('hostbar'); this.getFleet = getFleet; }
  querySelectorAll(selector) {
    if (selector !== '.hpill[data-h]') return [];
    return (this.getFleet()?.hosts || []).map(h => ({ dataset: { h: h.name }, onclick: null }));
  }
}

const tabs = ['containers', 'models', 'hof', 'experiments'];
const sections = Object.fromEntries(tabs.map(t => [t, new FakeSection(t)]));
const ids = {
  hostbar: new FakeHostBar(() => ctx.FLEET),
  hpill_add: { onclick: null },
  controls: { hidden: false },
  hofbody: new FakeElement(),
  modelsbody: new FakeElement(),
  'registry-card': new FakeElement(),
};
const document = {
  createElement: () => new FakeElement(),
  querySelector(selector) {
    const m = selector.match(/^section\[data-tab="([^"]+)"\]$/);
    return m ? sections[m[1]] || null : null;
  },
  querySelectorAll(selector) {
    if (selector === 'section[data-tab]') return Object.values(sections);
    if (selector === '.nrow') return [];
    return [];
  },
  getElementById(id) { return ids[id] || null; },
  dispatchEvent() {},
};
const store = {};
const containerActionCalls = [], logCalls = [], pinCalls = [], restartPolicyCalls = [];
const ctx = {
  JSON, Array, Object, Set, String, Math, Number, Date,
  document, location: { hash: '' }, history: { replaceState(_a,_b,h) { ctx.location.hash = h; } },
  CustomEvent: function CustomEvent(name, init) { this.type = name; this.detail = init.detail; },
  localStorage: {
    getItem: k => store[k] ?? null,
    setItem: (k,v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  },
  I18N: {
    t: (_k, fallback) => fallback ?? _k,
    tf: (_k, fallback, values = {}) => String(fallback).replace(/\{(\w+)\}/g, (_m,k) => values[k] ?? ''),
  },
  esc: value => String(value ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'),
  FLEET: null, CURRENT_HOST: 'local', TAB: 'containers', HH: { docker: { controls_enabled: true } },
  RMODELS: {}, REGISTRY_LAST: null,
  SC: { ok: '#0a0', info: '#888', warn: '#ca0', crit: '#c00' },
  CT_OPEN: '', CT_FILTER: 'all', ctToggleMore: () => false,
  setHTML(el, html) { if (el) el.innerHTML = html; }, paintShell() {}, paintHostTiles() {}, hostDot: () => '',
  lpIsPinned: () => false, svcLogo: () => '', copyable: name => String(name),
  fmtBytes: n => String(n), relTime: () => 'just now', applyIcons() {},
  pulseIfChanged() {}, renderHostBar: null, loadAiFleetHosts() {},
  applyGpuNavTabs() {}, renderFleet() {}, renderMissionControl() {},
  buildCharts() {}, paintResolution() {}, RESOLUTION: {}, setSettingsMode() {}, isSettingsTab: () => false,
  loadAlerts() {}, loadRules() {}, loadUptime() {}, loadHosts() {},
  renderGpuTab() {}, renderExperiments() {}, renderCosts() {}, renderHostTab() {},
  renderDisksTab() {}, renderDiskIo() {}, renderNetwork() {}, renderSecurity() {},
  renderServicesTab() {}, _wireRegistry() {}, loadRegistry() {}, renderHof() {},
  CustomEvent,
  showScopeNotice: null,
  containerActionCalls, logCalls, pinCalls, restartPolicyCalls,
  hlConfirm: async () => true,
  setContainerRestartPolicy: (...args) => restartPolicyCalls.push(args),
  containerAction: (...args) => containerActionCalls.push(args),
  openLogDrawer: (...args) => logCalls.push(args),
  lpPinContainer: (...args) => pinCalls.push(args),
  renderRegistry() {},
  toast() {},
};
vm.createContext(ctx);
vm.runInContext([
  takeConst('LOCAL_ONLY_TABS'),
  'this.__LOCAL_ONLY_TABS = LOCAL_ONLY_TABS;',
  takeFunction('hostCapability'),
  takeFunction('remoteContainersData'),
  takeFunction('describeMissingCapability'),
  takeFunction('_rctBadge'),
  takeFunction('ctSeg'),
  takeFunction('renderRemoteContainers'),
  takeFunction('showScopeNotice'),
  takeFunction('clearLocalOnlyNotice'),
  takeFunction('renderLocalOnlyNotice'),
  takeFunction('refreshLocalOnlyNotices'),
  takeFunction('refreshCurrentTab'),
  takeFunction('setHost'),
  takeFunction('renderHostBar'),
  takeFunction('applyFleet'),
  takeFunction('statusOfFleetRow'),
  takeFunction('isStale'),
  takeFunction('staleLabel'),
  takeFunction('fmtAge'),
  takeFunction('teleTitle'),
  takeFunction('teleLight'),
  takeLine(/^function teleLost\(r\)\{[^\n]+\}/m, 'teleLost'),
  takeConst('RANGE_TABS'),
  takeFunction('syncHash'),
  takeFunction('showTab'),
].join('\n\n'), ctx);

// Preserve production renderer behavior for Containers while avoiding unrelated
// Models/HOF/Experiments implementations in this focused test.
const realRenderNotice = ctx.renderLocalOnlyNotice;
const realClearNotice = ctx.clearLocalOnlyNotice;
ctx.renderLocalOnlyNotice = tab => tab === 'containers' ? realRenderNotice(tab) : undefined;
ctx.clearLocalOnlyNotice = tab => realClearNotice(tab);
ctx.renderHostBar = ctx.renderHostBar.bind(ctx);

let checks = 0, failures = 0;
function check(label, fn) {
  checks++;
  try { fn(); console.log('  ok   ' + label); }
  catch (e) { failures++; console.log('  FAIL ' + label + '\n       ' + e.message); }
}
async function checkAsync(label, fn) {
  checks++;
  try { await fn(); console.log('  ok   ' + label); }
  catch (e) { failures++; console.log('  FAIL ' + label + '\n       ' + e.message); }
}
function eq(actual, expected, message) { assert.deepStrictEqual(JSON.parse(JSON.stringify(actual)), JSON.parse(JSON.stringify(expected)), message || 'values differ'); }
function host(name, docker, checks = [], extra = {}) {
  const row = Object.assign({
    name, label: name, is_local: name === 'local', online: true, at: 1700000000,
    host: docker === undefined ? {} : { docker },
    last_check: { checks },
  }, extra);
  return row;
}
function fleet(...rows) { return { hosts: rows }; }
function reset(rows = [host('local'), host('remote-a')], current = 'local') {
  ctx.FLEET = fleet(...rows);
  ctx.CURRENT_HOST = current;
  ctx.TAB = 'containers';
  containerActionCalls.length = 0;
  logCalls.length = 0;
  pinCalls.length = 0;
  for (const section of Object.values(sections)) {
    section.children.slice().forEach(child => child.remove());
    section.cards.forEach(card => { card.style.display = ''; section.appendChild(card); });
  }
  store.hl_host = current;
}
function paint() { ctx.renderLocalOnlyNotice('containers'); }
function notice() { return sections.containers.querySelector('.scope-notice'); }
function remotePanel() { return sections.containers.querySelector('.remote-ct'); }
function cap(status, detail = 'Docker 27') { return [{ id: 'docker', status, detail }]; }

console.log('Containers fleet scope — production-source behavioral tests');
console.log('Dashboard: ' + DASH);

// ── contract and payload shape ────────────────────────────────────────────────
console.log('\n1. Scope contract and fleet payload interpretation');
check('Containers remains in LOCAL_ONLY_TABS (no global scope change)', () => {
  assert.ok(ctx.__LOCAL_ONLY_TABS.has('containers'));
  eq([...ctx.__LOCAL_ONLY_TABS].sort(), ['containers', 'experiments', 'hof', 'models']);
});
check('missing FLEET is unresolved, not an empty inventory', () => {
  ctx.FLEET = null; ctx.CURRENT_HOST = 'remote-a';
  eq(ctx.remoteContainersData(), null);
});
check('missing selected host is unresolved', () => {
  reset([host('local')], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('missing host block is unresolved', () => {
  reset([host('local'), Object.assign(host('remote-a'), { host: null })], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('missing Docker block is unresolved', () => {
  reset([host('local'), host('remote-a')], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('Docker unavailable is not rendered as an empty healthy inventory', () => {
  reset([host('local'), host('remote-a', { available: false, containers: [] })], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('missing containers array is not treated as a valid inventory', () => {
  reset([host('local'), host('remote-a', { available: true })], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('non-array containers is rejected', () => {
  reset([host('local'), host('remote-a', { available: true, containers: {} })], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('available empty array is a valid zero-container inventory', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [], summary: { total: 0 } })], 'remote-a');
  eq(ctx.remoteContainersData(), { containers: [], summary: { total: 0 }, at: 1700000000, online: true });
});
check('valid inventory uses the selected host, not the first remote host', () => {
  reset([
    host('local'),
    host('remote-a', { available: true, containers: [{ name: 'a' }] }),
    host('remote-b', { available: true, containers: [{ name: 'b' }] }),
  ], 'remote-b');
  eq(ctx.remoteContainersData().containers.map(c => c.name), ['b']);
});
check('host matching remains exact and case-sensitive', () => {
  reset([host('local'), host('Remote-A', { available: true, containers: [{ name: 'x' }] })], 'remote-a');
  eq(ctx.remoteContainersData(), null);
});
check('missing summary defaults to an object', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [] })], 'remote-a');
  eq(ctx.remoteContainersData().summary, {});
});
check('offline host inventory remains usable but carries online=false for stale labeling', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'last-known' }] }, [], { online: false })], 'remote-a');
  eq(ctx.remoteContainersData().online, false);
  eq(ctx.remoteContainersData().containers[0].name, 'last-known');
});

// ── capability notice matrix ──────────────────────────────────────────────────
console.log('\n2. Missing-inventory capability classification');
check('Docker status=info explains Docker is absent', () => {
  reset([host('local'), host('remote-a', undefined, cap('info'))], 'remote-a');
  const m = ctx.describeMissingCapability('containers');
  assert.match(m.title, /Docker is not installed/);
});
check('Docker status=warn explains socket reachability and preserves probe detail', () => {
  reset([host('local'), host('remote-a', undefined, cap('warn', 'permission denied'))], 'remote-a');
  const m = ctx.describeMissingCapability('containers');
  assert.match(m.title, /socket isn't reachable/);
  assert.match(m.detail, /permission denied/);
});
check('Docker status=ok with missing inventory does not claim Docker is absent', () => {
  reset([host('local'), host('remote-a', undefined, cap('ok'))], 'remote-a');
  const m = ctx.describeMissingCapability('containers');
  assert.match(m.title, /Waiting for .*container inventory/);
});
check('Docker status=ok no longer claims Windows probes do not ship inventory', () => {
  reset([host('local'), host('remote-a', undefined, cap('ok'))], 'remote-a');
  const m = ctx.describeMissingCapability('containers');
  assert.doesNotMatch(m.detail, /Windows hosts don't ship one yet/i);
});
check('unknown or absent Docker capability asks for a probe instead of guessing', () => {
  reset([host('local'), host('remote-a')], 'remote-a');
  const m = ctx.describeMissingCapability('containers');
  assert.match(m.title, /not yet probed/);
});
check('notice escapes capability detail before it reaches HTML', () => {
  reset([host('local'), host('remote-a', undefined, cap('warn', '<img src=x onerror=1>'))], 'remote-a');
  paint();
  assert.ok(notice().innerHTML.includes('&amp;lt;img'));
  assert.ok(!notice().innerHTML.includes('<img'));
});

// ── actual render lifecycle ───────────────────────────────────────────────────
console.log('\n3. Real Containers renderer and notice lifecycle');
check('remote inventory hides local cards and renders real remote panel', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up', image: 'example/api' }], summary: { total: 1, running: 1, problems: 0 } })], 'remote-a');
  paint();
  assert.strictEqual(sections.containers.cards[0].style.display, 'none');
  assert.strictEqual(sections.containers.cards[1].style.display, 'none');
  assert.ok(remotePanel());
  assert.ok(remotePanel().innerHTML.includes('Containers on remote-a'));
  assert.ok(remotePanel().innerHTML.includes('data-ct="api"'));
  assert.strictEqual(notice(), null);
});
check('repeated render reuses one remote panel instead of duplicating it', () => {
  paint(); paint(); paint();
  eq(sections.containers.children.filter(x => x.className === 'remote-ct').length, 1);
});
check('repeated missing-inventory refresh reuses one notice', () => {
  reset([host('local'), host('remote-a', undefined, cap('ok'))], 'remote-a');
  paint(); paint(); paint();
  eq(sections.containers.children.filter(x => x.className === 'scope-notice').length, 1);
});
check('offline inventory is explicitly marked as a last snapshot', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'stale' }] }, [], { online: false })], 'remote-a');
  paint();
  assert.ok(remotePanel().innerHTML.includes('host offline — showing last snapshot'));
});
check('empty inventory renders the empty state and not a scope notice', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [], summary: { total: 0 } })], 'remote-a');
  paint();
  assert.ok(remotePanel());
  assert.ok(remotePanel().innerHTML.includes('No containers on this host'));
  eq(notice(), null);
});
check('loss of inventory removes the old remote panel before showing notice', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'old' }] })], 'remote-a');
  paint();
  ctx.FLEET = fleet(host('local'), host('remote-a', undefined, cap('ok')));
  paint();
  eq(remotePanel(), null);
  assert.ok(notice());
  assert.ok(!sections.containers.children.some(x => x.className === 'remote-ct'));
});
check('inventory returning removes notice and restores remote panel', () => {
  reset([host('local'), host('remote-a', undefined, cap('ok'))], 'remote-a');
  paint();
  assert.ok(notice());
  ctx.FLEET = fleet(host('local'), host('remote-a', { available: true, containers: [{ name: 'back' }] }));
  paint();
  eq(notice(), null);
  assert.ok(remotePanel());
  assert.ok(remotePanel().innerHTML.includes('data-ct="back"'));
});
check('switching remote hosts replaces the previous host inventory', () => {
  reset([
    host('local'),
    host('remote-a', { available: true, containers: [{ name: 'alpha' }] }),
    host('remote-b', { available: true, containers: [{ name: 'beta' }] }),
  ], 'remote-a');
  paint();
  ctx.setHost('remote-b');
  assert.ok(remotePanel().innerHTML.includes('data-ct="beta"'));
  assert.ok(!remotePanel().innerHTML.includes('data-ct="alpha"'));
});
check('switching from inventory host to no-inventory host removes stale rows', () => {
  reset([
    host('local'),
    host('remote-a', { available: true, containers: [{ name: 'alpha' }] }),
    host('remote-b', undefined, cap('ok')),
  ], 'remote-a');
  paint();
  ctx.setHost('remote-b');
  eq(remotePanel(), null);
  assert.ok(notice());
  assert.ok(!notice().innerHTML.includes('alpha'));
});
check('switching back to Local removes remote panel and notice and restores local cards', () => {
  reset([host('local'), host('remote-a', undefined, cap('ok'))], 'local');
  ctx.setHost('remote-a');
  assert.ok(notice());
  ctx.setHost('local');
  eq(remotePanel(), null);
  eq(notice(), null);
  eq(sections.containers.cards.map(x => x.style.display), ['', '']);
});
check('opening Containers remotely invokes the same production renderer path', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'via-tab' }] })], 'remote-a');
  ctx.showTab('containers');
  assert.ok(remotePanel().innerHTML.includes('data-ct="via-tab"'));
  assert.strictEqual(sections.containers.hidden, false);
});
check('opening Containers locally clears remote artifacts and restores local cards', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'via-tab' }] })], 'remote-a');
  paint();
  ctx.setHost('local');
  ctx.showTab('containers');
  eq(remotePanel(), null);
  eq(notice(), null);
  eq(sections.containers.cards.map(x => x.style.display), ['', '']);
});

// ── host/FLEET lifecycle ──────────────────────────────────────────────────────
console.log('\n4. Fleet refresh, selected-host deletion, and stale UI');
check('new fleet payload refreshes the selected remote Containers panel', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'before' }] })], 'remote-a');
  paint();
  ctx.applyFleet(fleet(
    host('local'),
    host('remote-a', { available: true, containers: [{ name: 'after' }] }),
  ));
  assert.ok(remotePanel().innerHTML.includes('data-ct="after"'));
  assert.ok(!remotePanel().innerHTML.includes('data-ct="before"'));
});
check('deleting the selected remote host falls back to Local and clears stale remote UI', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'orphaned' }] })], 'remote-a');
  paint();
  for (const tab of ['models', 'hof', 'experiments']) {
    sections[tab].cards.forEach(card => { card.style.display = 'none'; });
    sections[tab].appendChild(new FakeElement('scope-notice'));
  }
  // The active tab is deliberately not one of the local-only tabs: fallback
  // cleanup must cover hidden tabs too, not depend on whichever page is open.
  ctx.TAB = 'overview';
  ids.modelsbody.style.display = 'none';
  ids.hofbody.style.display = 'none';
  ctx.applyFleet(fleet(host('local')));
  eq(ctx.CURRENT_HOST, 'local');
  const staleState = {
    selectedHost: ctx.CURRENT_HOST,
    remotePanelRemains: !!remotePanel(),
    noticeRemains: !!notice(),
    containerCards: sections.containers.cards.map(card => card.style.display),
    otherLocalCards: Object.fromEntries(['models', 'hof', 'experiments'].map(tab => [tab, sections[tab].cards.map(card => card.style.display)])),
    otherNotices: Object.fromEntries(['models', 'hof', 'experiments'].map(tab => [tab, !!sections[tab].querySelector('.scope-notice')])),
    modelsBodyDisplay: ids.modelsbody.style.display,
    hofBodyDisplay: ids.hofbody.style.display,
  };
  assert.deepStrictEqual(staleState, {
    selectedHost: 'local', remotePanelRemains: false, noticeRemains: false,
    containerCards: ['', ''],
    otherLocalCards: { models: ['', ''], hof: ['', ''], experiments: ['', ''] },
    otherNotices: { models: false, hof: false, experiments: false },
    modelsBodyDisplay: '', hofBodyDisplay: '',
  }, JSON.stringify(staleState));
});
check('host-bar fallback persists Local selection after selected host disappears', () => {
  reset([host('local'), host('remote-a')], 'remote-a');
  ctx.applyFleet(fleet(host('local')));
  eq(ctx.CURRENT_HOST, 'local');
  eq(store.hl_host, 'local');
});

// ── controls are routed to the selected remote host ───────────────────────────
console.log('\n5. Remote container actions retain selected-host identity');
check('remote action controls are rendered when hub controls are enabled', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up' }] })], 'remote-a');
  paint();
  assert.ok(remotePanel().innerHTML.includes('data-act="restart"'));
});
check('remote start/stop/restart action passes remote host, not Local', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up' }] })], 'remote-a');
  paint();
  const tr = { dataset: { ct: 'api' } };
  const action = { dataset: { act: 'restart' } };
  const target = { closest(sel) {
    if (sel === '.copybtn' || sel === '.ct-pin' || sel === '.ctl-policy') return null;
    if (sel === '.ctrow') return tr;
    if (sel === '.ct-act') return action;
    return null;
  }};
  remotePanel().table.onclick({ target, stopPropagation() {} });
  eq(containerActionCalls, [['api', 'restart', false, 'remote-a']]);
});
check('remote row log action passes remote host', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up' }] })], 'remote-a');
  paint();
  const tr = { dataset: { ct: 'api' } };
  const target = { closest(sel) {
    if (sel === '.copybtn' || sel === '.ct-pin' || sel === '.ct-act' || sel === '.ctl-policy') return null;
    if (sel === '.ctrow') return tr;
    return null;
  }};
  remotePanel().table.onclick({ target, stopPropagation() {} });
  eq(logCalls, [['api', 'remote-a']]);
});
check('remote controls honor the hub-wide controls-disabled setting', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up' }] })], 'remote-a');
  ctx.HH.docker.controls_enabled = false;
  paint();
  assert.ok(remotePanel().innerHTML.includes('ctl-locked'));
  assert.ok(!remotePanel().innerHTML.includes('data-act="restart"'));
  ctx.HH.docker.controls_enabled = true;
});
check('remote pin action passes remote host', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up', ports: '0.0.0.0:8080->80/tcp' }] })], 'remote-a');
  paint();
  const tr = { dataset: { ct: 'api' } };
  const pin = {};
  const target = { closest(sel) {
    if (sel === '.copybtn' || sel === '.ct-act' || sel === '.ctl-policy') return null;
    if (sel === '.ctrow') return tr;
    if (sel === '.ct-pin') return pin;
    return null;
  }};
  remotePanel().table.onclick({ target, stopPropagation() {} });
  eq(pinCalls, [['api', [8080], 'remote-a']]);
});

// ── non-regression boundaries ─────────────────────────────────────────────────
console.log('\n6. Boundaries and adjacent-tab safety');
check('LOCAL_ONLY_TABS keeps Models, HOF, and Experiments unchanged', () => {
  eq([...ctx.__LOCAL_ONLY_TABS].sort(), ['containers', 'experiments', 'hof', 'models']);
});
check('Containers local-only renderer does not run for a Local selection', () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'remote' }] })], 'local');
  paint();
  eq(remotePanel(), null);
  eq(notice(), null);
  eq(sections.containers.cards.map(x => x.style.display), ['', '']);
});
check('a deleted unrelated remote host does not invent container inventory', () => {
  reset([host('local')], 'local');
  eq(ctx.remoteContainersData(), null);
});

(async () => {
  await checkAsync('remote restart-policy change passes remote host', async () => {
  reset([host('local'), host('remote-a', { available: true, containers: [{ name: 'api', state: 'running', status: 'Up', restart_policy: 'always' }] })], 'remote-a');
  paint();
  const tr = { dataset: { ct: 'api' } };
  const select = { value: 'unless-stopped', closest: sel => sel === '.ct-policy' ? select : null };
  const target = { closest(sel) { return sel === '.ct-policy' ? select : null; } };
  tr.dataset.ct = 'api';
  select.closest = sel => sel === '.ct-policy' ? select : tr;
  await remotePanel().table.onchange({ target });
  eq(restartPolicyCalls, [['api', 'unless-stopped', 'remote-a']]);
});
  await checkAsync('a declined restart-policy change does nothing', async () => {
    restartPolicyCalls.length = 0;
    const yes = ctx.hlConfirm; ctx.hlConfirm = async () => false;
    ctx.loadHostData = async () => {}; ctx.renderLocalOnlyNotice = () => {};
    const select = { value: 'no' }, tr = { dataset: { ct: 'api' } };
    select.closest = sel => sel === '.ct-policy' ? select : tr;
    await remotePanel().table.onchange({ target: select });
    ctx.hlConfirm = yes;
    eq(restartPolicyCalls, []);
  });
console.log('\n' + (checks - failures) + '/' + checks + ' checks passed');
if (failures) {
  console.error(failures + ' check(s) failed; see the failing invariants above.');
  process.exitCode = 1;
}
})();
