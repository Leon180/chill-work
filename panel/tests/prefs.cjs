/* 顯示偏好（js/prefs.js）的純函式／狀態機測試。跑法：node --test tests/prefs.cjs
 *
 * 這一支釘的是「**讀進來的東西都不可信**」那幾條：localStorage 的值是同源的任何 script
 * 都寫得進去的，matchMedia 在舊殼上可能根本沒有，而 setScale 的參數會從 DOM 的
 * data-* 屬性（字串）過來。三個入口各自的失敗路徑都要有對照組，
 * 否則「白名單有效」跟「白名單根本沒被呼叫到」在綠燈下長得一樣。
 *
 * 瀏覽器那一半（zoom 真的套上去、跨 origin 送進終端頁）在 tests/fontsize-darkmode-browser.cjs。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SRC = fs.readFileSync(path.join(path.dirname(__dirname), 'js', 'prefs.js'), 'utf8');

/* 最小的假 window：只有 js/prefs.js 真的會碰到的那幾樣。
   store===null 代表「localStorage 一碰就丟例外」（私密視窗／站台資料被擋）。 */
function makeWindow(opts) {
  opts = opts || {};
  const store = opts.store === null ? null : Object.assign({}, opts.store);
  const listeners = [];
  const root = {style: {_p: {}, setProperty(k, v) { this._p[k] = v; }, colorScheme: ''}, dataset: {}};
  const win = {
    document: {documentElement: root},
    localStorage: {
      getItem(k) { if (store === null) throw new Error('SecurityError'); return k in store ? store[k] : null; },
      setItem(k, v) { if (store === null) throw new Error('SecurityError'); store[k] = String(v); }
    },
    matchMedia: opts.noMatchMedia ? undefined : function () {
      return {matches: !!opts.systemDark,
              addEventListener(_, fn) { listeners.push(fn); }};
    }
  };
  /* js/prefs.js 的最後一行是 `})(window)`，所以沙盒的全域裡必須有一個叫 window 的東西
     指向這份假 window（tests/splitter.cjs 同一招）。 */
  const sandbox = {window: win};
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox);
  return {win, root, store, fireSystemChange(dark) { opts.systemDark = dark; listeners.forEach(fn => fn()); }};
}

test('白名單：四段之外一律 null，不夾值', () => {
  const {win} = makeWindow();
  const P = win.PanelPrefs;
  // 跨 vm realm 的陣列原型不同，deepStrictEqual 會因此紅掉（tests/splitter.cjs 同一招）
  assert.deepEqual(JSON.parse(JSON.stringify(P.SCALES)), [0.9, 1, 1.15, 1.3]);
  for (const ok of [0.9, 1, 1.15, 1.3]) assert.equal(P.validScale(ok), ok, '對照組：合法值原樣回來');
  assert.equal(P.validScale('1.15'), 1.15, 'DOM 的 data-* 是字串，要收');
  for (const bad of [1.2, 0, -1, 2, 1e9, NaN, Infinity, null, undefined, 'big', {}, []])
    assert.equal(P.validScale(bad), null, `${String(bad)} 必須被擋（夾值會讓它看起來像成功）`);
});

test('配色白名單：只有 light／dark／system', () => {
  const {win} = makeWindow();
  const P = win.PanelPrefs;
  for (const ok of ['light', 'dark', 'system']) assert.equal(P.validScheme(ok), ok);
  for (const bad of ['Dark', 'auto', '', 'light dark', null, 1]) assert.equal(P.validScheme(bad), null);
});

test('沒存過：100% ＋ 跟隨系統，而且 --ui-zoom 真的寫出去了', () => {
  const {win, root} = makeWindow();
  const prefs = win.PanelPrefs.create({});
  assert.equal(prefs.scale(), 1);
  assert.equal(prefs.scheme(), 'system');
  assert.equal(root.style._p['--ui-zoom'], '1');
  assert.equal(root.dataset.colorScheme, 'light', '系統是淺色 → 解析成 light');
  assert.equal(root.dataset.colorSchemePref, 'system', '按鈕要標得出使用者選的是「跟隨系統」');
});

test('存過的值讀得回來', () => {
  const {win, root} = makeWindow({store: {'panel.fontScale': '1.3', 'panel.colorScheme': 'dark'}});
  const prefs = win.PanelPrefs.create({});
  assert.equal(prefs.scale(), 1.3);
  assert.equal(prefs.scheme(), 'dark');
  assert.equal(root.style._p['--ui-zoom'], '1.3');
  assert.equal(root.dataset.colorScheme, 'dark');
});

test('localStorage 裡的垃圾值退回預設（而不是照套）', () => {
  const {win, root} = makeWindow({store: {'panel.fontScale': '9', 'panel.colorScheme': 'neon'}});
  const prefs = win.PanelPrefs.create({});
  assert.equal(prefs.scale(), 1, '9 不在白名單');
  assert.equal(prefs.scheme(), 'system');
  assert.equal(root.style._p['--ui-zoom'], '1');
});

test('localStorage 丟例外：用預設，而且面板照樣能切（只是記不住）', () => {
  const {win, root} = makeWindow({store: null});
  const prefs = win.PanelPrefs.create({});
  assert.equal(prefs.scale(), 1, '讀不到 → 預設');
  assert.equal(prefs.setScale(1.15), true, '寫不進去也要照樣生效');
  assert.equal(prefs.scale(), 1.15);
  assert.equal(root.style._p['--ui-zoom'], '1.15');
});

test('setScale／setScheme：不合法就什麼都不做，回 false', () => {
  const {win, root} = makeWindow();
  const calls = [];
  const prefs = win.PanelPrefs.create({onScale: s => calls.push(s), onScheme: (r, p) => calls.push(r + '/' + p)});
  assert.deepEqual(calls, [], '建立時**不**叫回呼：那時右欄與分隔線都還沒建好');

  assert.equal(prefs.setScale(1.3), true);
  assert.deepEqual(calls, [1.3]);
  assert.equal(prefs.setScale(1.2), false, '不在白名單');
  assert.equal(prefs.scale(), 1.3, '失敗的那次不能動到目前的值');
  assert.equal(root.style._p['--ui-zoom'], '1.3');
  assert.deepEqual(calls, [1.3], '失敗的那次也不該叫回呼');

  assert.equal(prefs.setScheme('dark'), true);
  assert.equal(prefs.setScheme('neon'), false);
  assert.equal(prefs.scheme(), 'dark');
  assert.deepEqual(calls, [1.3, 'dark/dark']);
});

test('跟隨系統：系統換色會跟著換；使用者自己選過就不跟', () => {
  const h = makeWindow({systemDark: false});
  const seen = [];
  const prefs = h.win.PanelPrefs.create({onScheme: r => seen.push(r)});
  assert.equal(h.root.dataset.colorScheme, 'light');

  h.fireSystemChange(true);
  assert.equal(h.root.dataset.colorScheme, 'dark', '跟隨系統 → 跟著變深');
  assert.deepEqual(seen, ['dark']);

  prefs.setScheme('light');
  seen.length = 0;
  h.fireSystemChange(false);
  h.fireSystemChange(true);
  assert.equal(h.root.dataset.colorScheme, 'light', '使用者選了淺色，系統怎麼變都不動');
  assert.deepEqual(seen, [], '也不該叫回呼');
});

test('沒有 matchMedia 的殼：當淺色，不丟例外', () => {
  const {win, root} = makeWindow({noMatchMedia: true});
  const prefs = win.PanelPrefs.create({});
  assert.equal(prefs.resolved(), 'light');
  assert.equal(root.dataset.colorScheme, 'light');
  assert.equal(prefs.setScheme('dark'), true, '手動選深色仍然要能用');
  assert.equal(root.dataset.colorScheme, 'dark');
});
