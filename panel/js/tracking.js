/* 任務自動追蹤的前端。
 *
 * **只在面板上提示**：貓身上一個「新動態」小牌子＋一個動態清單。
 * 這支檔案唯一會發的 POST 是 /api/tracking/<enable|disable|interval|read|unread|poll|token|selfcheck|pin|unpin>，
 * 沒有任何一條會送東西給 Claude。
 *
 * 掛到 panel.html 的點只有四個：<script>、狀態列的 #tracking-mount、頂列的 #activity-open、
 * render() 裡的 Tracking.catChip(id)。其餘都在這裡。
 */
(function(){
  'use strict';
  const POLL_MS = 15000;
  let DATA = null, FILTER = null, LOAD_ERR = '', MSG = null, BIND_OPEN = false, PIN_MSG = null, THREADS_OPEN = false;
  /* TAB：對話框開著期間記住，關掉重開回到「未讀」。
     PENDING：剛點「標為已讀」的鍵——原地變淡、不立刻移走（清單在手底下跳會點到下一列），
     切 tab 或下一次輪詢重畫時才清掉。 */
  let TAB = 'unread', DETAIL_READ_OPEN = false;
  /* TASK_FILTER：依單號篩動態（任務進度那一列的「看動態」），跟貓的篩選是 AND；關掉對話框就清 */
  let TASK_FILTER = null;
  const TASK_ID_RE = /^[0-9a-z]{6,12}$/;
  const PENDING = new Set();
  const TABS = ['unread', 'read', 'progress', 'flow'];     // progress：任務進度（js/progress.js）；flow：變更流向（js/change-flow.js）
  const FILTER_NAME_MAX = 24;
  const clip = (s, n) => { const a = Array.from(String(s == null ? '' : s)); return a.length > n ? a.slice(0, n).join('') + '…' : a.join(''); };

  /* 跳脫只有一份實作，在 js/escape.js（這裡本來自己抄了一份）。 */
  const esc = window.PanelEscape.esc;
  /* 連結只放行兩個網域。事件的 link 來自 API 回應——外部資料，不能直接塞進 href。 */
  const safeUrl = u => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(String(u || '')) ? String(u) : '';
  const token = () => (typeof TOKEN !== 'undefined' ? TOKEN : '');
  /* 層級由伺服器依對方 IP 寫進頁面（panel.html 的 LAYER）。讀不到就當遠端：釘選輸入框寧可不畫 */
  const isLocal = () => typeof LAYER !== 'undefined' && LAYER === 'local';
  /* 跟伺服器 tracking_pins.URL_RE 同一條；伺服器會再驗一次，而且還驗 org */
  const PIN_RE = /^https:\/\/github\.com\/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\/(?!\.\.?\/)[A-Za-z0-9._-]{1,100}\/(pull|issues)\/[1-9][0-9]{0,6}\/?(?:#[A-Za-z0-9_-]{1,80})?$/;
  const SOURCE_NAME = {clickup: 'ClickUp', github: 'GitHub', notifications: 'GitHub 通知'};
  const WATCH_STATE = {active: '追蹤中', closing: '收尾中（再抓一輪就停）', stopped: '已停追'};
  /* 目標／動態從哪來。session 綁定的動態已經有「🐾 貓名」按鈕，列表上不重複標 */
  const ORIGIN = {notification: ['GitHub 通知', 'via-notification'], pinned: ['釘選', 'via-pinned'], session: ['session 綁定', 'via-session'],
    progress: ['任務進度', 'via-pinned']};
  const catName = id => (DATA && DATA.bindings && DATA.bindings.cats[id] && DATA.bindings.cats[id].name)
    || (window.__last && (window.__last.cats || []).find(k => k && k.id === id) || {}).name || id;

  const CSS = `
  .trk-toggle{position:relative;width:auto;padding:0 12px;gap:6px;display:inline-flex;align-items:center;height:40px;font-weight:700;font-size:13px}
  .trk-toggle.off{color:var(--subtle)}
  .trk-toggle .trk-count{min-width:20px;padding:0 5px;border:2px solid var(--ink);border-radius:999px;background:var(--accent);color:var(--on-accent);font-size:11px;line-height:16px;text-align:center}
  .trk-toggle .trk-warn{width:9px;height:9px;border-radius:50%;background:var(--danger);border:1px solid var(--ink)}
  .trk-chip{position:absolute;top:-6px;left:-8px;z-index:4;display:inline-flex;align-items:center;gap:2px;padding:0 6px;
    font:800 11px/18px system-ui,sans-serif;color:var(--on-accent);background:var(--accent);border:2px solid var(--ink);
    border-radius:4px;box-shadow:2px 2px 0 var(--ink);cursor:pointer}
  /* 動態與角色詳情使用同一種 overlay 心智模型：疊在工作區第二列，不增加 grid 欄位，
     所以 Focus Space 與 terminal 的位置、寬度都不會因為開面板而改變。維持 show()（非 modal），
     沒被抽屜蓋住的內容仍可操作；顯式蓋掉 <dialog> 的 UA 置中尺寸。
     justify-self:end 讓它仍然貼在工作區最右邊（欄序觀感不變），只是不再佔一格。
     顏色走色票（2026-09-17 併入字級／深色那一輪）：--surface 與 --shadow-soft，
     淺色下 --shadow-soft 就是 #17191720，跟 #detail 抽屜同一個值、方向相反。 */
  #tracking-dialog{position:relative;inset:auto;margin:0;width:min(430px,100%);max-width:100%;height:auto;max-height:none;
    min-width:0;min-height:0;grid-column:1/-1;grid-row:2;justify-self:end;align-self:stretch;z-index:26;
    padding:0;border:0;border-left:2px solid var(--line);border-radius:0;background:var(--surface);color:var(--text);
    box-shadow:-16px 0 48px var(--shadow-soft)}
  #tracking-dialog[open]{display:flex;flex-direction:column}
  body[data-skin="pocket"] #tracking-dialog{border-left-width:1px}
  /* ≤760px：與角色詳情一樣使用全螢幕抽屜，不把舞台或 terminal 往下推。 */
  @media(max-width:760px){
    #tracking-dialog{position:fixed;inset:0;margin:0;width:100%;max-width:none;
      height:calc(var(--vh) * 100);max-height:none;
      border-left:0;box-shadow:none;z-index:40}
  }
  .trk-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}
  .trk-switch[aria-pressed="true"]{background:var(--accent);color:var(--on-accent);box-shadow:3px 3px 0 var(--ink);font-weight:750}
  .trk-src{border:2px solid var(--line);border-radius:4px;padding:10px 12px;margin:10px 0;font-size:12px;line-height:1.6}
  .trk-src b{font-size:13px}
  .trk-src .bad,.trk-note.bad{color:var(--danger)}
  .trk-src pre{white-space:pre-wrap;word-break:break-word;margin:4px 0 0;font:11px/1.5 ui-monospace,monospace;background:var(--notice-danger-bg);border:1px solid var(--danger);padding:6px}
  .trk-note{font-size:12px;color:var(--subtle);margin:6px 0}
  .trk-src .warn,.trk-note.warn{color:var(--warn)}
  .trk-src pre.warn{background:var(--warn-soft);border-color:var(--warn)}
  .trk-tabs.segmented{display:inline-flex;margin:4px 0 0}
  .trk-tabs.segmented button[aria-selected="true"]{background:var(--selected-bg);color:var(--selected-fg)}
  .trk-tabs.segmented button:focus-visible{outline:3px solid var(--accent);outline-offset:-4px}
  .trk-filterbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}
  .trk-filter{display:inline-flex;gap:6px;align-items:center;max-width:100%;border:2px solid var(--ink);background:var(--blue);color:var(--on-blue);padding:2px 3px 2px 8px;border-radius:4px;font-size:12px;font-weight:700}
  .trk-filter-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .trk-filter button{padding:0 7px;border-width:1px;font-size:12px;line-height:18px}
  .trk-ev.pending{opacity:.55;border:1px dashed var(--subtle);box-shadow:none}
  .trk-linkbtn{border:0;background:none;box-shadow:none;padding:0;font:inherit;color:var(--ink);text-decoration:underline;cursor:pointer}
  .trk-detail-read summary{font-size:12px;cursor:pointer;color:var(--subtle);margin:10px 0 4px}
  .trk-list{display:grid;gap:6px;margin:10px 0 0;padding:0;list-style:none}
  .trk-ev .trk-text{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
  .trk-cat{padding:1px 8px;font-size:11px;font-weight:700;border:2px solid var(--ink);border-radius:4px;background:var(--surface);box-shadow:2px 2px 0 var(--ink)}
  .trk-cat:hover{background:var(--accent);color:var(--on-accent)}
  .trk-tag{font-size:10px;font-weight:700;border:1px dashed var(--ink);padding:0 4px;border-radius:3px}
  .trk-via{display:inline-block;font-size:10px;font-weight:700;border:1px solid var(--ink);border-radius:3px;padding:0 4px;margin-right:3px;vertical-align:1px}
  .trk-via.via-intent{background:var(--accent);color:var(--on-accent)}
  .trk-via.via-worktree{background:var(--blue);color:var(--on-blue)}
  .trk-via.via-transcript{background:var(--surface);border-style:dashed}
  #d-tracking .trk-bind{margin:4px 0 8px;padding-left:18px}
  #d-tracking .trk-ev{box-shadow:none}
  .trk-ev{border:1px solid var(--line-soft);border-radius:4px;padding:10px;background:var(--surface);font-size:12px}
  .trk-ev.unread{border:2px solid var(--ink);box-shadow:3px 3px 0 var(--ink)}
  .trk-ev .trk-top{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
  .trk-label{border:1px solid var(--ink);padding:0 5px;font-weight:800;font-size:11px;background:var(--surface)}
  .trk-ev.unread .trk-label{background:var(--accent);color:var(--on-accent)}
  .trk-head{font-weight:750}
  .trk-meta{color:var(--subtle);font-size:11px}
  .trk-text{margin:6px 0 0;white-space:pre-wrap;word-break:break-word;color:var(--text)}
  .trk-acts{display:flex;gap:8px;margin-top:8px;align-items:center;flex-wrap:wrap}
  .trk-acts a{color:var(--ink);font-size:12px}
  .trk-acts button{padding:2px 8px;font-size:11px}
  .trk-bind{font-size:12px;margin:6px 0 10px}
  .trk-bind li{margin:3px 0}
  .trk-empty{color:var(--subtle);font-size:12px;padding:12px 0}
  .trk-token{display:flex;gap:6px;margin:6px 0 2px;flex-wrap:wrap}
  .trk-token input{flex:1;min-width:0;border:2px solid var(--line);border-radius:4px;padding:6px 8px;font:12px ui-monospace,monospace}
  .trk-token button,.trk-src .trk-row button{padding:4px 10px;font-size:12px}
  .trk-hist{margin:4px 0 0}.trk-hist summary{font-size:11px;cursor:pointer;color:var(--subtle)}
  .trk-hist ol{margin:4px 0;padding-left:18px}.trk-hist li{margin:2px 0}
  .trk-via.via-notification{background:var(--tint-violet);color:var(--text)}
  .trk-via.via-pinned{background:var(--tint-green);color:var(--text)}
  .trk-task{font-size:10px;font-weight:700;border:1px solid var(--ink);border-radius:3px;padding:0 5px;background:var(--warn-soft);color:var(--text);box-shadow:none;line-height:16px;text-decoration:none;cursor:pointer}
  .trk-via.via-session{background:var(--blue);color:var(--on-blue)}
  .trk-watch ul{margin:4px 0 8px;padding-left:18px}
  .trk-watch li{margin:4px 0;font-size:12px;word-break:break-word}`;

  function injectStyle(){
    const s = document.createElement('style');
    s.id = 'tracking-style'; s.textContent = CSS;
    document.head.appendChild(s);
  }

  function buildShell(){
    const mount = document.getElementById('tracking-mount');
    if (mount){
      mount.innerHTML = '<button id="trk-open" class="icon-button trk-toggle off" title="任務動態（ClickUp／GitHub）"'
        + ' aria-haspopup="dialog" aria-expanded="false">'
        + '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"'
        + ' stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/>'
        + '<path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg><span id="trk-label">追蹤：關</span></button>';
      document.getElementById('trk-open').onclick = () => open(null);
    }
    const activity = document.getElementById('activity-open');
    if (activity) activity.onclick = () => open(null);
    const d = document.createElement('dialog');
    d.id = 'tracking-dialog';
    d.setAttribute('aria-labelledby', 'trk-title');
    d.innerHTML = '<div class="drawer-head"><h2 id="trk-title">任務動態</h2>'
      + '<button id="trk-close" class="icon-button" title="關閉" aria-label="關閉"><svg class="icon" aria-hidden="true">'
      + '<use href="#icon-x"></use></svg></button></div>'
      + '<div class="drawer-content" id="trk-body"></div>';
    /* 掛在 .work-layout 裡，與詳情一樣疊在既有 grid 上。沒有那個容器就退回 body——
       這支檔案在別的頁面（dev-preview 之類）被載入時仍然能用。 */
    (document.querySelector('.work-layout') || document.body).appendChild(d);
    document.getElementById('trk-close').onclick = () => d.close();
    d.addEventListener('close', () => {
      const b = document.getElementById('trk-open'); if (b) b.setAttribute('aria-expanded', 'false');
      const activity = document.getElementById('activity-open'); if (activity) activity.setAttribute('aria-expanded', 'false');
      TAB = 'unread'; PENDING.clear(); TASK_FILTER = null;
      /* `close` 事件是**非同步**送出的（規格：close() 只是排一個 task）。
         `d.close(); open()` 這種連著寫的用法（測試與「關掉重開」都會這樣）會讓這個 handler
         在 show() 之後才跑——這時候版面已經是開著的，不能把它關掉。所以看當下的 d.open，
         不是看「我是因為關閉才被叫到」。 */
      if (!d.open) markLayout(false);
    });
    d.addEventListener('click', onDialogClick);
    d.addEventListener('keydown', onTabKey);
    d.addEventListener('change', onDialogChange);
    d.addEventListener('submit', e => {
      if (e.target.matches('[data-trk-form="pin"]')){ e.preventDefault(); submitPin(); return; }
      if (!e.target.matches('[data-trk-form="token"]')) return;
      e.preventDefault();
      const input = document.getElementById('trk-token-input');
      const value = input ? input.value.trim() : '';
      if (input) input.value = '';
      if (value) post('token', {token: value});
    });
    d.addEventListener('toggle', e => {
      if (e.target.id === 'trk-binds') BIND_OPEN = e.target.open;
      if (e.target.id === 'trk-threads') THREADS_OPEN = e.target.open;
    }, true);
    document.addEventListener('toggle', e => { if (e.target.id === 'd-trk-read') DETAIL_READ_OPEN = e.target.open; }, true);
    /* 貓身上的牌子：打開這隻貓的詳細資訊並捲到「任務動態」。
       捕獲階段先攔下來，自己開（捲動位置才對），不讓它再冒泡到貓的 onclick 開第二次 */
    document.addEventListener('click', e => {
      const chip = e.target.closest && e.target.closest('.trk-chip');
      if (!chip) return;
      e.stopPropagation(); e.preventDefault();
      openSession(chip.dataset.trkCat);
    }, true);
    /* 貓的詳細資訊裡那一段的按鈕 */
    document.addEventListener('click', e => {
      if (e.target.closest && e.target.closest('#d-tracking')) onDialogClick(e);
    });
  }

  /* body[data-feed] 只描述 overlay 是否開著，不再改 grid；事件讓 panel.html 記下 Esc 該關誰。 */
  function markLayout(open){
    if (open) document.body.dataset.feed = 'open';
    else delete document.body.dataset.feed;
    document.dispatchEvent(new CustomEvent('panel:feed', {detail: {open: !!open}}));
  }

  /* 窄螢幕沒有並排的空間：動態與詳情同時開只會互相蓋，所以那裡維持「開詳情就收動態」。 */
  function narrow(){
    try{ return window.matchMedia('(max-width:760px)').matches; }catch(e){ return false; }
  }

  function open(catId){
    FILTER = catId && /^[0-9a-f]{8}$/.test(catId) ? catId : null;
    MSG = null;
    const d = document.getElementById('tracking-dialog');
    if (!d.open){ TAB = 'unread'; PENDING.clear(); }      // 永遠預設「未讀」，0 則也不自動跳
    renderBody();
    /* **為什麼是 show() 不是 showModal()——這一條仍然是硬性要求。**
       動態是**通知型清單**，所以採 overlay：開著的時候它會**蓋住右欄終端**
       （Leon 2026-09-17 核可：「接受，通知類型的列表本來就應該是這樣」——
       看完就關掉是合理的互動）。**這是設計，不是 bug，不要「修」它，也不要縮寬度。**

       2026-09-16 訂的三條裡，只有第一條被推翻：
         ✗ 終端不可被「蓋住」 —— 2026-09-17 推翻，overlay 就是會蓋住它。
         ✓ 終端不可被「擠壓」 —— 仍然有效。overlay 不佔 grid 欄位，
           開關動態前後 #right-term 的 x／寬度一個 px 都不動（實測），
           所以不會觸發 iframe resize → xterm fit → /api/term/resize 那條鏈。
         ✓ 終端不可「斷線」、不可變成 inert —— 仍然有效，而且正是這一行在守。
           showModal() 會把頁面其餘部分設成 inert，底下那支正在跑的終端就打不了字；
           show() 不會。被蓋住的東西看不到、點不到，但**連線還在、行程還在**，
           關掉動態就能立刻接著打。

       代價（已知且接受）：被抽屜蓋住的控制項要先關動態才能操作。
       Esc 不再由瀏覽器處理，改由 panel.html 的 keydown 決定關誰。 */
    if (!d.open){ d.show(); markLayout(true); }
    const b = document.getElementById('trk-open'); if (b) b.setAttribute('aria-expanded', 'true');
    const activity = document.getElementById('activity-open'); if (activity) activity.setAttribute('aria-expanded', 'true');
    refresh();
  }

  function close(){
    const d = document.getElementById('tracking-dialog');
    if (d && d.open) d.close();       // close 事件裡會 markLayout(false)
  }

  /* fromPoll：定時輪詢觸發的重畫才把「剛標已讀」的列移走；按鈕觸發的（post 之後）不移，列才不會在手底下跳 */
  async function refresh(fromPoll){
    try{
      const r = await fetch('/api/tracking');
      if (!r.ok) throw new Error('HTTP ' + r.status);
      DATA = await r.json(); LOAD_ERR = '';
    }catch(e){ LOAD_ERR = String(e.message || e); }
    if (window.TaskProgress) await TaskProgress.load();
    if (fromPoll === true) PENDING.clear();
    renderButton();
    const d = document.getElementById('tracking-dialog');
    /* 正在輸入 token 或釘選網址時不重畫——重畫會把打到一半的東西清掉 */
    const typing = ['trk-token-input', 'trk-pin-input'].map(id => document.getElementById(id))
      .some(el => el && (el.value || document.activeElement === el));
    if (d && d.open && !typing) renderBody();
    const detail = document.getElementById('detail');
    if (detail && detail.classList.contains('on')) renderDetail();
  }

  async function post(action, body){
    let j;
    try{
      j = await (await fetch('/api/tracking/' + action, {method:'POST',
        headers:{'Content-Type':'application/json','X-Panel-Token':token()},
        body: JSON.stringify(body || {})})).json();
    }catch(e){ j = {ok:false, message:String(e.message || e)}; }
    MSG = {text: (j.ok ? '' : '⚠️ ') + (j.message || ''), bad: !j.ok};   // 重畫會清掉 DOM，訊息存在這裡
    await refresh();
    return j;
  }

  /* 按鈕上的紅點跟頂端紅字同一個條件：未恢復或需要人處理的（伺服器算好的 alerts） */
  function hasError(d){
    return !!(d && ((d.alerts || []).length || (d.last_round && d.last_round.error)));
  }

  function renderButton(){
    const b = document.getElementById('trk-open'), l = document.getElementById('trk-label');
    const on = !!(DATA && DATA.enabled), n = on ? (DATA.unread || 0) : 0;
    const activity = document.getElementById('activity-open');
    const activityCount = document.getElementById('activity-open-count');
    if (b) b.classList.toggle('off', !on);
    if (activity) activity.classList.toggle('off', !on);
    /* passive＝另一個面板負責這份資料。不能寫成「關」——那是另一件事，會讓人去按開啟 */
    if (l) l.innerHTML = !DATA ? '追蹤：?' : DATA.passive ? '追蹤：唯讀' : !on ? '追蹤：關'
      : '動態' + (n ? ' <span class="trk-count">' + n + '</span>' : '')
        + (hasError(DATA) ? ' <span class="trk-warn" title="有來源出錯，點開看原文"></span>' : '');
    const title = LOAD_ERR ? '讀不到 /api/tracking：' + LOAD_ERR : DATA && DATA.passive ? DATA.error
      : on ? n + ' 則未讀的新動態（ClickUp／GitHub）' : '任務自動追蹤目前關閉（零對外呼叫）';
    if (b) b.title = title;
    if (activity){ activity.title = title; activity.setAttribute('aria-label', title); }
    if (activityCount){
      activityCount.textContent = String(n);
      activityCount.hidden = !on || n < 1;
    }
  }

  function sourceBlock(name, s, enabled){
    s = s || {};
    const title = {clickup: 'ClickUp', github: 'GitHub（gh）', notifications: 'GitHub 通知（gh api notifications，只讀）'}[name] || esc(name);
    const lines = [];
    if (name === 'clickup'){
      const fromEnv = /環境變數/.test(s.token_from || '');
      if (s.configured && fromEnv) lines.push('token：' + esc(s.token_from) + '（環境變數優先，要換請改環境變數）');
      else if (s.configured) lines.push('token：' + esc(s.token_from) + ' <button data-trk-act="token-clear">清除</button>');
      else lines.push('<span class="bad">未設定 ClickUp token</span>——ClickUp 的單都沒有追');
      if (!fromEnv) lines.push(tokenForm(s.configured));
      if (s.token_warn) lines.push('<span class="bad">' + esc(s.token_warn) + '</span>');
    }
    if (enabled || s.last_ok_at){
      lines.push('最後一次成功：' + (s.last_ok_at ? esc(s.last_ok_at) : '<span class="bad">還沒有</span>'));
      if (name === 'notifications' && s.poll_interval_s)
        lines.push('照 X-Poll-Interval 每 ' + esc(s.poll_interval_s) + ' 秒最多一次' + (s.polled === false ? '（這一輪還沒到，沒打）' : '')
          + '；上一輪新加入 ' + esc(s.added || 0) + ' 串' + (s.over_cap ? '，' + esc(s.over_cap) + ' 串超過上限沒加' : ''));
      if (s.calls != null) lines.push('上一輪：' + (s.targets != null ? s.targets + ' 個目標、' : '') + s.calls + ' 次呼叫'
        + (s.not_modified ? '（' + s.not_modified + ' 次 304，不算配額）' : '') + '、' + Math.round((s.bytes || 0) / 1024) + ' KB、'
        + ((s.ms || 0) / 1000).toFixed(1) + ' 秒' + (s.queued ? '、' + s.queued + ' 個排隊中（下一輪再抓）' : ''));
    }
    return '<div class="trk-src"><b>' + title + '</b><br>' + lines.join('<br>') + errorBlock(s.last_error) + '</div>';
  }

  /* 來源的最後一次錯誤：永遠留原文與時間戳。要紅的（未恢復且需處理）紅框；
     已恢復或單次暫時性的降級成黃框，寫明為什麼沒上頂端。 */
  function errorBlock(le){
    if (!le) return '';
    const msgs = (le.messages && le.messages.length ? le.messages : [le.message]).map(esc).join('\n');
    const many = le.count > 1 ? '（' + le.count + ' 個目標失敗）' : '';
    if (le.top) return '<pre class="bad">' + esc(le.at) + many + '\n' + msgs + '</pre>';
    const why = le.recovered ? ' 失敗過，之後已恢復' : ' 暫時性失敗（已重試 1 次），同一目標連續 2 輪才會上頂端';
    return '<pre class="warn">' + esc(le.at) + why + many + '\n' + msgs + '</pre>';
  }

  /* token 只在這個輸入框出現一次：送出後立刻清空，伺服器的回應與 /api/tracking 都不含它 */
  function tokenForm(replacing){
    return '<form class="trk-token" data-trk-form="token"><input id="trk-token-input" type="password" autocomplete="off"'
      + ' spellcheck="false" placeholder="' + (replacing ? '換一個 token：pk_…' : '貼上 ClickUp personal token：pk_…') + '"'
      + ' aria-label="ClickUp personal token"><button type="submit">儲存</button></form>'
      + '<span class="trk-meta">ClickUp → Settings → Apps → API Token。存在 ~/.cat-cafe-panel/clickup-token（權限 600），不進 repo。</span>';
  }

  function selfcheckBlock(d){
    const sc = d.selfcheck || {};
    const rows = (sc.results || []).map(r => '<li>' + (r.stable === true ? '✅ ' : r.stable === false ? '⚠️ ' : '— ')
      + esc(r.label) + ' ' + (r.stable === true ? '<span class="trk-meta">穩定（root ' + esc(r.root) + '，' + r.calls + ' 次呼叫）</span>'
        : r.stable === false ? '<span class="trk-note bad">不穩定，差在：' + esc((r.diffs || []).join('、')) + '</span>'
        : '<span class="trk-note bad">' + esc(r.error || '') + '</span>') + '</li>').join('');
    return '<div class="trk-src"><b>穩定性自檢</b><br><span class="trk-meta">同一個沒動過的目標連抓兩次，正規化後的根雜湊必須相同；'
      + '不同就代表樹裡還有每次抓都會變的欄位，會產生假動態。</span><div class="trk-row">'
      + (d.enabled ? '<button data-trk-act="selfcheck"' + (sc.running ? ' disabled' : '') + '>' + (sc.running ? '自檢中…' : '跑一次自檢') + '</button>' : '<span class="trk-meta">開啟追蹤後才能跑（會發唯讀呼叫）</span>')
      + (sc.finished_at ? '<span class="trk-meta">上次：' + esc(sc.finished_at) + '</span>' : '') + '</div>'
      + (rows ? '<ul class="trk-bind">' + rows + '</ul>' : '') + '</div>';
  }

  function historyList(t){
    const h = t.history || [];
    if (!h.length) return '';
    return '<details class="trk-hist"><summary>變更紀錄 v' + esc(t.version) + '（最近 ' + h.length + ' 版）</summary><ol>'
      + h.map(v => '<li><b>v' + esc(v.v) + '</b> <span class="trk-meta">' + esc(v.at) + (v.deep ? '・深抓' : '') + '・' + esc(v.root) + '</span> '
        + esc((v.changes || []).join('、') || '—') + '</li>').join('') + '</ol></details>';
  }

  /* 一則動態＝清單裡的一列。每列都有「🐾 貓名」按鈕：點了就打開那隻貓的詳細資訊
     （叫回、叫醒、跟牠說話都在那裡）。在貓自己的詳細資訊裡列的時候（inDetail）就不放這顆，重複了。 */
  function eventRow(e, inDetail){
    const url = safeUrl(e.link || e.url);
    const when = e.at ? new Date(e.at * 1000).toLocaleString('zh-TW', {month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit'}) : '';
    const cats = inDetail ? [] : (e.cats || []);
    const pending = PENDING.has(e.key);
    const state = pending ? '<span class="trk-meta">已讀 · </span><button data-trk-undo="' + esc(e.key) + '" aria-label="復原為未讀">復原</button>'
      : e.read ? '<span class="trk-meta">已讀</span>' : '<button data-trk-read="' + esc(e.key) + '">標為已讀</button>';
    return '<li class="trk-ev' + (pending ? ' pending' : e.read ? '' : ' unread') + '">'
      + '<div class="trk-top"><span class="trk-label">' + esc(e.label) + '</span>' + taskChip(e) + '<span class="trk-head">' + esc(e.head) + '</span>'
      + (e.backfill ? '<span class="trk-tag" title="目標是後來才加入追蹤的：列出加入前不久的留言">補列</span>' : '')
      + originChips(e.via, true)
      + (e.author ? '<span class="trk-meta">' + esc(e.author) + (e.self ? '（你的帳號）' : '') + '</span>' : '')
      + '<span class="trk-meta">' + esc(when) + '</span></div>'
      + (e.text ? '<p class="trk-text" title="' + esc(e.text) + '">' + esc(e.text) + '</p>' : '')
      + '<div class="trk-acts">'
      + cats.map(c => '<button class="trk-cat" data-trk-open-cat="' + esc(c) + '" title="打開這隻貓的詳細資訊">🐾 ' + esc(catName(c)) + '</button>').join('')
      + (url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer" data-external>在 ' + (e.source === 'clickup' || /^CU-/.test(e.label || '') ? 'ClickUp' : 'GitHub') + ' 開啟 ↗</a>' : '')
      + state + '</div></li>';
  }

  /* 動態 ↔ 任務：單號小牌子。任務進度裡有這張 → 按鈕（打開那一列）；沒有 → ClickUp 連結。
     網址由驗過格式的單號組出來，不用事件帶來的 url（外部資料） */
  function taskIds(e){
    const ids = Array.isArray(e.task_ids) ? e.task_ids : (e.task ? [e.task.id] : []);
    return ids.filter(id => TASK_ID_RE.test(String(id || '')));
  }
  function taskChip(e){
    const t = e.task;
    if (!t || !TASK_ID_RE.test(String(t.id || ''))) return '';
    const text = esc(t.id) + (t.name ? ' ' + esc(clip(t.name, 16)) : '');
    const tip = esc('任務 CU-' + t.id + (t.name ? '：' + t.name : ''));
    if (window.TaskProgress && TaskProgress.has(t.id))
      return '<button type="button" class="trk-task" data-trk-task="' + esc(t.id) + '" title="' + tip + '（打開任務進度那一列）">' + text + '</button>';
    return '<a class="trk-task" href="https://app.clickup.com/t/' + esc(t.id) + '" target="_blank" rel="noopener noreferrer" data-external title="' + tip + '">' + text + '</a>';
  }

  /* 打開任務進度那一列：對話框切到「任務進度」、那一列標黃並捲到 */
  function openTaskRow(id){
    if (!TASK_ID_RE.test(String(id || ''))) return;
    const d = document.getElementById('tracking-dialog');
    if (!d.open) open(null);
    selectTab('progress', false);
    const row = document.querySelector('#trk-panel-progress tr[data-tp-ticket="' + id + '"]');
    if (row){ row.classList.add('tp-hl'); if (row.scrollIntoView) row.scrollIntoView({block: 'center'}); }
  }

  function originChips(list, skipSession){
    return (Array.isArray(list) ? list : []).filter(o => ORIGIN[o] && !(skipSession && o === 'session'))
      .map(o => '<span class="trk-via ' + ORIGIN[o][1] + '">' + ORIGIN[o][0] + '</span>').join('');
  }

  /* 手動釘選＋GitHub 通知帶進來的目標。本機層才畫輸入框與「停止追蹤」；遠端層只看清單（伺服器端另有兩道擋） */
  function watchBlock(d){
    const w = d.watch || {}, pins = w.pins || [], threads = w.threads || [];
    const local = isLocal() && !d.passive, orgs = (w.orgs || []).map(esc).join('、');
    const form = local
      ? '<form class="trk-token" data-trk-form="pin"><input id="trk-pin-input" type="text" inputmode="url" autocomplete="off" spellcheck="false" maxlength="300"'
        + ' placeholder="https://github.com/' + esc((w.orgs || ['example-org'])[0]) + '/&lt;repo&gt;/pull/&lt;編號&gt;" aria-label="要追蹤的 GitHub PR 或 issue 網址">'
        + '<button type="submit">追蹤</button></form>'
      : '<p class="trk-note">遠端層只能看清單；新增或停止追蹤要在本機的面板上做。</p>';
    const pinList = pins.length ? '<ul>' + pins.map(p => watchRow(p, local, true)).join('') + '</ul>'
      : '<div class="trk-empty">還沒有釘選。貼上 PR／issue 網址就會開始追' + (orgs ? '（只收 ' + orgs + '）' : '') + '。</div>';
    const threadList = !threads.length ? '' : '<details id="trk-threads"' + (THREADS_OPEN ? ' open' : '') + '><summary>GitHub 通知帶進來的（'
      + threads.length + '）</summary><ul>' + threads.map(t => watchRow(t, false, false)).join('') + '</ul></details>';
    return '<div class="trk-watch"><h3>追蹤的 PR／issue</h3>' + form
      + '<p id="trk-pin-msg" class="trk-note' + (PIN_MSG && PIN_MSG.bad ? ' bad' : '') + '" role="status">' + esc(PIN_MSG ? PIN_MSG.text : '') + '</p>'
      + (w.pins_error ? '<p class="trk-note bad">' + esc(w.pins_error) + '</p>' : '')
      + pinList + '<span class="trk-meta">釘選 ' + pins.length + '／' + esc(w.pin_cap || 50) + ' 條；關閉後不會自動停，要停就按「停止追蹤」。'
      + '通知帶進來的關閉後會再抓一輪收尾，然後自動停。</span>' + threadList + '</div>';
  }

  function watchRow(t, canUnpin, pinned){
    const u = safeUrl(t.url);
    const name = u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer" data-external>' + esc(t.label) + '</a>' : esc(t.label);
    const own = pinned ? 'pinned' : 'notification';
    return '<li class="trk-' + (pinned ? 'pin' : 'thread') + '-row">' + name + ' ' + originChips([own])
      + originChips((t.origins || []).filter(o => o !== own))
      + (t.reason_label ? ' <span class="trk-meta">' + esc(t.reason_label) + '</span>' : '')
      + (t.closed ? ' <span class="trk-tag">已關閉</span>' : '')
      + (t.watch ? ' <span class="trk-meta">' + esc(WATCH_STATE[t.watch] || t.watch) + '</span>' : '')
      + (canUnpin ? ' <button data-trk-unpin="' + esc(t.id) + '">停止追蹤</button>' : '')
      + (t.title ? '<br><span class="trk-meta">' + esc(t.title) + '</span>' : '')
      + (t.queued ? '<br><span class="trk-meta">' + esc(t.queued) + '</span>' : '')
      + (t.error ? '<br><span class="trk-note bad">' + esc(t.error) + '</span>' : '') + '</li>';
  }

  /* 釘選：前端先驗格式（錯的不送出、框裡留著讓人改），伺服器再驗一次並驗 org */
  async function submitPin(){
    const input = document.getElementById('trk-pin-input');
    const value = input ? input.value.trim() : '';
    if (!PIN_RE.test(value)){
      PIN_MSG = {text: '⚠️ 格式不符：只收 https://github.com/<owner>/<repo>/pull/<編號> 或 …/issues/<編號>', bad: true};
      const m = document.getElementById('trk-pin-msg');
      if (m){ m.textContent = PIN_MSG.text; m.classList.add('bad'); }
      return;
    }
    if (input) input.value = '';
    const j = await pinAction('pin', {url: value});
    const again = document.getElementById('trk-pin-input');
    if (!j.ok && again) again.value = value;
  }

  async function pinAction(action, body){
    const j = await post(action, body);
    PIN_MSG = {text: (j.ok ? '' : '⚠️ ') + (j.message || ''), bad: !j.ok};
    MSG = null;
    rerenderOpen();
    return j;
  }

  const VIA = {intent: ['派工單號', 'via-intent'], worktree: ['worktree', 'via-worktree'], transcript: ['transcript 提到', 'via-transcript']};
  function viaChips(t, cat){
    return ((t.via || {})[cat] || []).map(v => '<span class="trk-via ' + (VIA[v] || ['', ''])[1] + '" title="'
      + esc(((t.why || {})[cat] || []).join('；')) + '">' + esc((VIA[v] || [v])[0]) + '</span>').join('');
  }

  /* 打開那隻貓的詳細資訊，捲到「任務動態」。貓已經不在板子上（例：被 claude rm）就明說，不要沒反應。
     2026-09-16：動態面板**不再關掉**——Leon 要的就是「點動態時相關任務在左側，兩邊一起看」。
     只有窄螢幕（≤760）還是關，那裡沒有並排的空間。 */
  function openSession(id){
    const k = (window.__last && window.__last.cats || []).find(c => c && c.id === id);
    const d = document.getElementById('tracking-dialog');
    if (!k || typeof openDetail !== 'function'){
      MSG = {text: '⚠️ ' + catName(id) + '（' + id + '）目前不在面板上，可能已經被移除', bad: true};
      if (d && d.open) renderBody();
      return;
    }
    if (d && d.open && narrow()) d.close();
    // 任務 → 分頁（panel.html openTask，2026-09-15）：那一支已有右欄分頁就切過去，沒有就不動；焦點留在抽屜
    (typeof openTask === 'function' ? openTask : openDetail)(k);
    const sec = document.getElementById('d-tracking');
    if (sec && sec.scrollIntoView) sec.scrollIntoView({block: 'start'});
  }

  function bindingList(d){
    const cats = d.bindings.cats || {}, byId = {};
    (d.bindings.targets || []).forEach(t => { byId[t.id] = t; });
    const ids = Object.keys(cats).filter(c => !FILTER || c === FILTER);
    if (!ids.length) return '<div class="trk-empty">' + (d.enabled
      ? (FILTER ? '這隻貓沒有綁定任何單號／issue／PR，所以不追。' : '目前沒有任何一隻貓有綁定，所以什麼都不追。')
      : '開啟後才會計算綁定（關閉時連綁定來源都不讀）。') + '</div>';
    return ids.map(c => '<div class="trk-bind"><b>' + esc(cats[c].name) + '</b> '
      + '<button class="trk-cat" data-trk-open-cat="' + esc(c) + '">🐾 打開這隻</button><ul>'
      + cats[c].targets.map(tid => bindingItem(byId[tid] || {label: tid, why: {}}, c)).join('') + '</ul></div>').join('');
  }

  /* 一條綁定：單號／PR ＋ 綁定來源的小牌子（派工單號／worktree／transcript 提到）＋ 版本與錯誤 */
  function bindingItem(t, c){
    const u = safeUrl(t.url);
    return '<li>' + (u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener noreferrer" data-external>' + esc(t.label) + '</a>' : esc(t.label))
      + ' ' + viaChips(t, c) + ' <span class="trk-meta">'
      + (t.baseline_at ? '自 ' + esc(t.baseline_at) + ' 起追' : '') + '</span>'
      + (t.version ? '<br><span class="trk-meta">目前 v' + esc(t.version) + '・根雜湊 ' + esc(t.root)
          + (t.last_deep ? '・上次深抓 ' + esc(t.last_deep) : '') + '</span>' : '')
      + (t.error ? ' <span class="trk-note bad">' + esc(t.error) + '</span>' : '') + historyList(t) + '</li>';
  }

  /* ── 貓的詳細資訊裡的「任務動態」（panel.html 的 #d-tracking）──────────── */
  let DETAIL_CAT = null;
  function showFor(id){
    const next = /^[0-9a-f]{8}$/.test(String(id || '')) ? id : null;
    if (next !== DETAIL_CAT) DETAIL_READ_OPEN = false;
    DETAIL_CAT = next; renderDetail();
  }

  function renderDetail(){
    const sec = document.getElementById('d-tracking');
    if (!sec || !DETAIL_CAT) return;
    const d = DATA, id = DETAIL_CAT;
    let html = '<h2 id="d-trk-title">任務動態</h2>';
    if (!d || d.error){
      sec.innerHTML = html + '<div class="muted">' + esc(d ? d.error : (LOAD_ERR ? '讀不到 /api/tracking：' + LOAD_ERR : '載入中…')) + '</div>';
      return;
    }
    if (!d.enabled){
      sec.innerHTML = html + '<div class="muted">任務自動追蹤目前關閉（關閉時零對外呼叫）。開啟後這裡會列出這隻貓綁定的單號／PR 上的新留言、串內回覆、review、CI。</div>'
        + '<p><button data-trk-act="open-dialog">打開任務動態設定</button></p>';
      return;
    }
    const byId = {};
    (d.bindings.targets || []).forEach(t => { byId[t.id] = t; });
    const mine = (d.bindings.cats || {})[id];
    const events = (d.events || []).filter(e => (e.cats || []).indexOf(id) >= 0);
    const unread = events.filter(e => !e.read).length;
    /* 詳情頁不做 tab（側欄窄、兩處各一組選取狀態會打架）：未讀在上全列，已讀收合 */
    const unreadEv = events.filter(e => !e.read || PENDING.has(e.key));
    const readEv = events.filter(e => e.read && !PENDING.has(e.key));
    html += (window.TaskProgress ? TaskProgress.detailHtml(id) : '')
      + '<div class="muted">這隻貓在追：</div>'
      + (mine ? '<ul class="trk-bind">' + mine.targets.map(tid => bindingItem(byId[tid] || {label: tid, why: {}}, id)).join('') + '</ul>'
        : '<div class="muted">沒有綁定任何單號／issue／PR，所以不追。綁定只從派工單號、worktree、transcript 提到的單號來。</div>')
      + '<p id="d-trk-msg" class="trk-note' + (MSG && MSG.bad ? ' bad' : '') + '" role="status">' + esc(MSG ? MSG.text : '') + '</p>'
      + '<div class="trk-row">' + (unread ? '<button data-trk-act="readcat">這隻的全部標為已讀（' + unread + '）</button>' : '')
      + '<button data-trk-act="open-dialog-cat">在動態清單看</button></div>'
      + (!events.length ? '<div class="trk-empty">還沒有這隻的動態。</div>'
        : (unreadEv.length ? '<ul class="trk-list">' + unreadEv.map(e => eventRow(e, true)).join('') + '</ul>'
            : '<div class="trk-empty">沒有未讀動態。</div>')
          + (readEv.length ? '<details id="d-trk-read" class="trk-detail-read"' + (DETAIL_READ_OPEN ? ' open' : '') + '><summary>已讀 '
              + readEv.length + ' 則</summary><ul class="trk-list">' + readEv.slice(0, 20).map(e => eventRow(e, true)).join('') + '</ul>'
              + (readEv.length > 20 ? '<div class="muted">只列最新 20 則已讀，其餘在動態清單的「已讀」</div>' : '') + '</details>' : ''));
    sec.innerHTML = html;
  }

  /* ── 動態清單的 tab（WAI-ARIA tabs：roving tabindex、←/→/Home/End、自動啟用）─────── */
  function tabList(nUnread, nRead){
    const tab = (id, label, n) => '<button type="button" role="tab" id="trk-tab-' + id + '" data-trk-tab="' + id + '"'
      + ' aria-controls="trk-panel-' + id + '" aria-selected="' + (TAB === id) + '" tabindex="' + (TAB === id ? '0' : '-1') + '">'
      + label + ' (' + n + ')</button>';
    return '<div class="segmented trk-tabs" role="tablist" aria-label="任務動態分頁">' + tab('unread', '未讀', nUnread) + tab('read', '已讀', nRead)
      + tab('progress', '任務進度', window.TaskProgress ? TaskProgress.count() : 0)
      + tab('flow', '變更流向', window.ChangeFlow ? ChangeFlow.count() : 0) + '</div>';
  }

  function tabPanel(id, inner){
    return '<div role="tabpanel" id="trk-panel-' + id + '" aria-labelledby="trk-tab-' + id + '" tabindex="0"'
      + (TAB === id ? '>' + inner : ' hidden>') + '</div>';
  }

  /* 篩選 chip：在 tab 列下方，與 tab 是 AND、互不重置 */
  function filterBar(d){
    if (!FILTER && !TASK_FILTER) return '';
    const allUnread = (d.events || []).filter(e => !e.read).length;
    let html = '<div class="trk-filterbar">';
    if (FILTER){
      const name = catName(FILTER);
      html += '<span class="trk-filter" title="' + esc(name) + '"><span class="trk-filter-name">🐾 ' + esc(clip(name, FILTER_NAME_MAX)) + '</span>'
        + '<button type="button" data-trk-act="unfilter" aria-label="清除篩選，顯示所有貓的動態" title="清除篩選">✕</button></span>';
    }
    if (TASK_FILTER)
      html += '<span class="trk-filter trk-filter-task" title="CU-' + esc(TASK_FILTER) + '"><span class="trk-filter-name">單 ' + esc(TASK_FILTER) + '</span>'
        + '<button type="button" data-trk-act="untask" aria-label="清除單號篩選" title="清除單號篩選">✕</button></span>';
    return html + '<span class="trk-meta">' + (TASK_FILTER ? '全部' : '全部貓') + '：未讀 ' + allUnread + '</span></div>';
  }

  function scopedEvents(d){
    return (d.events || []).filter(e => (!FILTER || (e.cats || []).indexOf(FILTER) >= 0)
      && (!TASK_FILTER || taskIds(e).indexOf(TASK_FILTER) >= 0));
  }

  /* 頂端紅字：只放未恢復或需要人處理的（伺服器算的 alerts）。其餘在下方來源區塊黃框 */
  function alertLine(d){
    const a = d.alerts || [];
    if (!a.length) return '';
    return '<p class="trk-note bad trk-alert">⚠️ ' + a.map(x => esc((SOURCE_NAME[x.source] || x.source) + '：'
      + (x.count > 1 ? x.count + ' 個目標失敗，第一則：' : '') + x.message)).join('；') + '（詳情見下方來源）</p>';
  }

  function selectTab(id, focus){
    if (TABS.indexOf(id) < 0) return;
    if (id !== TAB){ TAB = id; PENDING.clear(); }
    renderBody();
    if (focus){ const t = document.getElementById('trk-tab-' + TAB); if (t) t.focus(); }
  }

  function onTabKey(e){
    const t = e.target.closest && e.target.closest('[role="tab"][data-trk-tab]');
    if (!t) return;
    const i = TABS.indexOf(t.dataset.trkTab), n = TABS.length;
    const next = {ArrowRight: TABS[(i + 1) % n], ArrowLeft: TABS[(i - 1 + n) % n], Home: TABS[0], End: TABS[n - 1]}[e.key];
    if (!next) return;
    e.preventDefault();
    selectTab(next, true);
  }

  function eventLists(d){
    const scoped = scopedEvents(d);
    const nUnread = scoped.filter(e => !e.read).length, nRead = scoped.length - nUnread;
    const unreadEv = scoped.filter(e => !e.read || PENDING.has(e.key));
    const readEv = scoped.filter(e => e.read && !PENDING.has(e.key));
    const list = evs => '<ul class="trk-list">' + evs.map(e => eventRow(e, false)).join('') + '</ul>';
    const unreadInner = (nUnread ? '<div class="trk-row"><button data-trk-act="readall">' + (TASK_FILTER ? '這張單的全部標為已讀' : FILTER ? '這隻的全部標為已讀' : '全部標為已讀') + '（' + nUnread + '）</button></div>' : '')
      + (unreadEv.length ? list(unreadEv)
        : '<div class="trk-empty">' + (!(d.events || []).length && d.enabled ? '還沒有新動態。第一輪只建立基準線，之後出現的留言／回覆／狀態／review／CI 才會列在這裡。' : '沒有未讀動態。')
          + (nRead ? ' <button type="button" class="trk-linkbtn" data-trk-tab-go="read">已讀 ' + nRead + ' 則 →</button>' : '') + '</div>');
    const readInner = (readEv.length ? list(readEv) : '<div class="trk-empty">沒有已讀動態。</div>')
      + '<p class="trk-meta trk-keep">只保留最近 200 則已讀（7 天內）。</p>';
    return tabList(nUnread, nRead) + filterBar(d) + alertLine(d) + tabPanel('unread', unreadInner) + tabPanel('read', readInner)
      + tabPanel('progress', window.TaskProgress ? TaskProgress.panelHtml() : '')
      + tabPanel('flow', window.ChangeFlow ? ChangeFlow.panelHtml() : '');
  }

  function renderBody(){
    const body = document.getElementById('trk-body');
    if (!body) return;
    const d = DATA;
    if (!d){ body.innerHTML = '<div class="trk-empty">' + (LOAD_ERR ? '讀不到 /api/tracking：' + esc(LOAD_ERR) : '載入中…') + '</div>'; return; }
    if (d.error){ body.innerHTML = '<p class="trk-note bad">' + esc(d.error) + '</p>'; return; }
    const lr = d.last_round || {};
    const iv = [300, 600, 900, 1800, 3600];
    const focusedTab = document.activeElement && document.activeElement.closest && document.activeElement.closest('#trk-body [role="tab"]');
    /* 動態清單（Leon：通知要是列表式、每則可以連到 session）。開著時放最上面，設定與來源放下面；
       未恢復／需處理的錯誤在最上面留一行摘要——錯誤不能因為排版被推到看不到的地方 */
    const list = '<h3>新動態</h3>' + eventLists(d);
    const settings = watchBlock(d) + '<h3>開關</h3>'
      + '<div class="trk-row"><button class="trk-switch" data-trk-act="' + (d.enabled ? 'disable' : 'enable') + '" aria-pressed="' + d.enabled + '">'
      + (d.enabled ? '追蹤中（按一下關閉）' : '已關閉（按一下開啟）') + '</button>'
      + '<label class="trk-meta">間隔 <select id="trk-interval">' + iv.map(s => '<option value="' + s + '"' + (s === d.interval_s ? ' selected' : '') + '>'
        + (s / 60) + ' 分鐘</option>').join('') + (iv.indexOf(d.interval_s) < 0 ? '<option selected value="' + d.interval_s + '">' + Math.round(d.interval_s / 60) + ' 分鐘</option>' : '') + '</select></label>'
      + (d.enabled ? '<button data-trk-act="poll">立即輪詢</button>' : '') + '</div>'
      + '<p id="trk-msg" class="trk-note' + (MSG && MSG.bad ? ' bad' : '') + '" role="status">' + esc(MSG ? MSG.text : '') + '</p>'
      + '<p class="trk-note">' + (d.enabled
          ? '上一輪：' + (lr.finished_at ? esc(lr.finished_at) + '（' + lr.duration_s + ' 秒）' : '還沒跑完第一輪') + (d.next_at ? ' ／ 下一輪：' + esc(d.next_at) : '')
          : '關閉時不對 ClickUp／GitHub 發任何呼叫。只提示在這個面板上，<b>不會</b>送任何東西給 Claude。') + '</p>'
      + '<p class="trk-note">偵測方式：每輪把單／PR 整理成一棵樹、跟上一版比（不看 date_updated）。淺抓每輪；深抓（翻完所有留言、抓每一串回覆）每 '
        + Math.round((d.deep_every_s || 1800) / 60) + ' 分鐘最多一次，目前間隔下約每 ' + esc(d.deep_every_rounds || '?') + ' 輪。</p>'
      + (lr.error ? '<p class="trk-note bad">上一輪出錯：' + esc(lr.error) + '</p>' : '')
      + sourceBlock('clickup', d.sources.clickup, d.enabled) + sourceBlock('github', d.sources.github, d.enabled)
      + (d.sources.notifications ? sourceBlock('notifications', d.sources.notifications, d.enabled) : '')
      + selfcheckBlock(d)
      + (d.bindings.notes || []).map(n => '<p class="trk-note">⚠️ ' + esc(n) + '</p>').join('')
      + '<details id="trk-binds"' + (FILTER || BIND_OPEN ? ' open' : '') + '><summary>追蹤中的綁定（為什麼追這些）</summary>' + bindingList(d) + '</details>';
    body.innerHTML = d.enabled ? list + '<hr class="trk-sep">' + settings : settings + list;
    /* 重畫會換掉 DOM：焦點原本在 tab 上就放回選中的 tab（roving tabindex 不能因背景刷新丟焦點） */
    if (focusedTab){ const t = document.getElementById('trk-tab-' + TAB); if (t) t.focus(); }
  }

  /* 側欄（對話框）與貓的詳細資訊共用同一組按鈕處理 */
  function onDialogClick(e){
    const t = e.target.closest('[data-trk-act],[data-trk-read],[data-trk-undo],[data-trk-open-cat],[data-trk-tab],[data-trk-tab-go],[data-trk-unpin],[data-trk-task],[data-trk-task-filter]');
    if (!t) return;
    if (t.dataset.trkTask) return openTaskRow(t.dataset.trkTask);
    if (t.dataset.trkTaskFilter){
      if (TASK_ID_RE.test(t.dataset.trkTaskFilter)) TASK_FILTER = t.dataset.trkTaskFilter;
      return selectTab('unread', false);
    }
    if (t.dataset.trkUnpin) return pinAction('unpin', {id: t.dataset.trkUnpin});
    if (t.dataset.trkOpenCat) return openSession(t.dataset.trkOpenCat);
    if (t.dataset.trkTab) return selectTab(t.dataset.trkTab, false);
    if (t.dataset.trkTabGo) return selectTab(t.dataset.trkTabGo, true);
    if (t.dataset.trkRead) return markOne(t.dataset.trkRead);
    if (t.dataset.trkUndo){
      const k = t.dataset.trkUndo;
      PENDING.delete(k);
      return post('unread', {keys: [k]});
    }
    const act = t.dataset.trkAct;
    if (act === 'unfilter'){ FILTER = null; return renderBody(); }
    if (act === 'untask'){ TASK_FILTER = null; return renderBody(); }
    /* 單號篩選下的「全部標為已讀」只送篩出來的那幾則（伺服器的 all／cat 會標到別張單的） */
    if (act === 'readall' && TASK_FILTER && DATA)
      return post('read', {keys: scopedEvents(DATA).filter(e => !e.read).map(e => e.key).slice(0, 500)});
    if (act === 'open-dialog') return open(null);
    if (act === 'open-dialog-cat') return open(DETAIL_CAT);
    if (act === 'readcat' && DETAIL_CAT) return post('read', {cat: DETAIL_CAT});
    if (act === 'readall') return post('read', FILTER ? {cat: FILTER} : {all: true});
    if (act === 'enable' || act === 'disable' || act === 'poll' || act === 'selfcheck'){ t.disabled = true; return post(act, {}); }
    if (act === 'token-clear') return post('token', {clear: true});
  }

  /* 單則已讀：先原地變淡（不等伺服器），失敗就退回原狀並顯示原因 */
  async function markOne(key){
    PENDING.add(key);
    rerenderOpen();
    const j = await post('read', {keys: [key]});
    if (!j.ok){ PENDING.delete(key); rerenderOpen(); }
  }

  function rerenderOpen(){
    const d = document.getElementById('tracking-dialog');
    if (d && d.open) renderBody();
    renderDetail();
  }

  function onDialogChange(e){
    if (e.target.id === 'trk-interval') post('interval', {interval_s: parseInt(e.target.value, 10)});
    if (e.target.matches('[data-tp-filter]') && window.TaskProgress){ TaskProgress.setOnlyNotProd(e.target.checked); renderBody(); }
  }

  /* 給 panel.html 的 render() 用：這隻貓有未讀動態就回一個牌子，沒有就回空字串。 */
  function catChip(id){
    if (!DATA || !DATA.enabled) return '';
    const n = (DATA.unread_by_cat || {})[id] || 0;
    if (!n) return '';
    return '<span class="trk-chip" data-trk-cat="' + esc(id) + '" title="' + n + ' 則新動態（點開看）">🔔' + n + '</span>';
  }

  window.Tracking = {catChip, open, close, refresh, showFor, openSession};
  function boot(){
    injectStyle(); buildShell(); refresh(); setInterval(() => refresh(true), POLL_MS);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
})();
