// The in-app confirm: the question becomes the title, and nothing falls back to
// the browser's own boxes, which ignore the theme.
const fs = require('fs'), path = require('path'), assert = require('assert');
const dir = path.join(__dirname, '..', '..', 'static');
const html = fs.readFileSync(path.join(dir, 'dashboard.html'), 'utf8');
const src = /function askParts\(text\)\{[\s\S]*?\n\}/.exec(html)[0];
const askParts = new Function(src + '; return askParts;')();

assert.deepStrictEqual(askParts("Remove host 'a'? Its history is kept."), ["Remove host 'a'?", 'Its history is kept.']);
assert.deepStrictEqual(askParts('Update to v1.2.3 now?\n\nIt restarts.'), ['Update to v1.2.3 now?', 'It restarts.']);
assert.deepStrictEqual(askParts('撤销此 API 密钥？客户端将停止工作。'), ['撤销此 API 密钥？', '客户端将停止工作。']);
assert.deepStrictEqual(askParts('Delete this rule?'), ['Delete this rule?', '']);

for (const f of ['dashboard.html', 'agent.js', 'csrf.js']) {
  const code = fs.readFileSync(path.join(dir, f), 'utf8').replace(/<!--[\s\S]*?-->/g, '').replace(/\/\/.*$/gm, '');
  assert(!/(^|[^\w.])(confirm|prompt|alert)\(/m.test(code), f + ' uses a browser dialog; use hlConfirm / hlPrompt');
  for (const line of code.split('\n')) {
    if (/hlConfirm\(/.test(line) && !/function hlConfirm/.test(line)) assert(/await hlConfirm\(/.test(line), f + ': hlConfirm must be awaited: ' + line.trim());
  }
}
console.log('confirm dialog: ok');
