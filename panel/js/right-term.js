/* 右欄常駐終端：連線對象列（分頁）＋每個對象一個 iframe（Leon 2026-09-14 裁示 S2，同日第二輪改成像 VSCode 的分頁）。
 *
 * 規則（改規則前先讀 TERMINAL.md §2.6）：
 *   - orchestrator 常駐第一格，面板載入時請求自動連線（准不准、要不要常駐由 term.py 伺服器端決定）。
 *     常駐誰也是伺服器挑的（panel_orch.primary：登記檔最後一支還活著的），這裡只照做。
 *   - worker 分頁最多 maxWorkersFor(伺服器的 PANEL_TERM_MAX) 支＝上限減掉 orchestrator 那一條。
 *     上限**從伺服器來**（panel.py 寫進頁面的 TERM_MAX，跟 term_pty 擋 429 的是同一個值），這裡不寫死。
 *   - 開新的一支、分頁已滿時關掉**最久沒用到的** worker（usedAt：切到那一格就算用到），
 *     不是最早開的。orchestrator 永遠不淘汰、不給關。
 *   - （2026-09-15）淘汰**跳過等權限的**分頁；全部都在等時不淘汰，分頁列下方問人「關掉並開啟／取消」。
 *     有淘汰就在同一處提示關了哪一格＋「復原」（約 8 秒後消失）。語意見 TAB-EVICT.md。
 *   - （2026-09-15 Leon 追加）分頁**第一次打開**（任何入口開出新的 iframe）時網址請求 autoconnect：
 *     worker 准不准由 term.py 判定「此刻行程在跑」，shell 按了「＋」就連。只有第一次：切回已開著的分頁、
 *     「復原」放回來的分頁都不請求；中斷之後同一格要人在 iframe 裡按「連線」（停 1 秒）。
 *   - （2026-09-15）SHELL 分組：「＋ Terminal」開登入 shell，數量上限另外算（伺服器的 PANEL_SHELL_MAX），
 *     不佔 worker 分頁、不淘汰 worker；滿了就提示。
 *   - （2026-09-15）雙向跳轉：面板呼叫 reveal(id)＝「已有分頁才切、沒有就不動、算用到、不給焦點」；
 *     **人點了分頁**才呼叫 opts.onPick(tab)。程式切換一律不呼叫——這就是任務↔分頁不繞回來的那一道。
 *   - 同時只有一個 iframe 看得見。切換時**明確交接焦點**：先把舊的 blur、藏起來、設 inert
 *     （隱藏的 iframe 不能吃鍵盤），再對新的 iframe 元素 focus()——跨 origin 只能 focus
 *     iframe 元素本身，裡面的頁收到 window focus 後自己交給 xterm（js/term.js）。
 *
 * 規劃（誰留、誰淘汰）是純函式，跟 DOM 分開，tests/right-term.cjs 直接測；
 * 淘汰規則的突變在 tests/right_term_mutants.py。
 */
(function (global) {
  'use strict';

  var ID_RE = /^[0-9a-f]{8}$/;
  var TITLE_MAX = 18;
  var NOTICE_MS = 8000;              // 淘汰提示停留時間；「需要確認」那種不自動消失
  var FOCUSABLE = 'button, [href], input, select, textarea, [tabindex]';

  /* 伺服器的同時終端上限 → worker 分頁數。orchestrator 固定佔一條。
     讀不到合法的上限時退回 1（少開一格的方向；伺服器仍會以 429 擋）。 */
  function maxWorkersFor(maxTerms) {
    var n = Number(maxTerms);
    if (!Number.isInteger(n) || n < 1) return 1;
    return Math.max(1, n - 1);
  }

  function ids(tabs) { return tabs.map(function (t) { return t.id; }); }
  function validTarget(target) { return !!target && typeof target.id === 'string' && ID_RE.test(target.id); }
  function touched(tabs, id, now) {
    return tabs.map(function (t) { return t.id === id ? Object.assign({}, t, {usedAt: now}) : t; });
  }

  /* 切到一支 worker（或已經開著的任何一格）。回 {tabs, evict, active} 或 null（id 不合法）。
     分頁已滿時（2026-09-15 Leon 回報「點權限 chip 會蓋掉舊的」後改）：
       - 只從**不在等權限**的 worker 裡挑最久沒用的淘汰——等權限的那格正是人要去按的。
       - 不在等的不夠淘汰（通常＝全部都在等）→ 不淘汰、不開，回 {needsConfirm: true, candidate}，
         由 DOM 層問人。人確認後以 allowWaiting=true 用**當下的** tabs 重排一次：
         仍優先淘汰不在等的（確認框開著時 state 可能已經變了），不夠才動等權限的。 */
  function planOpen(tabs, target, now, maxWorkers, allowWaiting) {
    if (!validTarget(target)) return null;
    if (tabs.some(function (t) { return t.id === target.id; })) {
      return {tabs: touched(tabs, target.id, now), evict: [], active: target.id};
    }
    var limit = Math.max(1, maxWorkers | 0);
    var workers = tabs.filter(function (t) { return t.kind === 'worker'; })
      .sort(function (a, b) { return a.usedAt - b.usedAt; });
    var need = Math.max(0, workers.length + 1 - limit);
    var free = workers.filter(function (t) { return !t.waiting; });
    var held = workers.filter(function (t) { return !!t.waiting; });
    var pool = allowWaiting ? free.concat(held) : free;
    if (pool.length < need) {
      var would = free.concat(held).slice(0, need);
      return {tabs: tabs, evict: [], active: null, needsConfirm: true, candidate: would[0].id, candidates: ids(would)};
    }
    var evict = ids(pool.slice(0, need));
    var kept = tabs.filter(function (t) { return evict.indexOf(t.id) < 0; });
    var tab = {id: target.id, kind: 'worker', label: target.label || target.id, waiting: !!target.waiting,
               openedAt: now, usedAt: now};
    return {tabs: kept.concat([tab]), evict: evict, active: tab.id};
  }

  /* 復原一次淘汰。undo = {tab: 被淘汰的那格, index: 它原本在 tabs 的位置, opened: 那次新開的 id}。
     語意（TAB-EVICT.md §2）：放回原位置；放得下就保留剛開的那格，放不下才把剛開的那格關掉
     ——也就是「只關必要的」，而分頁滿的時候這正好等於回到點 chip 之前的分頁組合。
     回 {tabs, evict, active}；已經在了、id 不合法、或騰不出位置 → null。 */
  function planUndo(tabs, undo, now, maxWorkers) {
    if (!undo || !validTarget(undo.tab)) return null;
    if (tabs.some(function (t) { return t.id === undo.tab.id; })) return null;
    var limit = Math.max(1, maxWorkers | 0);
    var countWorkers = function (list) { return list.filter(function (t) { return t.kind === 'worker'; }).length; };
    var drop = countWorkers(tabs) + 1 > limit ? [undo.opened] : [];
    var kept = tabs.filter(function (t) { return !(t.kind === 'worker' && drop.indexOf(t.id) >= 0); });
    if (countWorkers(kept) + 1 > limit) return null;
    var at = Math.min(Math.max(0, undo.index | 0), kept.length);
    var back = Object.assign({}, undo.tab, {kind: 'worker', usedAt: now});
    return {tabs: kept.slice(0, at).concat([back], kept.slice(at)), evict: drop, active: back.id};
  }

  /* 切到已開著的一格＝「用到」它。 */
  function planTouch(tabs, id, now) { return touched(tabs, id, now); }

  /* 任務 → 分頁（點待處理橫條、任務列表、舞台上的貓）：**已經有**分頁才切，並算用到；
     沒有就回 null——不開新分頁、不淘汰任何分頁（右欄完全不動）。 */
  function planReveal(tabs, id, now) {
    if (!tabs.some(function (t) { return t.id === id; })) return null;
    return {tabs: touched(tabs, id, now), evict: [], active: id};
  }

  /* 伺服器的 shell 上限（PANEL_SHELL_MAX）→ shell 分頁數。讀不到合法值退回 1。 */
  function maxShellsFor(maxShells) {
    var n = Number(maxShells);
    return Number.isInteger(n) && n >= 1 ? n : 1;
  }

  /* 「＋ Terminal」：開一格 shell。只看 shell 自己的上限，**不動任何 worker**。滿了回 {full: true}。 */
  function planShell(tabs, now, maxShells) {
    var limit = Math.max(1, maxShells | 0);
    var shells = tabs.filter(function (t) { return t.kind === 'shell'; });
    if (shells.length >= limit) return {tabs: tabs, evict: [], active: null, full: true};
    var n = 1 + shells.reduce(function (m, t) { var k = Number(t.id.slice(6)) || 0; return k > m ? k : m; }, 0);
    var tab = {id: 'shell-' + n, kind: 'shell', label: 'Terminal ' + n, waiting: false, openedAt: now, usedAt: now};
    return {tabs: tabs.concat([tab]), evict: [], active: tab.id};
  }

  /* 設定常駐的 orchestrator。換人（交接）時舊的淘汰、worker 保留。
     active 回 null＝不改目前看的那一格。 */
  function planOrchestrator(tabs, target, now) {
    var old = tabs.filter(function (t) { return t.kind === 'orch'; });
    if (!validTarget(target)) {
      return {tabs: tabs.filter(function (t) { return t.kind !== 'orch'; }), evict: ids(old), active: null};
    }
    if (old.length === 1 && old[0].id === target.id) return {tabs: tabs, evict: [], active: null};
    var dup = tabs.filter(function (t) { return t.kind !== 'orch' && t.id === target.id; });
    var rest = tabs.filter(function (t) { return t.kind !== 'orch' && t.id !== target.id; });
    var tab = {id: target.id, kind: 'orch', label: target.label || target.id, waiting: false,
               openedAt: now, usedAt: now};
    return {tabs: [tab].concat(rest), evict: ids(old).concat(ids(dup)), active: null};
  }

  /* 關一格。orchestrator 常駐，不給關（回 null）。 */
  function planClose(tabs, id, active) {
    var tab = tabs.filter(function (t) { return t.id === id; })[0];
    if (!tab || tab.kind === 'orch') return null;
    var kept = tabs.filter(function (t) { return t.id !== id; });
    return {tabs: kept, evict: [id], active: active === id ? (kept[0] ? kept[0].id : null) : active};
  }

  /* 面板每次拿到新的 state：更新分頁上的標題與「⚠ 等權限」。回新的 tabs（沒變就回原本那一個）。 */
  function planMeta(tabs, meta) {
    var changed = false;
    var next = tabs.map(function (t) {
      var m = meta && Object.prototype.hasOwnProperty.call(meta, t.id) ? meta[t.id] : null;
      if (!m) return t;
      var label = m.label || t.label, waiting = t.kind === 'worker' && !!m.waiting;
      if (label === t.label && waiting === !!t.waiting) return t;
      changed = true;
      return Object.assign({}, t, {label: label, waiting: waiting});
    });
    return changed ? next : tabs;
  }

  function shortTitle(label) {
    var s = String(label || '');
    return s.length > TITLE_MAX ? s.slice(0, TITLE_MAX - 1) + '…' : s;
  }

  /* ── DOM ─────────────────────────────────────────────── */
  function create(opts) {
    var tabs = [], active = null, frames = {};
    var maxWorkers = maxWorkersFor(opts.maxTerms), maxShells = maxShellsFor(opts.maxShells);
    var fontScale = null, colorScheme = null;  // null＝面板還沒說過，什麼都不送

    /* 字級倍率 → 這一格終端頁（xterm 的 fontSize，js/term.js 收）。
       **目標 origin 從這個 iframe 自己的 src 算，不是 '*'**：'*' 會在跨 origin 導覽之後
       把訊息送給當下佔著那個 iframe 的任何人。倍率本身無害，但「往哪裡送」的習慣是有害的。
       送不出去（這一格還在載）不補償：load 事件會再送一次。 */
    function post(f, msg) {
      if (!f || !f.src) return;
      var origin;
      try { origin = new URL(f.src, location.href).origin; } catch (e) { return; }
      try { f.contentWindow.postMessage(msg, origin); }
      catch (e) { /* 這一格還沒好 */ }
    }
    /* 目前的外觀（字級＋配色）送給一格終端。面板還沒說過的那一項不送——
       送 null 進去等於逼收訊息那一端去分辨「沒說」與「說了 null」。 */
    function postLook(f) {
      if (fontScale != null) post(f, {type: 'panel-font-scale', scale: fontScale});
      if (colorScheme != null) post(f, {type: 'panel-color-scheme', scheme: colorScheme});
    }
    function broadcast() { Object.keys(frames).forEach(function (id) { postLook(frames[id]); }); }

    function el(tag, cls, text) {
      var n = document.createElement(tag);
      if (cls) n.className = cls;
      if (text != null) n.textContent = text;
      return n;
    }

    /* auto：這一格是第一次打開，請求自動連線（只是請求，term.py 判定）。
       wake：人點了頂列的 orchestrator 那一格＝同意叫醒（只給 orch；准不准叫醒也是 term.py 判定）。 */
    function makeFrame(tab, auto, wake) {
      var f = document.createElement('iframe');
      f.src = tab.kind === 'shell' ? opts.shellUrl(!!auto)
        : opts.termUrl(tab.id, tab.kind === 'orch' || !!auto, tab.kind === 'orch' && !!wake);
      f.title = (tab.kind === 'orch' ? 'orchestrator 終端 ' : tab.kind === 'shell' ? 'Terminal（登入 shell）' : 'worker 終端 ') + tab.id;
      // 伺服器靠 Referer 認「是面板嵌的」（term.py _embedder_ok），所以明寫只送 origin。
      f.setAttribute('referrerpolicy', 'strict-origin');
      // 不給 allow-top-navigation：終端頁不能把面板導走。allow-same-origin 是讓它保有
      // 自己的 origin（否則它的 POST 帶 Origin: null，被 term.py 擋）。
      f.setAttribute('sandbox', 'allow-scripts allow-same-origin');
      f.dataset.rtId = tab.id;
      f.dataset.rtKind = tab.kind;
      // 新開（或被重設 src）的那一格要補送一次目前的倍率，否則它會停在預設的 100%。
      f.addEventListener('load', function () { postLook(f); });
      conceal(f);
      opts.framesEl.append(f);
      return f;
    }

    function conceal(f) {
      if (document.activeElement === f) f.blur();
      f.hidden = true;
      f.inert = true;
      f.setAttribute('inert', '');
      f.setAttribute('aria-hidden', 'true');
    }
    function reveal(f) {
      f.hidden = false;
      f.inert = false;
      f.removeAttribute('inert');
      f.removeAttribute('aria-hidden');
    }

    function tabButton(t) {
      var shell = t.kind === 'shell';
      var box = el('span', 'rt-tab ' + t.kind + (t.waiting ? ' waiting' : ''));
      box.dataset.rtTab = t.id;
      var pick = el('button', 'rt-pick');
      pick.append(el('span', 'rt-mark', t.kind === 'orch' ? '●' : shell ? '$' : (t.waiting ? '⚠' : '')),
                  el('span', 'rt-sid', shell ? '' : t.id), el('span', 'rt-title', shortTitle(t.label)));
      pick.title = (t.kind === 'orch' ? 'orchestrator（常駐） ' + t.id : shell ? '登入 shell' : 'worker ' + t.id)
        + ' · ' + t.label + (t.waiting ? ' · ⚠ 等你核可權限' : '');
      pick.setAttribute('aria-pressed', String(t.id === active));
      pick.addEventListener('click', function () { activate(t.id, true, true); });
      box.append(pick);
      if (t.kind !== 'orch') {
        var x = el('button', 'rt-x', '✕');
        x.setAttribute('aria-label', shell ? '關閉 ' + t.label + '（會結束那個 shell）' : '關閉 ' + t.id + ' 的終端（會中斷那條連線）');
        x.addEventListener('click', function () { close(t.id); });
        box.append(x);
      }
      return box;
    }

    function render() {
      var row = opts.tabsEl, here = document.activeElement;
      var hereTab = here && row.contains(here) ? here.closest('[data-rt-tab]') : null;
      var focused = here && row.contains(here) ? [hereTab ? hereTab.dataset.rtTab : '', here.className] : null;
      row.textContent = '';
      [['orch', 'ORCHESTRATOR'], ['worker', 'WORKER SESSIONS'], ['shell', 'SHELL']].forEach(function (spec) {
        var laneTabs = tabs.filter(function (t) { return t.kind === spec[0]; });
        var withAdd = spec[0] === 'shell' && !!opts.shellUrl;      // SHELL 分組一直在：「＋ Terminal」住這裡
        if (!laneTabs.length && !withAdd) return;
        var lane = el('div', 'rt-lane rt-' + spec[0] + '-lane');
        lane.setAttribute('role', 'group');
        lane.setAttribute('aria-label', spec[1]);
        var label = el('span', 'rt-lane-label', spec[1]);
        var list = el('div', 'rt-lane-tabs');
        laneTabs.forEach(function (t) { list.append(tabButton(t)); });
        if (withAdd) list.append(addShellButton());
        lane.append(label, list);
        row.append(lane);
      });
      if (focused) {                   // 重畫不能把鍵盤使用者的焦點弄丟
        var cls = '.' + focused[1].split(' ')[0];
        var again = focused[0] ? row.querySelector('[data-rt-tab="' + focused[0] + '"] ' + cls) : row.querySelector(cls);
        if (again) again.focus({preventScroll: true});
      }
      var on = active && row.querySelector('[data-rt-tab="' + active + '"]');
      if (on && on.scrollIntoView) on.scrollIntoView({block: 'nearest', inline: 'nearest'});
      if (opts.emptyEl) opts.emptyEl.hidden = tabs.length > 0;
      if (opts.onChange) opts.onChange({tabs: tabs.slice(), active: active});
    }

    function addShellButton() {
      var b = el('button', 'rt-add-shell', '＋ Terminal');
      b.type = 'button';
      b.title = '開一個登入 shell（家目錄；最多 ' + maxShells + ' 個，不佔 worker 分頁）';
      b.addEventListener('click', openShell);
      return b;
    }

    /* fromUser：人點了分頁。**只有這時**通知面板（opts.onPick）；程式切換不通知，任務↔分頁才不會繞回來。 */
    function activate(id, giveFocus, fromUser) {
      if (!frames[id]) return;
      Object.keys(frames).forEach(function (k) { if (k !== id) conceal(frames[k]); });
      reveal(frames[id]);
      active = id;
      tabs = planTouch(tabs, id, Date.now());
      render();
      if (giveFocus) frames[id].focus();
      var tab = tabs.filter(function (t) { return t.id === id; })[0];
      if (fromUser && opts.onPick && tab) opts.onPick(Object.assign({}, tab));
    }

    /* 換一個**新的 iframe 元素**，不是對舊的設 src：WebKit 對既有 iframe 重設 src 時，
       導覽照樣不帶 Referer（2026-09-14 實測 referer null → 403）；新元素走的是第一次載入的路徑，兩引擎都帶。 */
    function replaceFrame(id, auto) {
      var tab = tabs.filter(function (t) { return t.id === id; })[0], old = frames[id];
      if (!tab || !old) return;
      var fresh = makeFrame(tab, auto);
      if (active === id) reveal(fresh);
      conceal(old);
      old.remove();
      frames[id] = fresh;
    }

    /* autoId：這次從入口打開的那一格。**只有這一次新建 iframe 時**才請求自動連線——已經開著的不重建。 */
    function apply(plan, giveFocus, autoId, wakeId) {
      plan.evict.forEach(function (id) {
        var f = frames[id];
        if (!f) return;
        conceal(f);
        f.remove();                    // 拿掉 iframe → 裡面 pagehide → 送 close（js/term.js）
        delete frames[id];
      });
      tabs = plan.tabs;
      tabs.forEach(function (t) { if (!frames[t.id]) frames[t.id] = makeFrame(t, t.id === autoId, t.id === wakeId); });
      var next = plan.active && frames[plan.active] ? plan.active
        : (active && frames[active] ? active : (tabs[0] ? tabs[0].id : null));
      if (next) activate(next, giveFocus && next === plan.active);
      else { active = null; render(); }
    }

    function close(id) {
      var plan = planClose(tabs, id, active);
      if (plan) apply(plan, false);
    }

    function openShell() {
      var plan = planShell(tabs, Date.now(), maxShells);
      if (plan.full) {
        showNotice('info', [el('span', 'rt-n-text', '已開滿 ' + maxShells + ' 個 Terminal，先關掉一個再開')], {});
        return false;
      }
      if (notice && notice.kind === 'confirm') hideNotice();
      apply(plan, true, plan.active);   // 按「＋」就是人的明確動作：第一次打開直接連（term.py 准）
      return true;
    }

    /* ── 分頁列下方的提示（2026-09-15）：淘汰了哪一格＋復原；全部都在等權限時問人 ──
       id（8 碼十六進位）與標題一律經 el() 的 textContent，不用 innerHTML（XSS 稽核慣例）。 */
    var notice = null, noticeTimer = 0, noticeExpired = false, lastTrigger = null;
    var box = opts.noticeEl || null;
    /* WebKit 點按鈕不給焦點（js/confirm.js 同一個理由）：取消後要把焦點還給「按下去的那顆」，只看 activeElement 不夠。 */
    document.addEventListener('pointerdown', function (e) {
      var t = e.target;
      lastTrigger = (t && typeof t.closest === 'function' && t.closest(FOCUSABLE)) || null;
    }, true);

    function hideNotice() {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
      noticeExpired = false;
      notice = null;
      if (!box) return;
      box.hidden = true;
      box.textContent = '';
      box.className = 'rt-notice';
      box.removeAttribute('data-kind');
    }
    function showNotice(kind, parts, extra) {
      hideNotice();
      notice = Object.assign({kind: kind}, extra);
      if (!box) return;
      box.className = 'rt-notice ' + kind;
      box.setAttribute('data-kind', kind);
      parts.forEach(function (p) { box.append(p); });
      box.hidden = false;
      if (kind !== 'confirm') noticeTimer = setTimeout(expireNotice, NOTICE_MS);
    }
    function expireNotice() {
      noticeTimer = 0;
      // 鍵盤使用者正停在「復原」上：不把按鈕從他手上抽走，等焦點離開提示再收
      if (box && box.contains(document.activeElement)) { noticeExpired = true; return; }
      hideNotice();
    }
    function tabParts(t) {
      return [el('span', 'rt-sid', t.id)].concat(t.label && t.label !== t.id ? [el('span', 'rt-title', shortTitle(t.label))] : []);
    }
    function button(cls, text, onClick) {
      var b = el('button', cls, text);
      b.type = 'button';
      b.addEventListener('click', onClick);
      return b;
    }

    function showEvicted(before, plan) {
      var id = plan.evict[0], index = -1;
      before.forEach(function (t, i) { if (t.id === id) index = i; });
      if (index < 0) return;
      var undo = button('rt-undo', '復原', undoEvict);
      undo.setAttribute('aria-label', '復原：把 ' + id + ' 放回原位置（不會自動連線）');
      showNotice('evicted', [el('span', 'rt-n-text', '已關閉最久沒用的分頁')].concat(tabParts(before[index]),
        [el('span', 'rt-n-sep', '·'), undo]), {undo: {tab: before[index], index: index, opened: plan.active}});
    }
    function undoEvict() {
      if (!notice || notice.kind !== 'evicted') return;
      var undo = notice.undo;
      hideNotice();
      var plan = planUndo(tabs, undo, Date.now(), maxWorkers);
      if (plan) { apply(plan, true); return; }
      if (frames[undo.tab.id]) { activate(undo.tab.id, true); return; }
      showNotice('info', [el('span', 'rt-n-text', '復原不了：分頁已滿，而剛開的'), el('span', 'rt-sid', undo.opened),
        el('span', 'rt-n-text', '已經不在了。先關掉一格，再從權限 chip 開'), el('span', 'rt-sid', undo.tab.id)], {});
    }

    function askEvict(target, plan) {
      var here = document.activeElement;
      var opener = here && here !== document.body && !(box && box.contains(here))
        && typeof here.matches === 'function' && here.matches(FOCUSABLE) ? here : lastTrigger;
      var cand = tabs.filter(function (t) { return t.id === plan.candidate; })[0];
      var held = tabs.filter(function (t) { return t.kind === 'worker' && t.waiting; }).length;
      var go = button('rt-go', '關掉並開啟', confirmEvict);
      showNotice('confirm', [el('span', 'rt-n-text', held + ' 個分頁都在等權限。要關掉最久沒用的')].concat(tabParts(cand),
        [el('span', 'rt-n-text', '並開'), el('span', 'rt-sid', target.id), el('span', 'rt-n-text', '嗎？'),
         go, button('rt-cancel', '取消', cancelEvict)]),
        {target: target, opener: opener, openerTermId: opener && opener.dataset ? opener.dataset.termId || '' : ''});
      if (box) go.focus();             // 同 js/confirm.js：焦點到確認鈕，Enter 確認、Esc 取消
    }
    function confirmEvict() {
      if (!notice || notice.kind !== 'confirm') return;
      var target = notice.target;
      hideNotice();
      var before = tabs;             // 確認當下的 tabs：waiting 是 setMeta 最新的那一份，不是問的時候那份
      var plan = planOpen(tabs, target, Date.now(), maxWorkers, true);
      if (!plan) return;
      apply(plan, true, target.id);
      if (plan.evict.length) showEvicted(before, plan);
    }
    function cancelEvict() {
      if (!notice || notice.kind !== 'confirm') return;
      var was = notice;
      hideNotice();
      // chip 每 4 秒重畫（innerHTML），原本那顆可能已經被換掉：用它的 data-term-id 找回新的那顆
      var back = was.opener && was.opener.isConnected ? was.opener
        : (ID_RE.test(was.openerTermId) ? document.querySelector('[data-term-id="' + was.openerTermId + '"]') : null);
      if (back && typeof back.focus === 'function') back.focus();
    }
    if (box) {
      box.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape' || !notice) return;
        e.preventDefault();
        if (notice.kind === 'confirm') cancelEvict();
        else { hideNotice(); if (active && frames[active]) frames[active].focus(); }
      });
      box.addEventListener('focusout', function (e) {
        if (noticeExpired && !box.contains(e.relatedTarget)) hideNotice();
      });
    }

    /* 終端伺服器重啟過（token 換了）時，常駐那格會請我們重設 src（js/term.js askParentToReload）。
       它自己 reload 不帶 Referer、會被 term.py 擋；由父頁導覽才帶面板 origin。
       只認：那一格 iframe 自己送的（e.source）、來自它的 origin、而且是常駐的 orchestrator 那格。
       重設 src 只是重新要一次頁面——准不准自動連線仍由 term.py 決定，所以這個訊息不是授權。 */
    window.addEventListener('message', function (e) {
      var d = e.data;
      if (!d || d.type !== 'term-reload' || typeof d.id !== 'string') return;
      var f = frames[d.id];
      if (!f || e.source !== f.contentWindow || f.dataset.rtKind !== 'orch') return;
      var url = opts.termUrl(d.id, true);
      if (!url || e.origin !== new URL(url).origin) return;
      replaceFrame(d.id, true);
    });

    return {
      setOrchestrator: function (target) { apply(planOrchestrator(tabs, target, Date.now()), false); },
      /* 人點了頂列的 orchestrator 那一格（2026-09-22）。走 setOrchestrator 同一份規劃，差別只有兩個：
         新建的那一格網址帶 wake=1（同意叫醒 done 的那支），以及切過去、給焦點。
         **那一格已經開著就只切過去、不重建**：重建會把一條正在用的連線斷掉重開（可能撞 409）；
         已斷開的那一格，人在裡面按「連線」一樣會帶 wake（js/term.js）。回 false＝id 不合法。 */
      wakeOrchestrator: function (target) {
        if (!validTarget(target)) return false;
        if (!frames[target.id]) apply(planOrchestrator(tabs, target, Date.now()), false, null, target.id);
        activate(target.id, true);
        return true;
      },
      /* 任何入口（權限 chip、詳情抽屜、orchestrator 卡片）。新開的那一格請求自動連線，已開著的只切過去。 */
      switchTo: function (id, label, waiting) {
        var target = {id: id, label: label, waiting: waiting}, before = tabs;
        var plan = planOpen(tabs, target, Date.now(), maxWorkers);
        if (!plan) return false;
        if (plan.needsConfirm) { askEvict(target, plan); return true; }
        if (notice && notice.kind === 'confirm') hideNotice();   // 改點別的＝不回答那一題
        apply(plan, true, id);
        if (plan.evict.length) showEvicted(before, plan);      // 新的淘汰取代舊的提示（復原只回到最近一次）
        return true;
      },
      /* 任務 → 分頁。回 true＝有分頁、已切過去（面板據此展開右欄）。**不給焦點**：焦點留在詳情抽屜。 */
      reveal: function (id) {
        var plan = planReveal(tabs, id, Date.now());
        if (!plan) return false;
        tabs = plan.tabs;
        activate(id, false, false);
        return true;
      },
      openShell: openShell,
      /* 面板頂列切字級（js/prefs.js 已驗過白名單）。這裡**再驗一次**才發：
         發訊息的一端不該把「呼叫我的人一定驗過了」當成前提。回 true＝值合法、已廣播。 */
      setFontScale: function (scale) {
        if (!global.PanelPrefs || global.PanelPrefs.validScale(scale) === null) return false;
        fontScale = Number(scale);
        broadcast();
        return true;
      },
      /* 已經解析成 light|dark 的配色（「跟隨系統」在面板那邊就解析完了）。 */
      setColorScheme: function (scheme) {
        if (scheme !== 'light' && scheme !== 'dark') return false;
        colorScheme = scheme;
        broadcast();
        return true;
      },
      /* 分頁 → 任務之後把焦點還給目前那一格終端（使用者點分頁是要打字）。 */
      focusActive: function () { if (active && frames[active]) frames[active].focus(); },
      setMeta: function (meta) {
        var next = planMeta(tabs, meta);
        if (next !== tabs) { tabs = next; render(); }
      },
      close: close,
      /* 右欄收合時呼叫：焦點不能留在一個看不見的 iframe 裡。 */
      releaseFocus: function () {
        Object.keys(frames).forEach(function (k) { if (document.activeElement === frames[k]) frames[k].blur(); });
      },
      state: function () {
        return {tabs: tabs.slice(), active: active, maxWorkers: maxWorkers, maxShells: maxShells,
                notice: notice ? notice.kind : null};
      }
    };
  }

  global.RightTerm = {create: create, planOpen: planOpen, planUndo: planUndo, planClose: planClose, planTouch: planTouch,
                      planOrchestrator: planOrchestrator, planMeta: planMeta, maxWorkersFor: maxWorkersFor,
                      planReveal: planReveal, planShell: planShell, maxShellsFor: maxShellsFor};
})(window);
