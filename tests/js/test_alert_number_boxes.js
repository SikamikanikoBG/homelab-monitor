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
const ctx = {
  JSON,
  AI_SERVERS_LOADED: false,
  TARIFF_DUAL: false,
  I18N: { t: (key, text) => text },
  scheduleAutoSave() {},
  async loadAlerts() {},
  fillBrief() {},
  showAlertStatus: (level, text) => shown.push([level, text]),
  document: {
    getElementById: id => boxes[id]
      || (boxes[id] = { value: '', checked: false, validity: { badInput: false } }),
  },
  async fetch(url, opt) {
    if (opt) posts.push(JSON.parse(opt.body));
    return { json: async () => ({ ok: true }) };
  },
};
vm.createContext(ctx);
// The check is taken with the save functions, so a page without it fails below.
const check = SRC.includes('\nfunction refuseUnreadableNumber(')
  ? [take('const ALERT_NUMBER_BOXES='), take('function refuseUnreadableNumber(')] : [];
vm.runInContext([line(/^let _autosaveTimer.*$/m), ...check, take('function collectSettingsBody('),
  take('async function saveAlerts('), take('async function autoSaveSettings(')].join('\n'), ctx);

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

  // After an error, a box that is cleared may send no change event and so no save.
  // The note has to stay until a save is let through or the form is filled again.
  // The stand-in page makes up any element it is asked for, so look for the real one.
  assert.match(SRC, /<p [^>]*id="al_number_note"/, 'the page has the note');
  for (const how of Object.keys(SAVES)) {
    const note = () => boxes.al_number_note.textContent;
    await save(how, { al_gpu_temp: unreadable() });
    assert.match(note(), /^GPU temperature alert must be a whole number\. .*press Save/, `${how}: the note stays`);
    await save(how, {});
    assert.strictEqual(note(), '', `${how}: a good save clears the note`);
  }
  await save('Save button', { al_ram: unreadable() });
  vm.runInContext(take('async function loadAlerts('), ctx);
  await ctx.loadAlerts().catch(() => {});   // the rest of the form is not set up here
  assert.strictEqual(boxes.al_number_note.textContent, '', 'a form filled again has no note');
  console.log('ok: an unreadable alert number is refused, not saved as an empty box');
})().catch(e => { console.error(e); process.exit(1); });
