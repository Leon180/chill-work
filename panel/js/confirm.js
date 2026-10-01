/* 頁內的確認框。**取代 window.confirm()**，回傳 Promise<boolean>。
 *
 * 為什麼不用 confirm()：Tauri 的 WKWebView 殼沒有實作 UI delegate 的 confirm panel，
 * `confirm()` 不跳視窗、直接回 false（APP-ASSESSMENT.md §4 實測 3 ms）。
 * 那會讓「停止」「叫回」「刪便條」「執行復原」這幾顆按鈕**按了靜默地什麼都不做**。
 * 網頁版也一起受惠：樣式跟面板一致、文案可以排版、按鈕可以標成危險動作。
 *
 * 用法：
 *   if (!await PanelConfirm.ask({body: '要停止嗎？', confirmLabel: '停止', danger: true})) return;
 *
 * 取消（Esc、點取消、任何其他關閉途徑）一律 resolve(false)——呼叫端的 early return
 * 跟原本 confirm() 回 false 時完全一樣，不會有「取消了卻還是送出」的路徑。
 *
 * 樣式與 DOM 都在這一檔自己長出來（跟 js/tracking.js 同一個做法），
 * panel.html 只多一行 <script>——那個檔跟 Codex 共用，接觸面越小越好。
 */
(function (global) {
  'use strict';

  var CSS = [
    '#panel-confirm{margin:auto;padding:0;width:min(420px,calc(100% - 32px));max-width:100%;',
    '  border:2px solid var(--line);border-radius:4px;background:var(--surface);color:var(--text);',
    '  box-shadow:6px 6px 0 var(--ink)}',
    '#panel-confirm::backdrop{background:var(--backdrop)}',
    '#panel-confirm h2{margin:0;padding:18px 20px 0;font-size:16px}',
    '#panel-confirm .pc-body{padding:10px 20px 18px;font-size:13px;line-height:1.7;',
    '  white-space:pre-wrap;overflow-wrap:anywhere}',
    '#panel-confirm .pc-foot{display:flex;justify-content:flex-end;gap:10px;padding:0 20px 18px}',
    '#panel-confirm .pc-foot button{padding:8px 16px}',
    /* 危險動作（停止、刪除、執行復原）的確認鈕：沿用 #d-rm-go 既有的紅底白字，
       跟旁邊的「取消」一眼分得出來，不是兩顆長一樣的按鈕。 */
    '#panel-confirm .pc-go{background:var(--accent);color:var(--on-accent);box-shadow:3px 3px 0 var(--ink);font-weight:750}',
    '#panel-confirm .pc-go.danger{background:var(--danger);border-color:var(--danger);color:var(--on-ink)}',
    '#panel-confirm .pc-go.danger:hover{background:var(--danger);filter:brightness(1.12)}',
    'body[data-skin="pocket"] #panel-confirm{border-width:1px;border-radius:10px;box-shadow:0 8px 24px var(--shadow-soft)}',
    'body[data-skin="pocket"] #panel-confirm .pc-go{box-shadow:0 2px 6px var(--shadow-soft)}'
  ].join('\n');

  var dialog = null, titleEl = null, bodyEl = null, goBtn = null, cancelBtn = null;
  var pending = null;        // 這一次 ask() 的 resolve；null 代表沒有進行中的確認
  var opener = null;         // 開之前有焦點的那個元素，關閉後要把焦點還它

  /* 最近被按到的那顆按鈕。為什麼不能只看 document.activeElement：
     WebKit（Safari／Tauri 的殼）**點按鈕不會把焦點給它**，activeElement 還是 <body>，
     那樣「關閉後焦點回到觸發的按鈕」在 WebKit 就變成「焦點回到 body」。實測抓到的。
     滑鼠走這裡、鍵盤走 activeElement，兩條都對得上。 */
  var lastTrigger = null;
  var FOCUSABLE = 'button, [href], input, select, textarea, [tabindex]';
  document.addEventListener('pointerdown', function (e) {
    var el = e.target;
    lastTrigger = (el && typeof el.closest === 'function' && el.closest(FOCUSABLE)) || null;
  }, true);

  function build() {
    if (dialog) return;
    var style = document.createElement('style');
    style.id = 'panel-confirm-style';
    style.textContent = CSS;
    document.head.appendChild(style);

    dialog = document.createElement('dialog');
    dialog.id = 'panel-confirm';
    dialog.setAttribute('aria-labelledby', 'pc-title');
    dialog.setAttribute('aria-describedby', 'pc-body');
    titleEl = document.createElement('h2');
    titleEl.id = 'pc-title';
    bodyEl = document.createElement('div');
    bodyEl.id = 'pc-body';
    bodyEl.className = 'pc-body';
    cancelBtn = document.createElement('button');
    cancelBtn.id = 'pc-cancel';
    cancelBtn.type = 'button';
    goBtn = document.createElement('button');
    goBtn.id = 'pc-go';
    goBtn.type = 'button';
    var foot = document.createElement('div');
    foot.className = 'pc-foot';
    foot.append(cancelBtn, goBtn);
    dialog.append(titleEl, bodyEl, foot);
    document.body.appendChild(dialog);

    cancelBtn.addEventListener('click', function () { settle(false); });
    goBtn.addEventListener('click', function () { settle(true); });
    /* 任何關閉途徑都當成取消：Esc 走 cancel→close，別的程式呼叫 close() 也走這裡。
       少了這條，Esc 之後那個 Promise 永遠不會 resolve，呼叫端會卡住。 */
    dialog.addEventListener('close', function () { settle(false); });
    /* 掛在 document 的捕獲階段，不是掛在 dialog 上：
       WebKit 的 Tab 預設不會停在按鈕上（macOS 的鍵盤存取語意），焦點一旦掉到 body，
       掛在 dialog 上的 keydown 就再也收不到，鎖等於沒鎖。實測：Chromium 過、WebKit 漏。 */
    document.addEventListener('keydown', onKeydown, true);
  }

  /* 焦點鎖在對話框內。<dialog>.showModal() 本身就會把外面設成 inert，
     但兩個引擎的 Tab 行為不一樣，所以這裡**完全接管** Tab：不交給瀏覽器決定下一個是誰。 */
  function buttons() {
    return [cancelBtn, goBtn].filter(function (b) { return b && !b.disabled; });
  }
  function onKeydown(e) {
    if (!pending) return;                    // 沒有進行中的確認就什麼都不管
    if (e.key === 'Tab') {
      var list = buttons();
      if (!list.length) return;
      e.preventDefault();
      var here = list.indexOf(document.activeElement);
      var next = here < 0
        ? (e.shiftKey ? list.length - 1 : 0)               // 焦點在外面：拉回來
        : (here + (e.shiftKey ? -1 : 1) + list.length) % list.length;
      list[next].focus();
      return;
    }
    /* Enter 確認，跟原本 confirm() 的鍵盤語意一致（Enter=OK、Esc=Cancel）。
       焦點在「取消」上時交給按鈕自己處理，不然 Enter 會變成「不管 focus 在哪都確認」。 */
    if (e.key === 'Enter' && e.target !== cancelBtn) {
      e.preventDefault();
      settle(true);
    }
  }

  function settle(result) {
    if (!pending) return;
    var resolve = pending;
    pending = null;                       // 先清掉：close() 會再觸發一次 close 事件
    if (dialog.open) dialog.close();
    var back = opener;
    opener = null;
    if (back && back.isConnected && typeof back.focus === 'function') {
      try { back.focus(); } catch (e) { /* 元素被換掉了就算了，不能因此吞掉 resolve */ }
    }
    resolve(result);
  }

  /* opts: {title, body, confirmLabel, cancelLabel, danger}
     body 會用 textContent 放（含 session 名稱等外部字串），換行靠 white-space:pre-wrap。 */
  function ask(opts) {
    opts = opts || {};
    build();
    if (pending) settle(false);           // 同時只允許一個；前一個當成取消
    /* activeElement 只在它真的是個可聚焦控制項時才算數。WebKit 點按鈕不給焦點，
       這時 activeElement 會是 <body>，或（開在另一個 modal 之上時）那個 <dialog> 本身——
       兩個都不是「觸發的按鈕」，要改用 lastTrigger。 */
    var active = document.activeElement;
    opener = (active && typeof active.matches === 'function' && active.matches(FOCUSABLE))
      ? active : lastTrigger;
    titleEl.textContent = opts.title || '確認';
    bodyEl.textContent = String(opts.body == null ? '' : opts.body);
    goBtn.textContent = opts.confirmLabel || '確定';
    cancelBtn.textContent = opts.cancelLabel || '取消';
    goBtn.className = 'pc-go' + (opts.danger ? ' danger' : '');
    dialog.dataset.danger = opts.danger ? '1' : '';
    return new Promise(function (resolve) {
      pending = resolve;
      dialog.showModal();
      goBtn.focus();
    });
  }

  global.PanelConfirm = {ask: ask};
})(window);
