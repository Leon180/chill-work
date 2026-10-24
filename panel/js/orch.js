/* 右欄第一格常駐哪一支 orchestrator（後端 `GET /api/orch/primary`，見 panel_orch.py）。
 *
 * ## 這個檔案 2026-09-16 砍掉了什麼、為什麼還在
 *
 * 在那之前它畫的是**右欄頂部一整塊 orchestrator 專屬面板**：每一支的狀態卡片、
 * transcript 有沒有在長、能做不能做哪些動作、跟牠說話、在右欄開終端。
 * 右欄第一格從 `b4a20de` 起**預設就是 orchestrator 的嵌入式終端**，那塊卡片講的是
 * 終端裡看得到的同一件事，所以整塊移除（原委見 `ORCH-ENTRY.md` 開頭的移除註記）。
 *
 * **但這個檔案不能整支刪掉。** 右欄第一格的 id 是從這裡來的：
 * 伺服器挑人（`panel_orch.pick_primary`：登記檔最後一支還活著的）→ 這裡拿到 →
 * `onPrimary` → `panel.html` → `right-term.setOrchestrator()` → 那一格才建得出來。
 * 刪掉它等於刪掉預設終端的來源。
 *
 * 所以現在只剩兩件事：
 *   1. 問伺服器誰是 primary，變了就通知一次（`onPrimary`）。
 *   2. **沒有終端時**（`sayEl` 有給＝遠端層或 `PANEL_TERMINAL=0`）畫一個說話框。
 *      有終端的時候不畫——終端裡直接打字就是了。
 *   3. 頂列一格（`whoEl`）：**現任是哪一支、活著嗎**（伺服器的 `current`／`presence`）。
 *      2026-09-21 Leon 兩次在面板上找不到 orchestrator、得開口問別的 session。
 *      它跟右欄那一格終端分開：現任這一輪做完（done）時右欄不自動連，但頂列照樣講得出是誰。
 *      （2026-09-22）**點它＝同意叫醒**：done 時右欄第一格切到現任並 attach（網址帶 wake=1，
 *      term.py 只對 done 放行，stopped 照舊 410）。活著時點它只切過去；讀不到狀態時不可點，title 講原因。
 *   3. **不管有沒有終端**都把未讀 inbox 數畫到頂列（`badgeEl`），只在 pending > 0 時出現。
 *      它原本只畫在說話框裡，於是有終端時跟著消失——2026-09-20 orchestrator 累積 3 則未讀
 *      而不自知，是 Leon 開口問才發現的。
 *
 * 4. （2026-10-24）**桌面 app 的 orchestrator**（伺服器回 `kind: "interactive"`）：沒有終端可開
 *    （`primary` 是 null），頂列講名稱與 busy／idle，點了用 `app_link`（`claude://claude.ai/epitaxy/…`）開 Claude app；
 *    說話框照樣能送（送到 `current`，信在它下一輪結束時遞送）。
 *
 * 內容全部用 textContent 組，不用 innerHTML：登記檔的註解與 session 名稱都是任意文字，
 * 而這一頁的 origin 就是被 XSS 之後最值錢的那個。
 */
(function (global) {
  'use strict';

  var TOKEN = '', OPTS = {}, TIMER = null, PRIMARY = undefined, LAST = null, SAY = null, WHO = null, BADGE = null;
  var WOKEN = null;           // 人點頂列叫醒的那一支（見 onWhoClick／keptPrimary）
  var POLL_MS = 30000;        // 只為了交接（登記檔加一行）而輪詢，不是為了畫狀態

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  /* 訊息還在等牠讀（panel_inbox.py）。只有計數與秒數，不回內容與路徑。 */
  function inboxText(b) {
    var n = b && b.known ? Number(b.pending) : 0;
    if (!(Number.isFinite(n) && n > 0)) return '';
    var m = Math.round((Number(b.oldest_age_s) || 0) / 60);
    return '📨 ' + Math.floor(n) + ' 則訊息等牠讀（已等 ' + (m < 1 ? '不到 1 分' : m + ' 分') + '）';
  }

  /* 桌面 app 的 orchestrator：伺服器給的連結只接受固定前綴（這一頁的 origin 最值錢，不跟著任意 scheme 走）。 */
  var APP_LINK_RE = /^claude:\/\/claude\.ai\/epitaxy\/local_[0-9a-f-]{36}$/;
  function isInteractive(data) { return !!data && data.kind === 'interactive'; }
  function appLink(data) { return isInteractive(data) && APP_LINK_RE.test(String(data.app_link || '')) ? data.app_link : ''; }
  /* 說話的對象：bg 是右欄常駐那支；桌面 app 的是現任（它沒有終端，primary 永遠是 null）。 */
  function tellTarget(data) {
    if (!data) return '';
    if (isInteractive(data)) return data.presence === 'alive' || data.presence === 'unknown' ? (data.current || '') : '';
    return data.primary || '';
  }

  /* 沒有終端時的說話框。**這是那塊 UI 移除後唯一留下來的功能**，理由見 panel.py
     `/api/orch/tell` 上方的註解：`POST /api/tell` 對 orchestrator 是硬擋的，
     所以沒有終端的面板一旦連這條也拿掉，就完全沒有通道可以對 orchestrator 說話。 */
  function buildSay(box) {
    var who = el('div', 'muted', 'orchestrator：讀取中');
    var ta = el('textarea');
    ta.rows = 2;
    ta.placeholder = '例如：先把 panel-orch-entry 那支的報告看完再派新的。';
    ta.setAttribute('aria-label', '要對 orchestrator 說的話');
    var send = el('button', null, '送進它的 inbox');
    var out = el('div', 'muted', '');
    out.setAttribute('role', 'status');
    var pend = el('div', 'muted orch-inbox');
    pend.setAttribute('role', 'status');
    box.append(el('p', 'muted', '訊息寫進它的 inbox（bg：~/.claude/jobs/<id>/inbox；桌面 app：~/.claude/chill-inbox/<id>/），'
      + 'Stop hook 會在「結束目前這一輪」時遞給它。不會叫醒它、不會開任何行程。'), who, ta, send, out, pend);
    send.addEventListener('click', function () { tell(ta, send, out); });
    return {who: who, ta: ta, send: send, out: out, pend: pend};
  }

  function renderSay(data) {
    if (!SAY) return;
    var target = tellTarget(data), ok = !!target;
    SAY.who.textContent = ok
      ? 'orchestrator：' + (data.label || target) + (data.state ? ' · ' + data.state : '')
      : 'orchestrator：' + (data.why || data.error || '登記檔裡沒有可以說話的');
    SAY.ta.disabled = !ok;
    SAY.send.disabled = !ok;
    SAY.pend.textContent = inboxText(data.inbox);
    SAY.pend.hidden = !SAY.pend.textContent;
  }

  /* presence（panel_orch.presence）→ 頂列那一格的記號與字。agents 的 state 只在活著時細分。 */
  var PRESENCE_TEXT = {idle: ['○', '這一輪做完了'], unknown: ['?', '讀不到狀態']};
  var STATE_TEXT = {working: '工作中', running: '工作中', blocked: '在等你回覆',
    busy: '工作中（桌面 app）', idle: '閒置（桌面 app；信在它下一輪結束時遞送）'};

  function whoParts(data) {
    if (!data.current) return ['–', data.why || data.error || '登記檔裡沒有 orchestrator'];
    if (data.presence === 'alive') return ['●', STATE_TEXT[data.state] || data.state || '活著'];
    return PRESENCE_TEXT[data.presence] || ['?', '讀不到狀態'];
  }

  /* 頂列那一格點了會做什麼（2026-09-22）。回 {act, why}：
       act = 'reveal'（活著：切到右欄那一格）｜'wake'（這一輪做完：attach＝叫醒它）｜'open'（沒有終端：只展開右欄）｜''（不可點）
     不可點的情況 title 要講原因，不能再寫做不到的事。 */
  function whoAction(data) {
    if (!data || !data.current) return {act: '', why: '登記檔裡沒有現任 orchestrator'};
    if (isInteractive(data)) {
      return appLink(data) && data.presence === 'alive'
        ? {act: 'app', why: '點一下在 Claude app 開啟它（桌面 app 的 session，面板不開終端）'}
        : {act: '', why: '桌面 app 的 session：面板不開終端；到 Claude app 裡找它'};
    }
    if (data.attachable !== true) return {act: '', why: '登記檔那一行不是 8 碼 id，面板不准 attach 它'};
    if (data.presence !== 'alive' && data.presence !== 'idle') {
      return {act: '', why: '讀不到它的狀態，不確定能不能 attach；到終端機 claude attach ' + data.current};
    }
    if (SAY) return {act: 'open', why: '點一下展開右欄（這裡沒有嵌入式終端，只能送訊息進它的 inbox）'};
    return data.presence === 'alive'
      ? {act: 'reveal', why: '點一下切到右欄它的終端'}
      : {act: 'wake', why: '這一輪做完了；點一下在右欄 attach 它（會叫醒它）'};
  }

  function renderWho(data) {
    if (!WHO) return;
    var parts = whoParts(data), how = whoAction(data);
    WHO.textContent = parts[0] + ' orchestrator' + (data.current ? ' ' + data.current : '') + ' · ' + parts[1];
    WHO.title = (data.current ? 'orchestrator ' + data.current + '（' + (data.label || data.current) + '）· ' : '')
      + how.why;
    WHO.dataset.presence = data.current ? (data.presence || 'unknown') : 'none';
    WHO.dataset.act = how.act;
    WHO.setAttribute('aria-disabled', String(!how.act));
    WHO.hidden = false;
  }

  function onWhoClick() {
    var how = whoAction(LAST);
    if (how.act === 'app') { global.location.assign(appLink(LAST)); return; }
    if (!how.act || !OPTS.onWho) return;       // 不可點：原因在 title，點了什麼都不做
    var target = {id: LAST.current, label: LAST.label || LAST.current, wake: how.act === 'wake'};
    // 人明確叫醒的那一支：之後伺服器照舊回 primary=null（每做完一輪就 done），但**不因此把那一格淘汰掉**
    // ——淘汰會切斷人剛接上的連線。只保留分頁；斷線後的自動重連不帶「同意」，會被 410 擋（js/term.js）。
    if (target.wake) WOKEN = target.id;
    OPTS.onWho(target);
    if (target.wake) render(LAST);
  }

  /* 頂列的未讀數。空字串就藏起來：零不佔畫面。只用計數與秒數（inboxText），不碰內容。 */
  function renderBadge(data) {
    if (!BADGE) return;
    var text = inboxText(data.inbox);
    BADGE.textContent = text;        // 緊貼在頂列「orchestrator <id>」那一格後面，不再重複寫 orchestrator
    BADGE.hidden = !text;
  }

  async function tell(ta, send, out) {
    var text = ta.value.trim();
    if (!text) { out.textContent = '訊息是空的'; return; }
    var target = tellTarget(LAST);
    if (!target) { out.textContent = '現在沒有可以說話的 orchestrator'; return; }
    send.disabled = true;
    out.textContent = '送出中…';
    try {
      var r = await fetch('/api/orch/tell', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
        body: JSON.stringify({id: target, text: text})});
      var j = await r.json();
      out.textContent = (j.ok ? '✅ ' : '⚠️ ') + (j.message || j.error || ('HTTP ' + r.status));
      if (j.ok) { ta.value = ''; refresh(); }     // 下一輪就顯示「📨 等牠讀」
    } catch (e) {
      out.textContent = '⚠️ 連不上面板後端：' + (e.message || e);
    } finally {
      send.disabled = false;
    }
  }

  /* 常駐誰由**伺服器**挑。前端各自挑一次的話，兩邊的挑法會漂移
     （2026-09-14 實測過一次：前端挑「第一支語法合法的」，常駐到一支 09-12 就被 kill 的）。 */
  function render(data) {
    LAST = data;
    renderSay(data);
    renderWho(data);
    renderBadge(data);
    var keep = keptPrimary(data);
    var key = keep || ('none:' + (data.why || data.error || ''));
    if (PRIMARY === key) return;
    PRIMARY = key;
    if (!OPTS.onPrimary) return;
    OPTS.onPrimary(keep ? {id: keep, label: data.label || keep} : null, data.why || data.error || '', data);
  }

  /* 右欄第一格要留誰：伺服器的 primary；沒有時，**人點頂列叫醒過、而且仍是現任且只是做完一輪**的那一支。
     現任換人或確定消失（gone）就忘掉，照伺服器的走。 */
  function keptPrimary(data) {
    if (data.primary) return data.primary;
    if (WOKEN && data.current === WOKEN && data.presence === 'idle') return WOKEN;
    WOKEN = null;
    return null;
  }

  async function refresh() {
    try {
      var r = await fetch('/api/orch/primary');
      if (!r.ok) throw new Error('HTTP ' + r.status
        + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : ''));
      render(await r.json());
    } catch (e) {
      /* **讀不到不等於沒有 orchestrator。** 這裡刻意不呼叫 onPrimary(null)：
         那會把一格正在用的終端淘汰掉，而理由只是面板後端有一輪沒回話。 */
      var why = '讀不到 orchestrator：' + (e.message || e);
      if (SAY && !(LAST && LAST.primary)) SAY.who.textContent = why;
      if (WHO && !LAST) {                 // 讀過一次就留著上一次的答案；從沒讀到才講讀不到
        WHO.textContent = '? orchestrator · ' + why;
        WHO.dataset.presence = 'unknown';
        WHO.dataset.act = '';
        WHO.setAttribute('aria-disabled', 'true');
        WHO.title = why;
        WHO.hidden = false;
      }
      if (PRIMARY === undefined && OPTS.onPrimary) { PRIMARY = 'err'; OPTS.onPrimary(null, why); }
    } finally {
      clearTimeout(TIMER);
      TIMER = setTimeout(refresh, POLL_MS);
    }
  }

  /* opts: {token, onPrimary(it|null, why, data), sayEl, whoEl, onWho({id, label, wake}), badgeEl}
     （sayEl 只在沒有終端時給；badgeEl 一律給；onWho 只在頂列那一格可點時被叫，wake=true＝人同意叫醒） */
  function init(opts) {
    TOKEN = opts.token;
    OPTS = opts;
    SAY = opts.sayEl ? buildSay(opts.sayEl) : null;
    WHO = opts.whoEl || null;
    if (WHO) WHO.addEventListener('click', onWhoClick);
    BADGE = opts.badgeEl || null;
    refresh();
  }

  global.PanelOrch = {init: init};
})(window);
