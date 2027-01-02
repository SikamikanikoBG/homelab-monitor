#!/usr/bin/env node
/*
 * How the Overview and the host list treat values from before a restart (#322).
 *
 * The rules pinned here:
 *   - a stale host shows its last values with their age, not OFFLINE;
 *   - it is not counted as online either, and the lab is not called healthy;
 *   - old values raise nothing (disk, containers, GPU heat, updates), so the
 *     attention count matches the feed;
 *   - the server alone decides who is stale: a host it calls offline is painted
 *     offline, and only a stale or online one fills the host tabs;
 *   - when the hub goes live, its old health values are replaced at once;
 *   - a live frame of old values never lands on the end of a chart;
 *   - the Disks and AI Models notices say what is old, and what they wait for.
 *
 * Same technique as test_gpu_nav_tabs.js: the functions are lifted out of the
 * shipped static/dashboard.html and run in a `vm` context.
 *
 * Run: node tests/js/test_last_known.js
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
  const start = SRC.search(new RegExp(`\\n(async )?function ${name}\\(`));
  if (start < 0) throw new Error(`function ${name}() was not found in ${DASH}.`);
  const line = SRC.slice(start + 1, SRC.indexOf('\n', start + 1));
  if (line.endsWith('}')) return line;                    // a one-liner
  return SRC.slice(start + 1, SRC.indexOf('\n}', start) + 2);
}

const fill = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]);
const nodes = {};
const $ = id => (nodes[id] = nodes[id] || { innerHTML: '', textContent: '', dataset: {}, querySelectorAll: () => [] });
const merged = [];
let healthLoads = 0;
const ctx = {
  JSON, Array, Object, Math, Date, $, RMODELS: { nas: [] },
  document: { getElementById: $ },
  I18N: { t: (k, d) => d, tf: (k, d, v) => fill(d, v) },
  esc: String, sev: () => '', fmtMBshort: String, fmtUpShort: () => '1d',
  svgIc: () => '', NAV_ICON: {}, HOME_ST: '', fitWallHosts() {}, HOME_SORT: 'added', paintHostTiles() {},
  D: { now: {} }, HOST_DATA: null, HH: null, FLEET: null, R: '6h', LIVE_REV_SEEN: -1, exactRange: () => false,
  TAB: 'overview', CURRENT_HOST: 'local', applyGpuNavTabs() {}, renderHostBar() {}, loadAiFleetHosts() {},
  renderFleet() {}, renderMissionControl() {}, loadHealth: () => { healthLoads++; },
  mergeLiveTail: n => merged.push(n), mergeGpuTail() {}, renderLive() {}, paintLiveCharts() {},
};
vm.createContext(ctx);
vm.runInContext(['fmtAge', 'isStale', 'isOffline', 'staleLabel', 'statusOfFleetRow', 'teleLost', 'teleTitle',
  'teleLight', 'mcAttentionCount', 'mcDeriveInsights', 'mcPaintFleetBar', 'setHTML', 'hostCards', 'hostGroups', 'hostFigures', 'homeWarn', 'homeIs', 'homeKind', 'homeSort', 'mcPaintFleet', 'applyLive', 'applyFleet', 'hostHasData',
  'currentHostBlock', '_dskId', '_dskNotice', 'renderDisksTab', 'hostCapability', 'hostGpu', 'describeMissingCapability']
  .map(takeFunction).join('\n'), ctx);

const at = Math.round(Date.now() / 1000) - 180;
const bad = { cpu: 41, disks: [{ mount: '/', pct: 97 }], sec: { updates: { count: 4 } } };
const hub = extra => Object.assign({ name: 'local', label: 'hub', is_local: true, online: true, stale: false, at, host: {} }, extra);
const nas = extra => Object.assign({ name: 'nas', online: false, stale: true, at, host: bad }, extra);
const health = stale => ({ stale, now: { gpu: { temp: 95 } }, docker: { containers: [{ name: 'web', state: 'exited' }] } });
function paint(hosts, hh) {
  ctx.FLEET = { hosts }; ctx.HH = hh;
  ctx.mcPaintFleetBar($); ctx.mcPaintFleet($);
  return { bar: nodes['mc-fleetbar'].innerHTML, tiles: nodes['mc-fleet'].innerHTML,
           tag: nodes['mc-fleet-tag'].textContent,
           levels: ctx.mcDeriveInsights(true).map(i => i.level).join(), count: ctx.mcAttentionCount() };
}
let n = 0;
const test = (name, fn) => { fn(); n++; console.log('  ok ' + name); };

test('right after a restart the last values are on screen with their age', () => {
  const p = paint([hub({ stale: true }), nas()], health(true));
  assert.ok(p.tiles.includes('41%') && p.tiles.includes('last known · 3m'));
  assert.ok(!p.tiles.includes('Offline'));
});

test('nothing old is raised, and nothing is called online or healthy', () => {
  const p = paint([hub({ stale: true }), nas()], health(true));
  assert.strictEqual(p.count, 0);
  assert.strictEqual(p.levels, 'info');
  assert.strictEqual(p.tag, '0 / 2 online');
  assert.ok(p.bar.includes('2 showing last known values') && !p.bar.includes('all healthy'));
});

test('a host the server no longer calls stale is offline', () => {
  const p = paint([hub(), nas({ stale: false, host: null, error: 'Connection refused' })], { now: {} });
  assert.ok(p.tiles.includes('Offline') && p.tiles.includes('Connection refused'));
  assert.strictEqual(p.count, 1);
  assert.strictEqual(p.levels, 'critical');
});

test('the same values count again once they are live', () => {
  const p = paint([hub(), nas({ stale: false, online: true })], health(false));
  assert.strictEqual(p.count, 4);
  assert.strictEqual(p.tag, '2 / 2 online');
  assert.ok(!p.tiles.includes('last known'));
});

test('the host tabs paint an online or a stale host, not an offline one', () => {
  const paints = d => { ctx.HOST_DATA = d; return ctx.hostHasData(); };
  assert.strictEqual(paints(nas()), true);
  assert.strictEqual(paints(nas({ online: true, stale: false })), true);
  assert.strictEqual(paints(nas({ stale: false })), false);
  assert.strictEqual(paints(null), false);
});

test('health is fetched again as soon as the hub is no longer stale', () => {
  const loads = (hh, row) => { healthLoads = 0; ctx.HH = hh; ctx.applyFleet({ hosts: [row, nas()] }); return healthLoads; };
  assert.strictEqual(loads(health(true), hub({ stale: true })), 0);
  assert.strictEqual(loads(health(true), hub()), 1);
  assert.strictEqual(loads(health(false), hub()), 0);
  assert.strictEqual(loads(null, hub()), 0);
});

test('every reading with a full mark is a bar, and a watt without a limit is not', () => {
  const gpu = { idx: 0, name: 'NVIDIA GeForce RTX 3090', util: 54, mem_used: 13312, mem_total: 24576, temp: 86, power: 40 };
  const row = c => hub({ gpus: [c], host: { cpu: 7, cores: 56, load1: 2.35, ram_used: 43, ram_total: 63, ctemp: 52,
    disks: [{ mount: '/', pct: 74, used: 74, total: 100 }, { mount: '/data', pct: 91, used: 91, total: 100 }] } });
  const rows = c => Object.fromEntries(ctx.hostGroups(row(c)).map(g => [g.k, g]));
  const g = rows(Object.assign({ power_limit: 350 }, gpu)), at = k => Object.fromEntries(g[k].m.map(x => [x.k, x]));
  assert.deepStrictEqual([...Object.keys(g)], ['System', 'GPU', 'Disks']);
  assert.deepStrictEqual([...Object.keys(at('System'))], ['CPU', 'RAM', 'Temp']);
  assert.deepStrictEqual([...Object.keys(at('GPU'))], ['Load', 'VRAM', 'Temp', 'Power']);
  assert.deepStrictEqual([...Object.keys(at('Disks'))], ['/data', '/']);
  // the same reading sits in the same column on every row
  assert.strictEqual(at('System').RAM.at, at('GPU').VRAM.at);
  assert.strictEqual(at('System').Temp.at, at('GPU').Temp.at);
  const v = at('GPU');
  assert.deepStrictEqual([v.VRAM.pct, v.Temp.v, v.Temp.c, v.Power.pct], [54, '86°C', 'crit', 11]);
  assert.strictEqual(at('Disks')['/data'].c, 'crit');
  const bare = rows(gpu).GPU.m;
  assert.ok(!bare.some(x => x.k === 'Power') && bare.find(x => x.k === 'Load').s.includes('40 W'));
  assert.strictEqual(ctx.hostGroups(hub()).length, 0);          // nothing read, no bars at zero
});

test('Home sorts by health and by load, and filters by the strip', () => {
  const hosts = [hub({ host: { cpu: 5 } }), nas({ stale: false, host: null }), Object.assign(nas({ stale: false, online: true }), { name: 'gpu-box' })];
  const by = k => ctx.homeSort(hosts, k).map(h => h.name);
  assert.deepStrictEqual([...by('added')], ['local', 'nas', 'gpu-box']);
  assert.strictEqual(by('health')[0], 'nas');
  assert.strictEqual(by('busy')[0], 'gpu-box');
  ctx.HOME_ST = 'off';
  const p = paint(hosts, health(false)); ctx.HOME_ST = '';
  assert.ok(p.tiles.includes('data-h="nas"') && !p.tiles.includes('data-h="local"'));
});

test('a frame of last known values stays out of the chart', () => {
  ctx.applyLive({ rev: 0, now: { ts: at, util: 9, stale: true } });
  assert.strictEqual(merged.length, 0);
  assert.strictEqual(ctx.D.now.util, 9);
  ctx.applyLive({ rev: 1, now: { ts: at + 180, util: 5, stale: false } });
  assert.strictEqual(merged.length, 1);
});

test('the GPU load on the AI Models tab carries its age unless it is live', () => {
  const notice = (extra, gpu) => {
    ctx.CURRENT_HOST = 'nas'; ctx.FLEET = { hosts: [hub(), nas(Object.assign({ host: { gpu } }, extra))] };
    return ctx.describeMissingCapability('models').detail;
  };
  const card = { name: 'AMD Radeon RX 6800', util: 37, mem_used: 2048, mem_total: 16384 };
  const aged = '(37% util · 2048 / 16384 MB VRAM · last known · 3m)';
  assert.ok(notice({}, card).includes(aged));                                           // from before a restart
  assert.ok(notice({ stale: false, error: 'timed out' }, card).includes(aged));         // gone since
  assert.ok(notice({ stale: false, online: true }, card).includes('(37% util · 2048 / 16384 MB VRAM)'));
  assert.ok(!notice({}, { name: card.name }).includes('last known'));                   // no figures, no age
});

(async () => {
  let answer;                                     // what /api/host_data/nas says now
  ctx.loadHostData = async () => { ctx.HOST_DATA = answer; };
  ctx.applyIcons = () => {};
  const disks = async d => { answer = d; await ctx.renderDisksTab(); return nodes.disksbody.innerHTML; };
  const up = nas({ stale: false, online: true });
  ctx.CURRENT_HOST = 'nas'; ctx.HOST_DATA = null;

  const stale = await disks(nas());
  assert.ok(stale.includes('last known · 3m') && stale.includes('has not read <b>nas</b> yet since it restarted'));
  assert.ok(!stale.includes('once the host is back'));
  assert.ok((await disks(up)).includes('Scan'));                           // read while the tab is open
  ctx.HOST_DATA = null;
  const off = await disks(nas({ stale: false, error: 'Connection refused' }));
  assert.ok(off.includes('Host is offline') && off.includes('once the host is back') && !off.includes('restarted'));
  assert.ok((await disks(up)).includes('Scan'));
  n++; console.log('  ok the Disks tab says what it waits for, and offers the scan once it can run');

  console.log(`\n${n} checks passed`);
})().catch(e => { console.error(e); process.exit(1); });
