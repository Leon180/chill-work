/* 舞台／右欄分隔線的純函式測試（js/splitter.js）。跑法：node --test tests/splitter.cjs
 * 突變（拿掉最小寬夾值）在 tests/right_term_mutants.py。 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(path.dirname(__dirname), 'js', 'splitter.js'), 'utf8');
const ctx = vm.createContext({window: {}});
vm.runInContext(SOURCE, ctx);
const S = ctx.window.PanelSplitter;

test('clamp keeps the terminal at least 320px and the stage at least 480px', () => {
  assert.equal(S.clamp(100, 1440), 320, 'min terminal width');
  assert.equal(S.clamp(1200, 1440), 960, 'max = total - 480');
  assert.equal(S.clamp(600, 1440), 600, 'control: in range is untouched');
  assert.equal(S.clamp(600, 900), 420, 'window shrinks → re-clamped');
  assert.equal(S.clamp(500, 780), 320, 'when both minimums collide the terminal minimum wins');
});

test('bounds are what aria-valuemin/max report', () => {
  assert.deepEqual(JSON.parse(JSON.stringify(S.bounds(1440))), {min: 320, max: 960});
  assert.deepEqual(JSON.parse(JSON.stringify(S.bounds(700))), {min: 320, max: 320});
});

test('breakpoints only decide the default width', () => {
  assert.equal(S.defaultWidth(1440), 420);
  assert.equal(S.defaultWidth(1280), 360);
  assert.equal(S.defaultWidth(1100), 340);
});

test('keyboard: arrows step 16 (shift 64), Home/End go to min/max, Enter resets, others ignored', () => {
  assert.equal(S.keyWidth('ArrowLeft', false, 420, 1440), 436, 'separator moves left → terminal wider');
  assert.equal(S.keyWidth('ArrowRight', false, 420, 1440), 404);
  assert.equal(S.keyWidth('ArrowLeft', true, 420, 1440), 484);
  assert.equal(S.keyWidth('ArrowRight', false, 330, 1440), 320, 'arrow also clamps');
  assert.equal(S.keyWidth('Home', false, 500, 1440), 320);
  assert.equal(S.keyWidth('End', false, 500, 1440), 960);
  assert.equal(S.keyWidth('Enter', false, 500, 1440), null);
  assert.equal(S.keyWidth('a', false, 500, 1440), undefined);
});

/* reserved 是 splitter 的泛用保留欄契約；目前動態已改 overlay，面板本身不再傳這個參數。 */
test('reserved columns come out of the stage budget, not the terminal', () => {
  assert.deepEqual(JSON.parse(JSON.stringify(S.bounds(1440, 0))), {min: 320, max: 960}, 'control: 0 === 沒給');
  assert.deepEqual(JSON.parse(JSON.stringify(S.bounds(1440, 420))), {min: 320, max: 540}, '960 - 420');
  assert.equal(S.clamp(600, 1440, 420), 540, '超過上限被夾回來');
  assert.equal(S.clamp(420, 1440, 420), 420, '對照組：預設寬在範圍內，開動態也不動它');
  assert.equal(S.clamp(600, 1000, 420), 320, '三格擠不下時仍是終端的 320 優先');
  assert.equal(S.keyWidth('End', false, 420, 1440, 420), 540, 'End 到的是扣掉那一格之後的上限');
  assert.equal(S.keyWidth('ArrowLeft', false, 536, 1440, 420), 540, '方向鍵也夾在新上限');
  assert.equal(S.defaultWidth(1440), 420, '預設寬只看螢幕，不看此刻有沒有開動態');
});

/* 有實體保留欄時的指標映射：拖曳時「游標 X → 右欄寬」這段換算在 create() 裡面，bounds／clamp 測不到它——
   上面那條 reserved 測試只驗夾限，把換算寫錯照樣全綠。所以這裡用假 DOM 把 create() 跑起來，
   真的送一次 pointerdown＋pointermove，量 --rt-w。
   動態貼在畫面最右之後右欄不再貼版面右緣，右邊還隔著 --feed-w，換算必須扣掉它。

   zoomRatio 是 2026-09-17 併字級那一輪之後加的**選用**參數：不給就完全沒有 opts.zoom，
   等於這條測試原本的行為（下面那條測試一個字都沒改）。給了才會跑最後一條。 */
function dragHarness(totalWidth, reservedWidth, zoomRatio) {
  const vars = {}, handleHandlers = {}, windowListeners = {}, store = {};
  const fakeWindow = {
    localStorage: {
      getItem: key => (key in store ? store[key] : null),
      setItem: (key, value) => { store[key] = String(value); },
      removeItem: key => { delete store[key]; }
    },
    addEventListener: (type, fn) => { (windowListeners[type] = windowListeners[type] || []).push(fn); },
    removeEventListener: (type, fn) => {
      windowListeners[type] = (windowListeners[type] || []).filter(other => other !== fn);
    }
  };
  const fakeDocument = {body: {classList: {add() {}, remove() {}}}};
  const dragCtx = vm.createContext({window: fakeWindow, document: fakeDocument});
  vm.runInContext(SOURCE, dragCtx);

  dragCtx.window.PanelSplitter.create({
    layout: {
      getBoundingClientRect: () => ({left: 0, right: totalWidth, width: totalWidth}),
      style: {setProperty: (name, value) => { vars[name] = value; }}
    },
    handle: {
      addEventListener: (type, fn) => { handleHandlers[type] = fn; },
      setAttribute: () => {}
    },
    reserved: () => reservedWidth,
    /* 沒給 zoomRatio 就不放 zoom——zoomOf() 兩邊都沒有時退回 1。 */
    zoom: zoomRatio === undefined ? undefined : () => zoomRatio
  });

  return {
    dragTo(clientX) {
      handleHandlers.pointerdown({button: 0, preventDefault() {}});
      (windowListeners.pointermove || []).forEach(fn => fn({clientX, preventDefault() {}}));
    },
    width: () => Number.parseInt(vars['--rt-w'], 10)
  };
}

test('drag maps the pointer to terminal width across a reserved column', () => {
  /* 對照組：沒有動態那一格時，右欄緊貼版面右緣，寬度就是 right - clientX。 */
  const closed = dragHarness(1440, 0);
  closed.dragTo(900);
  assert.equal(closed.width(), 540, '對照組：沒開動態時 1440 - 900');

  /* 動態開著（420px，貼畫面最右）：右欄佔 [600,1020]，把手在 600。
     游標拖到 600 就該得到 420，扣掉 reserved 之前會得到 1440-600=840 → 夾成上限 540。 */
  const open = dragHarness(1440, 420);
  open.dragTo(600);
  assert.equal(open.width(), 420, '游標在右欄左緣 → 右欄寬 = 1440 - 420(動態) - 600');

  open.dragTo(680);
  assert.equal(open.width(), 340, '把手往右推 80px → 右欄窄 80px，不是別的數字');

  open.dragTo(200);
  assert.equal(open.width(), 540, '拖過頭仍夾在扣掉動態之後的上限（1440-420-480）');
});

/* 字級倍率（ADR-0019）：整個面板用 CSS zoom 縮放，而 getBoundingClientRect() 與 e.clientX
   都是**視覺 px（含 zoom）**，--rt-w／MIN_RT／MIN_STAGE 都是**版面 px（不含）**。
   zoomOf() 是那個換算的單一來源，所以它的退路要一條一條釘住——
   退錯到 0 或 NaN 的話 total() 會變成 Infinity／NaN，夾值整組失效。 */
test('zoomOf: currentCSSZoom 優先，其次呼叫端給的值，再其次 1', () => {
  assert.equal(S.zoomOf({currentCSSZoom: 1.3}, {}), 1.3, '引擎自己講的最準');
  assert.equal(S.zoomOf({currentCSSZoom: 1.3}, {zoom: () => 0.9}), 1.3, '引擎有講就不看呼叫端');
  assert.equal(S.zoomOf({}, {zoom: () => 1.15}), 1.15, '沒有 currentCSSZoom 的殼：用呼叫端給的');
  assert.equal(S.zoomOf({}, {}), 1, '兩邊都沒有：1（＝2026-09-14 那版的行為）');
  assert.equal(S.zoomOf(null, {}), 1, '連元素都沒有');
  assert.equal(S.zoomOf({currentCSSZoom: 0}, {}), 1, '0 不是合法倍率：除以 0 會讓 total 變 Infinity');
  assert.equal(S.zoomOf({currentCSSZoom: -1}, {}), 1, '負數同理');
  assert.equal(S.zoomOf({}, {zoom: () => NaN}), 1, 'NaN 會讓夾值整組失效，退回 1');
  assert.equal(S.zoomOf({}, {zoom: () => 'x'}), 1, '不是數字');
});

/* 指標映射 ✕ 字級倍率（2026-09-17 把「動態移到最右」與「字級四段」兩輪合在一起時才出現）：
   onMove 那一行上有兩個修正疊在一起，而**順序是有意義的**——
     rect.right／e.clientX 是視覺 px（含 zoom）；
     reserved()（panel.html 的 feedWidth() 用 offsetWidth）與 --rt-w／MIN_* 是版面 px（不含）。
   所以必須先 ÷zoom 再扣 reserved。兩邊各自的測試都驗不到這件事：
   上面那條指標映射測試沒有 zoom（＝1），zoomOf 那條沒有碰 onMove。 */
test('drag: 先除掉倍率再扣動態那一格（順序反過來會差一個 reserved×(1-1/zoom)）', () => {
  /* 視覺寬 2600 ＝ 版面寬 2000（zoom 1.3）；動態那一格 420 是**版面 px**。
     夾限：min 320，max 2000 - 420 - 480 = 1100。 */
  const zoomed = dragHarness(2600, 420, 1.3);

  zoomed.dragTo(1300);
  assert.equal(zoomed.width(), 580, '(2600-1300)/1.3 - 420 = 580');
  /* 對照組意義：同一次拖曳，三種寫錯的版本各會給出別的數字——
       先扣再除     (2600-420-1300)/1.3 = 676
       只扣不除     2600-420-1300       = 880（＝併進來之前 main 的寫法）
       只除不扣     (2600-1300)/1.3     = 1000（＝併進來之前本分支的寫法）
     四個數字互不相同，所以這條測試分得出「合對了」與「合成其中一半」。 */

  zoomed.dragTo(1430);
  assert.equal(zoomed.width(), 480, '游標往右 130 視覺 px ＝ 右欄窄 100 版面 px');

  zoomed.dragTo(200);
  assert.equal(zoomed.width(), 1100, '拖過頭仍夾在版面 px 的上限（2000-420-480）');

  /* 對照組：倍率 1 時這一行必須退回 2026-09-17 那版的行為，一個 px 都不差。 */
  const plain = dragHarness(2600, 420, 1);
  plain.dragTo(1300);
  assert.equal(plain.width(), 880, '倍率 1：2600 - 420 - 1300');
});
