/* panel.html 的 loadPick 優先序：URL 參數 > 這台瀏覽器已存的 > 伺服端預設 > DEFAULT_PICK。
 * 跑法：node --test tests/default-pick.cjs
 *
 * 從 panel.html 切出 `const PICK_KEY` 到 `function savePick` 那一段，在 vm 裡用假的
 * localStorage／document／location 跑。每條「伺服端預設生效」都配一條「不生效」的對照組。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const HTML = fs.readFileSync(path.join(path.dirname(__dirname), 'panel.html'), 'utf8');
const start = HTML.indexOf("const PICK_KEY = 'workroom-style-pick';");
const end = HTML.indexOf('function savePick');
assert.ok(start > 0 && end > start, '在 panel.html 找不到 PICK_KEY…savePick 那一段');
const SRC = HTML.slice(start, end) + '\nthis.loadPick = loadPick; this.DEFAULT_PICK = DEFAULT_PICK;';

const CHIIKAWA = {actor: 'chiikawa-motion-v1', props: 'meadow', scene: 'meadow', relations: 'meadow',
                  actorMode: 'mixed', actorPool: ['chiikawa-motion-v1', 'hachiware-motion-v1', 'usagi-motion-v1']};

function run({saved, meta, search = ''}) {
  const store = saved === undefined ? {} : {'workroom-style-pick': JSON.stringify(saved)};
  const sandbox = {
    URLSearchParams,
    location: {search},
    localStorage: {getItem: k => (k in store ? store[k] : null)},
    document: {querySelector: () => (meta === undefined ? null : {content: meta})},
  };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return JSON.parse(JSON.stringify(sandbox.loadPick()));
}

test('沒有伺服端預設：退回 DEFAULT_PICK（舊行為）', () => {
  assert.equal(run({}).actor, 'pocket-chibi');
  assert.equal(run({meta: '{}'}).actor, 'pocket-chibi');
});

test('新瀏覽器（沒存過）＋伺服端預設＝吉伊卡娃', () => {
  const pick = run({meta: JSON.stringify(CHIIKAWA)});
  assert.deepEqual({...pick, ...{}}, {...pick, ...CHIIKAWA});
  assert.equal(pick.scene, 'meadow');
  assert.equal(pick.actorMode, 'mixed');
});

test('這台瀏覽器已存過：存檔蓋過伺服端預設，而且不逐鍵混合', () => {
  const pick = run({saved: {actor: 'neo-cat', scene: 'neo'}, meta: JSON.stringify(CHIIKAWA)});
  assert.equal(pick.actor, 'neo-cat');
  assert.equal(pick.scene, 'neo');
  assert.equal(pick.actorMode, 'single');      // 不是伺服端的 mixed
  assert.equal(pick.props, 'pocket');          // 缺的鍵來自 DEFAULT_PICK，不是伺服端
});

test('URL 參數蓋過一切', () => {
  const pick = run({saved: {actor: 'neo-cat'}, meta: JSON.stringify(CHIIKAWA), search: '?actor=classic-cat'});
  assert.equal(pick.actor, 'classic-cat');
  assert.equal(run({meta: JSON.stringify(CHIIKAWA), search: '?scene=cafe'}).scene, 'cafe');
});

test('meta 沒被替換（直接開檔）或不是物件：當作沒有', () => {
  assert.equal(run({meta: '__DEFAULT_PICK__'}).actor, 'pocket-chibi');
  assert.equal(run({meta: '[1,2]'}).actor, 'pocket-chibi');
});
