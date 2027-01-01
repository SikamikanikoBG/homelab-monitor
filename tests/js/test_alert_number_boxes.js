#!/usr/bin/env node
/*
 * Settings → Alerts: a number the browser can't read ("8e") must be refused, not
 * saved as an empty box, which turned the RAM alert off (#442). Checked for the
 * automatic save and for the Save button.
 *
 * Same technique as test_nav_customize.js.
 * Run: node tests/js/test_alert_number_boxes.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const DASH = process.env.DASHBOARD_HTML
  || path.join(__dirname, '..', '..', 'static', 'dashboard.html');
const SRC = fs.readFileSync(DASH, 'utf8');

function take(marker) {
  const start = SRC.indexOf('\n' + marker);
  if (start < 0) throw new Error(`${marker} was not found in ${DASH}.`);
  const end = SRC.indexOf('\n}', start);
  return SRC.slice(start + 1, end + 2);
}
function line(pattern) {
  const found = SRC.match(pattern);
  if (!found) throw new Error(`${pattern} was not found in ${DASH}.`);
  return found[0];
}

// Each box with a readable value, the setting it is saved as and its name in the error.
const BOXES = {
  al_disk: ['80', 'disk_alert_pct', 'Disk alert threshold'],
  al_ram: ['85', 'ram_alert_pct', 'RAM alert threshold'],
  al_ram_sustain: ['600', 'ram_sustain_s', 'RAM sustain'],
  al_gpu_temp: ['70', 'gpu_temp_alert_c', 'GPU temperature alert'],
  al_gpu_temp_sustain: ['60', 'gpu_temp_sustain_s', 'GPU temperature sustain'],
  al_gpu_thr_sustain: ['90', 'gpu_throttle_sustain_s', 'GPU throttle sustain'],
  al_gpu_vram: ['88', 'gpu_vram_alert_pct', 'GPU VRAM alert'],
  al_gpu_vram_free: ['3000', 'gpu_vram_free_alert_mb', 'Free VRAM alert'],
};

const boxes = {};
const posts = [];
const shown = [];
let waiting = null;   // the save the page's timer would start
const ctx = {
  JSON,
  AI_SERVERS_LOADED: false,
  TARIFF_DUAL: false,
  I18N: { t: (key, text) => text },
  setTimeout: fn => { waiting = fn; },
  clearTimeout() { waiting = null; },
  async loadAlerts() {},
  fillBrief() {},
  showAlertStatus: (level, text) => shown.push([level, text]),
  document: {
    activeElement: null,
    getElementById: id => boxes[id]
      || (boxes[id] = { value: '', checked: false, validity: { badInput: false }, addEventListener() {} }),
  },
  async fetch(url, opt) {
    if (opt) posts.push(JSON.parse(opt.body));
    return { json: async () => ({ ok: true }) };
  },
};
vm.createContext(ctx);
// The check is taken with the save functions, so a page without it fails below.
const check = SRC.includes('\nfunction refuseUnreadableNumber(')
  ? [take('const ALERT_NUMBER_BOXES='), line(/^let _numberRefused.*$/m), take('function refuseUnreadableNumber(')] : [];
vm.runInContext([line(/^let _autosaveTimer.*$/m), line(/^function scheduleAutoSave.*$/m), ...check, take('function collectSettingsBody('),
  take('async function saveAlerts('), take('async function autoSaveSettings('),
  line(/^const AUTOSAVE_IDS=[^;]*;/m), take('function wireAutoSave(')].join('\n'), ctx);

const SAVES = { 'automatic save': ctx.autoSaveSettings, 'Save button': ctx.saveAlerts };

// Fill every box, change some, save, and return what was sent and shown.
async function save(how, changes) {
  for (const [id, [value]] of Object.entries(BOXES)) {
    boxes[id] = { value, checked: false, validity: { badInput: false } };
  }
  Object.assign(boxes, changes);
  posts.length = shown.length = 0;
  await SAVES[how]();
  assert.strictEqual(shown.length, 1, `${how}: one message`);
  return { sent: posts[0], level: shown[0][0], text: shown[0][1] };
}
const unreadable = () => ({ value: '', checked: false, validity: { badInput: true } });
const typed = value => ({ value, checked: false, validity: { badInput: false } });

(async () => {
  for (const how of Object.keys(SAVES)) {
    const good = await save(how, {});
    assert.strictEqual(good.level, 'ok', `${how}: readable numbers are saved`);
    for (const [value, key] of Object.values(BOXES)) assert.strictEqual(good.sent[key], value, `${how}: ${key}`);

    for (const id of Object.keys(BOXES)) {
      const bad = await save(how, { [id]: unreadable() });
      assert.strictEqual(bad.sent, undefined, `${how}: nothing is saved with an unreadable ${id}`);
      assert.notStrictEqual(bad.level, 'ok', `${how}: an unreadable ${id} is an error`);
      assert.strictEqual(bad.text, `${BOXES[id][2]} must be a whole number.`);
    }

    const cleared = await save(how, { al_ram: typed(''), al_gpu_vram_free: typed(''), al_ram_sustain: typed('') });
    assert.strictEqual(cleared.level, 'ok', `${how}: clearing a box on purpose is saved`);
    assert.strictEqual(cleared.sent.ram_alert_pct, '', `${how}: an empty RAM box still means no alert`);
    assert.strictEqual(cleared.sent.gpu_vram_free_alert_mb, '');
    assert.strictEqual(cleared.sent.ram_sustain_s, '300');

    // The hub refuses this one, so it has to arrive as typed.
    const long = await save(how, { al_ram_sustain: typed('5000') });
    assert.strictEqual(long.sent.ram_sustain_s, '5000', `${how}: a too long RAM sustain is not cut to 3600`);
    for (const [value, sent] of [['-5', '0'], ['90.5', '90'], ['', '300']]) {
      const other = await save(how, { al_ram_sustain: typed(value) });
      assert.strictEqual(other.sent.ram_sustain_s, sent, `${how}: RAM sustain "${value}" is still saved as ${sent}`);
    }
  }

  // Between "8e" and an empty box the browser fires no change event, only input and blur.
  const handlers = {};
  for (const id of Object.keys(BOXES)) {
    boxes[id] = { ...typed(BOXES[id][0]), addEventListener: (type, fn) => { handlers[`${id} ${type}`] = fn; } };
  }
  ctx.wireAutoSave();
  const fill = (id, value, badInput = false) => {
    Object.assign(boxes[id], { value, validity: { badInput } });
    handlers[`${id} input`]();
  };
  // Leaving only the window or tab also fires blur, but the box stays the active element.
  const leave = (id, windowOnly = false) => {
    ctx.document.activeElement = windowOnly ? boxes[id] : null;
    handlers[`${id} blur`]();
  };
  const savedBy = async start => { posts.length = 0; await start(); return posts[0]; };
  const ids = Object.keys(BOXES);
  for (const id of ids) {
    const [value, key] = BOXES[id];
    const next = ids[(ids.indexOf(id) + 1) % ids.length];
    for (const how of [null, ...Object.keys(SAVES)]) {
      const name = `${id}, ${how ? `error from the ${how}` : 'error not shown yet'}`;
      await ctx.saveAlerts();          // a good Save ends what the last round left behind
      waiting = null;
      leave(id);
      assert.strictEqual(waiting, null, `${name}: without an error, leaving a box saves nothing`);

      fill(id, '', true);
      if (how) await SAVES[how]();
      else leave(id);
      fill(id, '');
      assert.strictEqual(waiting, null, `${name}: nothing is saved while the box is typed in`);
      leave(id, true);
      assert.strictEqual(waiting, null, `${name}: nothing is saved by leaving the window`);
      leave(id);
      assert.ok(waiting, `${name}: clearing the box is saved`);
      assert.notStrictEqual((await savedBy(waiting))[key], value, name);

      // Corrected after that save, and so is a number typed in the next box.
      for (const box of [id, next]) {
        waiting = null;
        fill(box, BOXES[box][0]);
        leave(box);
        assert.ok(waiting, `${name}: the finished number in ${box} is saved`);
        assert.strictEqual((await savedBy(waiting))[BOXES[box][1]], BOXES[box][0], name);
      }
    }
  }
  await ctx.saveAlerts();
  ctx.scheduleAutoSave();
  fill('al_disk', '75');
  assert.ok(waiting, 'without an error, typing leaves a waiting save alone');
  waiting = null;
  fill('al_disk', '', true);
  leave('al_disk');
  assert.ok(waiting, 'leaving an unreadable number shows the error');
  console.log('ok: an unreadable alert number is refused, not saved as an empty box');
})().catch(e => { console.error(e); process.exit(1); });
