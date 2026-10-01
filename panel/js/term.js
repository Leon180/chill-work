/* 嵌入式終端頁的膠水：xterm.js ↔ term.py。協定邏輯在 term-proto.js。
 *
 * **這一頁預設不自動連線。** 面板 origin 若被 XSS，攻擊者最多能替你「打開」或「嵌入」這一頁；
 * 要真的開出 `claude attach` 行程，還是得你在這一頁按「連線」。
 * 唯一的例外是面板右欄常駐的 orchestrator：**伺服器**判定「被面板嵌進 iframe 且 id 在登記檔」時
 * 才把 `term-autoconnect` 寫成 1（term.py `_page`），網址上帶什麼都改不了這一格。
 *
 * 嵌在面板裡時多兩件事（TERMINAL.md §2.6）：
 *   1. 「連線」要先把游標停在按鈕上 1 秒（或用 Tab 走到它、停 1 秒）才生效——
 *      父頁被 XSS 時可以把這個 iframe 疊在誘餌底下騙你點，停留時間讓「一次性誘點」失效。
 *      被程式 focus 到按鈕上（父頁叫 iframe.focus()）**不算**。
 *   2. 父頁切換右欄時會把焦點交進來（iframe.focus()）；這一頁收到 window focus 時把焦點給 xterm，
 *      但**只在已經連線時**——沒連線時不替你把焦點放到「連線」鈕上，免得你在面板上打字時按到 Enter。
 *
 * **自動重連（2026-09-14 第二輪，只給伺服器准了自動連線的那一格＝右欄常駐的 orchestrator）**：
 * 斷線後退避重試 1、2、5、10、30 秒（之後每 30 秒）。停止重連的情況：
 *   - 伺服器回 410（session 確定已結束，term.py 問過 panel_orch.liveness）→ 照原話顯示
 *     （done＝這一輪做完：人點頂列那一格、或在這一頁按「連線」時帶 wake，term.py 才准叫醒；重連不帶）
 *   - 你自己按「中斷」、或被別的分頁接管、或 409（別的分頁開著）、或 403（不在放行清單）
 * 伺服器重啟過（token 換了，POST 回 403 bad token）→ 重新載入這一頁拿新 token；
 * 新的一頁准不准自動連線照樣由伺服器決定，這裡沒有自己留一份「我是 orchestrator」。
 */
(function () {
  'use strict';
  var P = window.TermProto;
  function meta(name) { var el = document.querySelector('meta[name="' + name + '"]'); return el ? el.content : ''; }
  var TOKEN = meta('term-token'), SID = meta('term-sid'), IDLE_S = Number(meta('term-idle')) || 600;
  // 伺服器寫的；但「是不是在 iframe 裡」瀏覽器自己也知道，兩個取或（只會讓防誤點更常開，不會更少）。
  var EMBED = meta('term-embed') === '1' || window.top !== window.self;
  var AUTO = meta('term-autoconnect') === '1';
  // 第一次打開的一次性自動連線（2026-09-15 Leon 追加）：伺服器判定 worker 此刻行程在跑（或按「＋ Terminal」開的 shell）
  // 才是 1。只在頁面載入時連一次；中斷／逾時／行程結束後要人按「連線」（停留 1 秒只留在按鈕這條路）。
  var ONCE = meta('term-autoconnect-once') === '1';
  var KIND = meta('term-kind') === 'shell' ? 'shell' : 'attach';
  var ROLE = meta('term-role'), PENDING = meta('term-pending');
  // 同意叫醒一支這一輪做完（done）的 orchestrator（2026-09-22）。只有兩種情況帶上：
  //   - 伺服器寫了 term-wake=1（人在面板頂列點了它）→ **只有這一頁第一次連線**帶，之後的自動重連不帶；
  //   - 人在這一頁按「連線」（停 1 秒的防誤點照舊）。
  // 自動重連一律不帶——右欄不能自己把它叫醒（panel_orch.ENDED_STATES）。准不准由 term.py 判定。
  var wakeOnce = meta('term-wake') === '1' && ROLE === 'orchestrator';
  var ARM_MS = 1000;
  var RETRY_S = [1, 2, 5, 10, 30];          // 最後一格是上限：之後每 30 秒一次
  var $ = function (id) { return document.getElementById(id); };
  var tid = null, term = null, fit = null, queue = null, lastKey = 0, timer = null;
  var armedAt = {connect: 0, takeover: 0}, lastTab = 0;
  var resident = false, userClosed = false, retryN = 0, retryTimer = null;

  function status(text, kind) {
    var el = $('status');
    el.textContent = text;
    el.className = 'pill ' + (kind || '');
  }

  function api(path, body, opts) {
    return fetch('/api/term/' + path, Object.assign({
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Term-Token': TOKEN},
      body: JSON.stringify(body)
    }, opts || {}));
  }

  async function json(res) {
    try { return await res.json(); } catch (e) { return {ok: false, message: 'HTTP ' + res.status}; }
  }

  function refit() {
    // 右欄切走時 iframe 是 display:none，量到 0 寬會把終端算成 1 欄；等看得見再量。
    if (!fit || $('term').clientWidth === 0) return;
    try { fit.fit(); } catch (e) { /* 尚未顯示 */ }
  }

  function ensureTerm() {
    if (term) return;
    term = new window.Terminal({
      cursorBlink: true, fontSize: termFontSize(), scrollback: 0, allowProposedApi: false,
      fontFamily: '"SF Mono", Menlo, Consolas, monospace',
      theme: {background: '#171917', foreground: '#f4f5f0', cursor: '#d4f547',
              selectionBackground: '#d4f54755'}
    });
    fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open($('term'));
    refit();
    term.onData(function (d) { lastKey = Date.now(); if (queue) queue.push(d); });
    var t = null;
    term.onResize(function (sz) {
      clearTimeout(t);
      t = setTimeout(function () { if (tid) api('resize', {tid: tid, cols: sz.cols, rows: sz.rows}); }, 120);
    });
    window.addEventListener('resize', refit);
  }

  /* 斷線後要不要再試。只有伺服器准了自動連線的那一格會走到這裡（AUTO）。 */
  function scheduleRetry(reason) {
    clearTimeout(retryTimer);
    var s = RETRY_S[Math.min(retryN, RETRY_S.length - 1)];
    retryN += 1;
    $('connect').disabled = false;
    status('重連中：' + reason + '（' + s + ' 秒後第 ' + retryN + ' 次）', 'warn');
    retryTimer = setTimeout(function () { connect(false, true); }, s * 1000);
  }
  function stopRetry(text) {
    clearTimeout(retryTimer);
    retryTimer = null;
    retryN = 0;
    $('connect').disabled = false;
    status(text, 'bad');
  }

  /* 嵌入我的那個 origin（document.referrer 就是面板 origin，iframe 帶 strict-origin）。
     送訊息拿它當目標、收訊息拿它當比對值——兩個方向用**同一份**判斷，不會一邊嚴一邊鬆。 */
  function parentOrigin() {
    try { return document.referrer ? new URL(document.referrer).origin : ''; } catch (e) { return ''; }
  }
  function tellParent(msg) {
    var origin = parentOrigin();
    if (window.parent === window || !origin || !SID) return;
    window.parent.postMessage(msg, origin);
  }

  /* ── 字級倍率（面板 → 這一頁，ADR-0019）────────────────────────────
   * 面板頂列切字級時 js/right-term.js 送 {type:'panel-font-scale', scale}。收下之前**兩道各自獨立的檢查**：
   *
   *   1. 來源：必須是嵌入我的那個 origin，而且真的是我的父視窗（e.source）。
   *      少了這一道，任何開得起 window 的頁面（含被誘導開啟的第三方頁）都發得出這個訊息。
   *   2. 白名單：倍率必須正好是那四個值之一，其餘**整個訊息丟掉**（不夾值——
   *      夾值會把 1e9 變成 1.3，看起來像成功，但掩蓋掉「有人在亂送」這件事）。
   *
   * 第 2 道不是第 1 道的備份。面板同源的**任何** script 都發得出這個訊息，
   * 所以「來源是面板」不等於「內容可信」；而 fontSize 吃到 0 或 1e9，
   * fit 會算出荒謬的 cols/rows 再送進 /api/term/resize，那是真的會打到 PTY 的。
   *
   * 白名單跟面板那邊是同一組數字（js/prefs.js 的 SCALES）。這一頁在**另一個 origin**，
   * 載不到面板的 /js/prefs.js（term.py 的路徑白名單只有 term.js 與 term-proto.js，
   * 而且跨 origin 共用一份檔案等於讓面板決定終端頁載什麼），所以這裡自己留一份。
   */
  var FONT_SCALES = [0.9, 1, 1.15, 1.3];
  /* 只收解析過的兩種值。面板的第三態「跟隨系統」在**面板那邊**就解析完了——
     這一頁自己再讀一次 prefers-color-scheme 的話，使用者手動選淺色而系統是深色時，
     右欄會變成深的而其餘是淺的，而且看不出是誰決定的。 */
  var SCHEMES = ['light', 'dark'];
  var fontScale = 1;

  function termFontSize() { return Math.round(13 * fontScale); }

  function applyFontScale(scale) {
    fontScale = scale;
    document.documentElement.style.setProperty('--ui-zoom', String(scale));
    if (!term) return;                         // 還沒連線：ensureTerm() 建的時候會用到 fontScale
    term.options.fontSize = termFontSize();
    refit();                                   // fit → term.onResize → /api/term/resize（新的 cols/rows）
  }

  window.addEventListener('message', function (e) {
    var origin = parentOrigin();
    if (!origin || e.origin !== origin || e.source !== window.parent) return;
    var d = e.data;
    if (!d || d.type !== 'panel-font-scale') return;
    if (FONT_SCALES.indexOf(d.scale) < 0) return;
    applyFontScale(d.scale);
  });

  window.addEventListener('message', function (e) {
    var origin = parentOrigin();
    if (!origin || e.origin !== origin || e.source !== window.parent) return;
    var d = e.data;
    if (!d || d.type !== 'panel-color-scheme') return;
    if (SCHEMES.indexOf(d.scheme) < 0) return;          // 白名單，其餘整個訊息丟掉
    document.documentElement.dataset.colorScheme = d.scheme;
    document.documentElement.style.colorScheme = d.scheme;
  });
  function askParentToReload() { tellParent({type: 'term-reload', id: SID}); }

  /* open 失敗時怎麼辦：安排重試、請父頁重載、或停止。 */
  function onOpenFailed(res, r, auto) {
    var msg = r.message || ('HTTP ' + (res ? res.status : '（連不上）'));
    if (res && res.status === 410) { stopRetry('已斷開，不再重連：' + msg); return; }
    if (/另一個分頁/.test(msg)) { stopRetry(msg); $('takeover').hidden = false; return; }
    if (AUTO && auto && res && res.status === 403 && msg === 'bad token') {
      // 終端伺服器重啟過：這一頁的 token 失效，要重新載入這一頁拿新的（准不准自動連線仍由伺服器決定）。
      // **不能自己 location.reload()**：這一頁的 Referrer-Policy 是 no-referrer，自己發起的導覽不帶 Referer，
      // 被 term.py `_embedder_ok` 當成「不是面板嵌的」擋下（2026-09-14 Chromium 實測：referer null → 403）。
      // 所以請父頁（面板右欄）重設 src——父頁發起的導覽才帶面板 origin 的 Referer。
      // 訊息只有 id、只送給嵌入我的那個 origin（document.referrer 就是面板 origin，iframe 帶 strict-origin）。
      askParentToReload();
      scheduleRetry('終端伺服器重啟過，請面板重新載入這一格');
      return;
    }
    if (AUTO && auto && !userClosed && (!res || res.status === 429 || res.status >= 500)) {
      scheduleRetry(msg);
      return;
    }
    stopRetry(msg);
  }

  async function connect(takeover, auto) {
    if (KIND === 'attach' && !SID) { status('網址缺 session id', 'bad'); return; }
    clearTimeout(retryTimer);
    if (!auto) { userClosed = false; retryN = 0; }
    ensureTerm();
    $('connect').disabled = true;
    $('takeover').hidden = true;
    status('連線中…', '');
    var res = null, r;
    var wake = ROLE === 'orchestrator' && (!auto || wakeOnce);
    wakeOnce = false;
    try {
      // shell 只送尺寸：伺服器對其他任何欄位回 400（term.py 7c）
      res = KIND === 'shell' ? await api('shell', {cols: term.cols, rows: term.rows})
        : await api('open', {id: SID, cols: term.cols, rows: term.rows, takeover: !!takeover, wake: wake});
      r = await json(res);
    } catch (e) {
      r = {ok: false, message: '連不上終端伺服器'};
    }
    if (!r.ok) { onOpenFailed(res, r, auto); return; }
    retryN = 0;
    resident = !!r.resident;
    tid = r.tid;
    lastKey = Date.now();
    queue = P.createInputQueue(function (seq, text) {
      return api('input', {tid: tid, seq: seq, data: text}).then(json);
    }, function (msg) { status('輸入中斷：' + msg + '（請重新連線）', 'bad'); });
    // 一次性自動連線沒有人按，所以明講連到了誰；「中斷」一鍵就在旁邊
    status(ONCE && auto ? '已自動連線到 ' + (KIND === 'shell' ? 'Terminal' : SID) : '已連線', 'ok');
    $('close').disabled = false;
    // 面板載入時自動連的那一條不搶焦點：你可能正在面板上打字。
    // 第一次打開自動連的：面板已經把焦點交進這一格（document.hasFocus()）才給 xterm。
    if (!auto || (ONCE && document.hasFocus())) term.focus();
    tick();
    timer = setInterval(tick, 1000);
    stream();
  }

  async function stream() {
    var res;
    try { res = await api('stream', {tid: tid}); } catch (e) { ended('串流連不上'); return; }
    if (!res.ok || !res.body) { ended((await json(res)).message || '串流失敗'); return; }
    var reader = res.body.getReader(), dec = new TextDecoder();
    var feed = P.createSseParser(function (name, data) {
      if (name === 'out') term.write(P.b64ToBytes(data));
      else if (name === 'exit') ended(JSON.parse(data));
    });
    try {
      for (;;) {
        var chunk = await reader.read();
        if (chunk.done) break;
        feed(dec.decode(chunk.value, {stream: true}));
      }
    } catch (e) { /* 連線斷了 */ }
    if (tid) ended('串流中斷');
  }

  function ended(reason) {
    tid = null; queue = null;
    clearInterval(timer);
    $('timer').textContent = '';
    $('connect').disabled = false;
    $('close').disabled = true;
    // 被別的分頁接管、你自己按了中斷：不重連（重連會跟另一個分頁搶，或違背你剛做的事）
    if (AUTO && !userClosed && !/接管|你關閉了終端/.test(reason)) { scheduleRetry(reason); return; }
    status('已斷開：' + reason, 'bad');
  }

  function tick() {
    if (resident) { $('timer').textContent = KIND === 'shell' ? '不套閒置逾時；關分頁就結束' : '常駐：不套閒置逾時'; return; }
    var left = Math.max(0, IDLE_S - Math.floor((Date.now() - lastKey) / 1000));
    $('timer').textContent = '閒置 ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0') + ' 後自動斷開';
  }

  function closeTerm(keepalive) {
    if (!keepalive) { userClosed = true; clearTimeout(retryTimer); }
    if (!tid) return;
    var body = {tid: tid};
    tid = null;
    api('close', body, keepalive ? {keepalive: true} : {});
  }

  /* ── 防誤點（只在嵌入時）────────────────────────────── */
  function armed(id) { return !EMBED || (armedAt[id] > 0 && Date.now() - armedAt[id] >= ARM_MS); }
  function guarded(id, fn) {
    var btn = $(id);
    btn.addEventListener('pointerenter', function () { if (!armedAt[id]) armedAt[id] = Date.now(); });
    btn.addEventListener('pointerleave', function () { armedAt[id] = 0; });
    // 鍵盤使用者：Tab 走到按鈕上也算「停在上面」。程式呼叫的 focus 前面沒有 Tab，不算。
    btn.addEventListener('focus', function () { if (Date.now() - lastTab < 500 && !armedAt[id]) armedAt[id] = Date.now(); });
    btn.addEventListener('blur', function () { if (!btn.matches(':hover')) armedAt[id] = 0; });
    btn.addEventListener('click', function (e) {
      if (!e.isTrusted) return;
      if (!armed(id)) {
        status('防誤點：游標在按鈕上停 1 秒再按（嵌在面板裡才有這一步）', 'bad');
        return;
      }
      fn();
    });
  }
  document.addEventListener('keydown', function (e) { if (e.key === 'Tab') lastTab = Date.now(); }, true);

  if (KIND === 'shell') {
    // 不能直接改 h1 的 textContent 之後再碰 #sid：#sid 就在 h1 裡，會一起被清掉（瀏覽器測試 J6 抓到）
    $('sid').hidden = true;
    document.querySelector('header h1').firstChild.nodeValue = 'Terminal · 登入 shell ';
    document.title = 'Terminal · 登入 shell';
    $('note-box').hidden = true;
    $('note-shell').hidden = false;
  } else {
    $('sid').textContent = SID || '（缺）';
  }
  $('idle-min').textContent = IDLE_S >= 60 ? Math.round(IDLE_S / 60) + ' 分鐘' : IDLE_S + ' 秒';
  $('role').hidden = ROLE !== 'orchestrator';
  if (PENDING) { $('pending').textContent = PENDING; $('pending-wrap').hidden = false; }
  if (EMBED) { document.body.classList.add('embedded'); $('note-box').open = false; $('note-shell').open = false; }
  guarded('connect', function () { connect(false); });
  guarded('takeover', function () { connect(true); });
  $('close').onclick = function () { closeTerm(false); };
  // 右欄切到這一格時，父頁把焦點交進 iframe；已連線就交給 xterm。
  window.addEventListener('focus', function () { if (term && tid) term.focus(); refit(); });
  // 分頁關掉、或父頁把 iframe 拿掉（右欄淘汰最久沒用的 worker）就收行程。
  // 不靠這一條也會收（伺服器的寬限期），這條只是讓它更快。
  window.addEventListener('pagehide', function () { closeTerm(true); });
  // 常駐的 orchestrator（會重連）只給 attach；一次性的（worker、shell）只在載入時連這一次
  if (AUTO && KIND !== 'shell') connect(false, true);
  else if (ONCE) connect(false, true);
})();
