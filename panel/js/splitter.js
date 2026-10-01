/* 舞台（focus space）與右欄終端之間的分隔線（Leon 2026-09-14「兩個區塊中間是可以調整的」）。
 *
 * 規則：
 *   - 拖動改右欄寬度（`.work-layout` 的 --rt-w），舞台吃剩下的。右欄 ≥ 320px（再窄 TUI 不堪用，
 *     RIGHT-TERM.md §2 #8）、舞台 ≥ 480px；兩個打架時（視窗 < 800px）右欄的 320 優先。視窗縮放時重新夾住。
 *   - **拖曳期間所有 iframe 設 pointer-events:none**（body.rt-dragging）：滑鼠一進跨 origin 的 iframe，
 *     父頁就收不到 pointermove，拖曳會卡住。沒有用 setPointerCapture 取代這一步——兩引擎對跨 origin
 *     iframe 的 capture 行為不保證一致，而 pointer-events:none 是兩邊都成立的做法。
 *   - 終端的新尺寸走既有路徑：iframe 變寬變窄 → 裡面的 window resize → xterm fit → /api/term/resize（js/term.js）。
 *   - 鍵盤：←／→ 每次 16px（Shift 64px）、Home／End 到最小／最大、Enter 或雙擊回預設寬。
 *   - 記住寬度：localStorage（每台瀏覽器自己的偏好），讀寫包 try/catch，讀不到就用預設。
 *     斷點（≤1100 → 340、≤1280 → 360、其餘 420）只在**沒有記住值**時決定預設寬。
 *   - ≤760px 直排時分隔線不顯示（CSS）。右欄收合時它跟著右欄一起藏起來。
 *   - **reserved**：版面若另外多一個實體欄位，那一格的寬度不屬於舞台也不屬於右欄，所以
 *     (a) 夾住右欄寬的時候要先扣掉，否則右欄可以一路拖到把舞台壓成 0；
 *     (b) 拖曳的「游標 X → 右欄寬」換算也要扣掉（見 onMove）。`reserved` 預設 0。
 *     任務動態自 2026-09-17 改為 overlay，目前沒有呼叫端傳入 reserved；保留這個泛用能力與純函式契約。
 *     預設寬（defaultWidth）仍用整條 layout 的寬度算：那是「這台螢幕適合多寬的終端」，
 *     跟旁邊此刻有沒有開動態面板無關，不然開一次動態就把記不住的預設值改掉了。
 *
 * 純函式（bounds／clamp／defaultWidth／keyWidth）跟 DOM 分開，tests/splitter.cjs 直接測。
 */
(function (global) {
  'use strict';

  var MIN_RT = 320, MIN_STAGE = 480, STEP = 16, BIG_STEP = 64;
  var KEY = 'panel.rightTermWidth';

  function defaultWidth(total) { return total <= 1100 ? 340 : (total <= 1280 ? 360 : 420); }

  function bounds(total, reserved) {
    return {min: MIN_RT, max: Math.max(MIN_RT, Math.floor(total) - (reserved || 0) - MIN_STAGE)};
  }

  function clamp(width, total, reserved) {
    var b = bounds(total, reserved);
    return Math.min(b.max, Math.max(MIN_RT, Math.round(width)));
  }

  /* 按鍵 → 新寬度；null＝回預設；undefined＝這個鍵不歸我管。 */
  function keyWidth(key, shift, width, total, reserved) {
    var step = shift ? BIG_STEP : STEP, b = bounds(total, reserved);
    if (key === 'ArrowLeft') return clamp(width + step, total, reserved);   // 分隔線往左＝右欄變寬
    if (key === 'ArrowRight') return clamp(width - step, total, reserved);
    if (key === 'Home') return b.min;
    if (key === 'End') return b.max;
    if (key === 'Enter') return null;
    return undefined;
  }

  function readSaved() {
    try {
      var v = Number(global.localStorage.getItem(KEY));
      return Number.isFinite(v) && v > 0 ? v : null;
    } catch (e) {
      return null;                     // 私密模式、被擋：用預設，不影響畫面
    }
  }
  function save(v) {
    try {
      if (v == null) global.localStorage.removeItem(KEY);
      else global.localStorage.setItem(KEY, String(v));
    } catch (e) {
      /* 存不了：這一次照樣生效，只是重新整理後回預設 */
    }
  }

  /* 這一格被字級倍率（CSS zoom，ADR-0019）縮放了多少。
   *
   * 為什麼非得除掉它：兩引擎實測（Chromium 140 / WebKit 26，tests/fontsize-darkmode-browser.cjs
   * 有對照斷言）**getBoundingClientRect() 與 e.clientX 都是視覺 px（含 zoom），
   * 而 --rt-w 是寫進被縮放的那一層、算在版面 px**。130% 時直接相減會得到大 1.3 倍的寬度，
   * 表現是「一拖就跳掉、而且怎麼拖都碰不到最小值」——看起來像夾值壞了，其實是單位錯了。
   * MIN_RT／MIN_STAGE／記住的寬度全部是版面 px，所以換算在進 clamp 之前做完。
   *
   * currentCSSZoom 兩引擎都有（實測）；沒有的殼退回呼叫端給的 opts.zoom()，再沒有就當 1
   * （等於 2026-09-14 那版的行為，一個字都沒差）。 */
  function zoomOf(layout, opts) {
    var z = layout && layout.currentCSSZoom;
    if (typeof z === 'number' && z > 0) return z;
    z = opts.zoom ? Number(opts.zoom()) : 1;
    return Number.isFinite(z) && z > 0 ? z : 1;
  }

  /* opts: {layout, handle, onChange(width), reserved?(), zoom?()} */
  function create(opts) {
    var h = opts.handle, saved = readSaved(), width = null, dragging = false;

    function zoom() { return zoomOf(opts.layout, opts); }
    function total() { return opts.layout.getBoundingClientRect().width / zoom(); }
    /* 舞台與右欄之間被別人佔掉的寬（目前只有任務動態那一格）。沒給就是 0。 */
    function reserved() { return opts.reserved ? (opts.reserved() || 0) : 0; }

    function apply(w) {
      var t = total(), r = reserved(), b = bounds(t, r);
      width = clamp(w == null ? defaultWidth(t) : w, t, r);
      opts.layout.style.setProperty('--rt-w', width + 'px');
      h.setAttribute('aria-valuenow', String(width));
      h.setAttribute('aria-valuemin', String(b.min));
      h.setAttribute('aria-valuemax', String(b.max));
      h.setAttribute('aria-valuetext', '右欄寬 ' + width + ' px');
      if (opts.onChange) opts.onChange(width);
    }

    function onMove(e) {
      if (!dragging) return;
      e.preventDefault();
      /* 兩件事疊在同一行，順序不能反（tests/splitter.cjs 釘住這個順序）：
         (1) 右欄若不貼版面右緣（右邊還隔著實體保留欄），要扣掉 reserved，
             否則右欄寬會多算整格、分隔線一拖就跳。
             ——2026-09-17 起任務動態改 overlay，面板本身不再傳 reserved（見 panel.html），
             但這一項留著：它是純函式契約，哪天又多一個實體欄位就會生效。
         (2) rect.right 與 e.clientX 是**視覺 px（含 zoom）**，而 reserved()（呼叫端量的是
             offsetWidth）與 --rt-w／MIN_* 都是**版面 px（不含）**。
         所以先把游標那一段除回版面 px，**再**扣 reserved——先扣會把版面 px 從視覺 px 裡減掉，
         130% 底下每格差 30%，表現是「開著保留欄時分隔線位置偏掉」。 */
      apply((opts.layout.getBoundingClientRect().right - e.clientX) / zoom() - reserved());
    }
    function end() {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove('rt-dragging');
      global.removeEventListener('pointermove', onMove);
      global.removeEventListener('pointerup', end);
      global.removeEventListener('pointercancel', end);
      global.removeEventListener('blur', end);
      saved = width;
      save(saved);
    }

    h.addEventListener('pointerdown', function (e) {
      if (e.button !== 0) return;
      e.preventDefault();              // 不要選到文字
      dragging = true;
      document.body.classList.add('rt-dragging');
      global.addEventListener('pointermove', onMove);
      global.addEventListener('pointerup', end);
      global.addEventListener('pointercancel', end);
      global.addEventListener('blur', end);
    });
    h.addEventListener('keydown', function (e) {
      var next = keyWidth(e.key, e.shiftKey, width, total(), reserved());
      if (next === undefined) return;
      e.preventDefault();
      saved = next;
      save(next);
      apply(next);
    });
    h.addEventListener('dblclick', function () {
      saved = null;
      save(null);
      apply(null);
    });
    global.addEventListener('resize', function () { apply(saved); });
    apply(saved);

    return {
      refresh: function () { apply(saved); },
      width: function () { return width; }
    };
  }

  global.PanelSplitter = {create: create, bounds: bounds, clamp: clamp, defaultWidth: defaultWidth,
                          keyWidth: keyWidth, zoomOf: zoomOf,
                          MIN_RT: MIN_RT, MIN_STAGE: MIN_STAGE, KEY: KEY};
})(window);
