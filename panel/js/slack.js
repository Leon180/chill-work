/* 面板的「訊息」檢視（Slack，P1 唯讀）。方案 C：segmented 的第三顆，換掉舞台那一格。
 *
 * 設計見 PANEL-SLACK-CHAT.md §3.1（列表）、§3.2（對話）、§3.5（手機）、§3.6（與任務動態的關係）、
 * §3.7（無障礙）。這支檔案唯一會發的 POST 是 /api/slack/<watch|read|token|poll>。
 *
 * ## 三件這裡不做的事（每一件都是刻意的）
 *
 * **① 不載任何外部圖片。** 頭像用「名字首字＋由 id 雜湊出的底色」，unfurl 只畫文字，
 * 附件只畫檔名。伺服器根本不送網址（slack_norm.py 的欄位白名單），CSP 的
 * `img-src 'self' data:` 再擋一次——**兩道都要成立**。自動載圖＝把 Leon 的 IP 與
 * 「此刻正在讀哪一則」送給任意第三方。
 *
 * **② 不加任何全域快捷鍵。** 焦點在右欄終端 iframe 時，按鍵是給 `claude attach` 的
 * （TERMINAL.md §2.6 焦點交接）。這裡的 ↑／↓／Esc 全部掛在自己的元素上，不掛 document。
 *
 * **③ 不假裝跟 Slack 同步。** 未讀是面板自己算的（頻道未讀沒有公開 API，§2.4），
 * 所以畫面上的字是「面板未讀」，而「標為已讀」旁邊一定寫「僅面板」。
 * 這是 README 原則②：只畫驗證過是對的訊號。
 *
 * ## mrkdwn 的渲染順序（安全的核心，照 PANEL-XSS-AUDIT.md §2.3 驗過的那個順序）
 *
 *   1. `esc()` —— 先跳脫。做完這一步，原文裡的 `<`、`>`、`&`、`"`、`'` 全部變成實體，
 *      **再也沒有任何字元能開出一個標籤或跳出一個屬性**。
 *   2. 只把**固定的幾種**形狀換成**固定的標籤**（`*粗*`、`` `code` ``、```` ``` ````、
 *      `<https://…|文字>`、`<@U…>`、`<#C…|名>`、`<!here>`）。
 *   3. 其他全部原樣顯示。
 *
 * 順序反過來（先轉標籤再 esc）會把我們自己產生的標籤也跳脫掉；
 * 只做第 2 步不做第 1 步就是一個 XSS。`mrkdwn()` 的每一條 replace 都只認
 * **實體化之後的** `&lt;…&gt;`，所以它不可能命中原文裡真的 `<script>`。
 */
(function(){
  'use strict';

  const esc = window.PanelEscape.esc;
  const token = () => (typeof TOKEN !== 'undefined' ? TOKEN : '');

  const POLL_MS = 15000;          // 前端多久跟**面板**要一次（不是跟 Slack）
  const PREVIEW_MAX = 90;

  let DATA = null;                // /api/slack/conversations 的最後一份
  let CONVO = null;               // /api/slack/history 的最後一份
  let CUR = '';                   // 正在看哪個對話
  let FILTER = 'all';             // all | mention | dm | channel
  let THREAD = null;              // {ts, messages} 或 null
  let MSG = '';                   // 動作的回應訊息
  let ERR = '';
  let MANAGE = false;             // 「管理要看的對話」展開中
  let LAST_TS = '';               // 上次播報過的最後一則（aria-live 只播新的）
  let timer = null;

  const isLocal = () => typeof LAYER !== 'undefined' && LAYER === 'local';

  /* 伺服器已經用同一條規則驗過（slack_norm.py）。前端再驗一次是因為這些 id
     會進 href 與 data-*，而「伺服器驗過了」在下一次改動之後不一定還成立。 */
  const CH_RE = /^[CDG][A-Z0-9]{7,20}$/;
  const TS_RE = /^\d{10}\.\d{6}$/;
  const U_RE = /^[UWB][A-Z0-9]{7,20}$/;

  const CSS = `
  .msgs-view{grid-area:main;display:none;min-width:0;min-height:0}
  body[data-view="msgs"] .msgs-view{display:grid;grid-template-columns:320px minmax(0,1fr)}
  body[data-view="msgs"] .focus-view,body[data-view="msgs"] .list-view{display:none}
  .sl-list{border-right:2px solid var(--line);min-width:0;min-height:0;overflow:auto;background:#fff;
    display:flex;flex-direction:column}
  body[data-skin="pocket"] .sl-list{border-right-width:1px}
  .sl-list-head{padding:12px 14px 8px;border-bottom:1px solid var(--line)}
  .sl-list-head h2{margin:0 0 6px;font-size:14px}
  .sl-search{width:100%;box-sizing:border-box;border:2px solid var(--line);border-radius:4px;padding:6px 8px;font-size:12px}
  body[data-skin="pocket"] .sl-search{border-width:1px;border-radius:7px}
  .sl-filters.segmented{display:flex;margin:8px 0 0}
  .sl-filters.segmented button{padding:5px 8px;font-size:11px;min-height:30px;flex:1;justify-content:center}
  .sl-rows{list-style:none;margin:0;padding:0;flex:1;min-height:0}
  .sl-section{font-size:11px;font-weight:800;color:var(--subtle);padding:10px 14px 4px;letter-spacing:.04em}
  .sl-row{width:100%;display:grid;grid-template-columns:34px minmax(0,1fr) auto;gap:8px;align-items:start;
    text-align:left;border:0;border-bottom:1px solid var(--line);border-radius:0;box-shadow:none;background:#fff;
    padding:9px 12px;font-size:12px}
  .sl-row:hover{background:var(--surface)}
  .sl-row[aria-current="true"]{background:var(--accent)}
  .sl-row.unread .sl-name,.sl-row.unread .sl-prev{font-weight:800;color:var(--text)}
  .sl-row.muted .sl-name,.sl-row.muted .sl-prev{color:var(--subtle)}
  .sl-name{display:flex;gap:5px;align-items:center;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .sl-prev{color:var(--subtle);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:2px}
  .sl-right{display:flex;flex-direction:column;align-items:flex-end;gap:3px;font-size:10px;color:var(--subtle)}
  .sl-dot{width:9px;height:9px;border-radius:50%;background:var(--danger);border:1px solid var(--ink)}
  .sl-at{font-size:10px;font-weight:800;border:1px solid var(--ink);border-radius:3px;padding:0 4px;background:var(--accent)}
  /* 頭像：首字＋底色。**沒有 <img>**，所以不可能有外部請求（§3.1） */
  .sl-av{width:30px;height:30px;border-radius:50%;display:flex;align-items:center;justify-content:center;
    font:800 13px/1 system-ui,sans-serif;color:#3b3238;border:1px solid var(--ink);flex:none}
  .sl-av.ch{border-radius:7px}
  .sl-convo{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--app)}
  .sl-head{display:flex;gap:10px;align-items:center;padding:10px 16px;border-bottom:2px solid var(--line);background:#fff}
  body[data-skin="pocket"] .sl-head{border-bottom-width:1px}
  .sl-head h2{margin:0;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .sl-head .sl-sub{font-size:11px;color:var(--subtle)}
  .sl-head .sl-spacer{flex:1}
  .sl-log{flex:1;min-height:0;overflow:auto;padding:14px 16px;display:flex;flex-direction:column;gap:2px}
  .sl-foot{padding:8px 16px;border-top:1px solid var(--line);background:#fff;font-size:12px;color:var(--subtle);
    display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .sl-sep{align-self:center;font-size:11px;color:var(--subtle);margin:10px 0 4px;border:1px solid var(--line);
    border-radius:999px;padding:1px 10px;background:#fff}
  .sl-grp{display:flex;gap:8px;align-items:flex-end;margin-top:8px;max-width:86%}
  .sl-grp.mine{align-self:flex-end;flex-direction:row-reverse}
  .sl-grp.cont{margin-top:2px}
  .sl-bubbles{display:flex;flex-direction:column;gap:2px;min-width:0}
  .sl-grp.mine .sl-bubbles{align-items:flex-end}
  .sl-who{font-size:11px;color:var(--subtle);margin-bottom:2px}
  .sl-b{border:1px solid var(--line);border-radius:14px;padding:7px 11px;background:#fff;font-size:13px;
    line-height:1.55;white-space:pre-wrap;word-break:break-word;max-width:100%}
  .sl-grp.mine .sl-b{background:var(--accent);border-color:var(--accent)}
  .sl-b code{font:12px ui-monospace,monospace;background:var(--surface);border:1px solid var(--line);
    border-radius:3px;padding:0 3px}
  .sl-b pre{white-space:pre-wrap;word-break:break-word;font:12px/1.5 ui-monospace,monospace;
    background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:6px 8px;margin:4px 0}
  .sl-b a{color:var(--ink)}
  .sl-mention{font-weight:800;background:var(--blue);border-radius:3px;padding:0 3px}
  .sl-edited{font-size:10px;color:var(--subtle)}
  .sl-time{font-size:10px;color:var(--subtle);flex:none;padding-bottom:3px}
  .sl-react{display:flex;gap:5px;flex-wrap:wrap;margin-top:3px}
  .sl-react span{font-size:11px;border:1px solid var(--line);border-radius:999px;padding:0 7px;background:#fff}
  .sl-file,.sl-unfurl{margin-top:4px;border:1px solid var(--line);border-radius:6px;padding:5px 8px;
    font-size:11px;background:var(--surface)}
  .sl-unfurl b{display:block;font-size:12px}
  .sl-thread{margin-top:4px;align-self:flex-start;font-size:11px;font-weight:700;border:1px solid var(--ink);
    border-radius:999px;padding:2px 10px;background:#fff}
  .sl-thread.unread{background:var(--accent)}
  /* 串是**第三欄**（§3.2）：夠寬時滑出來，窄的時候蓋掉對話欄並留「← 回對話」。
     它住在 .msgs-view 裡，所以永遠不會蓋到任務動態那一格或右欄終端。 */
  body[data-view="msgs"][data-thread="open"] .msgs-view{grid-template-columns:300px minmax(0,1fr) 340px}
  .sl-panel{border-left:2px solid var(--line);background:#fff;min-width:0;overflow:auto;padding:12px 14px}
  @media(max-width:1180px){
    body[data-view="msgs"][data-thread="open"] .msgs-view{grid-template-columns:300px minmax(0,1fr)}
    body[data-thread="open"] .sl-convo{display:none}
  }
  .sl-empty{color:var(--subtle);font-size:12px;padding:24px 16px;text-align:center}
  /* 螢幕閱讀器專用：紅點是 aria-hidden 的圖形，未讀數要有一份唸得出來的（§3.7） */
  .sl-sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;
    clip-path:inset(50%);white-space:nowrap;border:0}
  .sl-note{font-size:11px;color:var(--subtle)}
  .sl-note.bad{color:var(--danger)}
  .sl-manage{border-top:1px solid var(--line);padding:10px 12px;font-size:12px}
  .sl-manage summary{cursor:pointer;font-weight:700}
  .sl-manage label{display:flex;gap:7px;align-items:center;margin:5px 0;word-break:break-all}
  .sl-token{display:flex;gap:6px;margin:6px 0 2px;flex-wrap:wrap}
  .sl-token input{flex:1;min-width:0;border:2px solid var(--line);border-radius:4px;padding:6px 8px;
    font:12px ui-monospace,monospace}
  .sl-msg{font-size:11px;padding:6px 12px;background:var(--surface);border-bottom:1px solid var(--line)}
  .sl-back{display:none}
  /* ≤760px：列表全螢幕 → 對話全螢幕（同 #detail 的退化，§3.5）。
     停靠視窗在手機上不存在——那是 P2，這裡本來就沒有。 */
  @media(max-width:760px){
    body[data-view="msgs"] .msgs-view{display:flex;flex-direction:column;order:1;min-height:70dvh}
    .sl-list{border-right:0}
    .sl-back{display:inline-flex}
    body[data-msgs="convo"] .sl-list{display:none}
    body[data-msgs="list"] .sl-convo{display:none}
    .sl-grp{max-width:96%}
  }`;

  /* ── mrkdwn ────────────────────────────────────────────────────────────
     ⚠️ 改這裡之前先讀檔頭那段。**第一行一定是 esc()**，之後每一條 replace 都只認
     實體化後的 `&lt;…&gt;`／反引號／星號。tests/panel-slack-xss-browser.cjs 會把
     PANEL-XSS-AUDIT.md §4 的 payload 餵進來，兩道斷言（沒執行、原樣顯示）都要過。 */
  function mrkdwn(text, names){
    let s = esc(text);
    /* 圍籬先抽出來換成一把**這一次隨機產生**的標記，最後再放回去。
       用隨機標記而不是固定字串：固定的話，訊息裡直接打那個字串就能假造一個圍籬。 */
    const key = '⁣' + Math.random().toString(36).slice(2) + '⁣';
    const fences = [];
    s = s.replace(/```([\s\S]*?)```/g, (m, body) => {
      fences.push(body);
      return key + (fences.length - 1) + key;
    });
    s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    s = s.replace(/\*([^*\n]+)\*/g, '<b>$1</b>');
    s = s.replace(/\b_([^_\n]+)_\b/g, '<i>$1</i>');
    s = s.replace(/~([^~\n]+)~/g, '<s>$1</s>');
    /* `<…>` 的內容不能含 `>`，所以「一路吃到第一個 &gt;」就是 Slack 的文法。
       認不得的形狀原樣還回去（那正是斷言 (b) 要的）。 */
    s = s.replace(/&lt;((?:(?!&gt;).)*)&gt;/g, (m, inner) => token_(m, inner, names));
    return s.replace(new RegExp(key + '(\\d+)' + key, 'g'), (m, i) => '<pre>' + fences[Number(i)] + '</pre>');
  }

  /* `inner` 已經是 esc() 過的文字，所以放進屬性或內容都安全。
     names 是 /api/slack/* 回來的顯示名——**外部資料**，插進去之前要再 esc()。 */
  function token_(whole, inner, names){
    if (inner.charAt(0) === '@'){
      const uid = inner.slice(1).split('|')[0];
      if (!U_RE.test(uid)) return whole;
      const name = (names && names[uid]) || uid;
      return '<span class="sl-mention">@' + esc(name) + '</span>';
    }
    if (inner.charAt(0) === '#'){
      const parts = inner.slice(1).split('|');
      if (!CH_RE.test(parts[0])) return whole;
      return '<span class="sl-mention">#' + (parts[1] || parts[0]) + '</span>';
    }
    if (inner.charAt(0) === '!'){
      const what = inner.slice(1).split('^')[0].split('|')[0];
      /* @here／@channel／@everyone 變成**純文字**，不是連結也不是按鈕——
         面板上按不出任何通知，畫成可按的東西就是在假裝。 */
      if (what === 'here' || what === 'channel' || what === 'everyone') return '@' + what;
      /* `<!subteam^S123|@group>`：有標籤就畫標籤（已 esc 過），沒有就原樣顯示。 */
      const label = inner.split('|')[1];
      if (!label) return whole;
      return '<span class="sl-mention">@' + label.replace(/^@/, '') + '</span>';
    }
    /* 連結：**只准 https://**（比 js/external.js 的 httpUrl() 再緊一格，§2.6）。
       inner 是 esc() 過的，所以裡面不可能有能跳出 href="…" 的字元。 */
    const m = /^(https:\/\/[^|\s]+)(?:\|([\s\S]*))?$/.exec(inner);
    if (!m) return whole;
    return '<a href="' + m[1] + '" target="_blank" rel="noopener noreferrer" data-external>'
      + (m[2] || m[1]) + '</a>';
  }

  /* ── 頭像與時間 ───────────────────────────────────────────────────── */
  function initial(name){
    const arr = Array.from(String(name || '?').trim());
    return arr.length ? arr[0] : '?';
  }
  function hue(id){
    let h = 0;
    const s = String(id || '');
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
    return h;
  }
  function avatar(id, name, kind){
    const cls = (kind === 'channel' || kind === 'private') ? 'sl-av ch' : 'sl-av';
    const label = (kind === 'channel' || kind === 'private') ? '#' : initial(name);
    return '<span class="' + cls + '" style="background:hsl(' + hue(id) + ' 46% 86%)" aria-hidden="true">'
      + esc(label) + '</span>';
  }
  const at = ts => new Date(Number(String(ts).split('.')[0]) * 1000);
  function shortTime(ts){
    if (!TS_RE.test(String(ts))) return '';
    const d = at(ts), now = new Date(), mins = Math.round((now - d) / 60000);
    if (mins < 1) return '剛剛';
    if (mins < 60) return mins + ' 分';
    if (d.toDateString() === now.toDateString()) return Math.round(mins / 60) + ' 時';
    const y = new Date(now.getTime() - 86400000);
    if (d.toDateString() === y.toDateString()) return '昨天';
    return (d.getMonth() + 1) + '/' + d.getDate();
  }
  const clock = ts => at(ts).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  const full = ts => TS_RE.test(String(ts)) ? at(ts).toLocaleString() : '';
  const daySep = ts => at(ts).toLocaleDateString() + ' ' + clock(ts);

  /* ── API ──────────────────────────────────────────────────────────── */
  async function get(path){
    const r = await fetch(path, {headers: {'Accept': 'application/json'}});
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.error || ('HTTP ' + r.status));
    return body;
  }
  async function post(action, body){
    MSG = '送出中…';
    render();
    try {
      const r = await fetch('/api/slack/' + action, {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': token()},
        body: JSON.stringify(body || {})});
      const out = await r.json().catch(() => ({}));
      MSG = out.message || (r.ok ? '好了' : 'HTTP ' + r.status);
    } catch (e){
      MSG = '送不出去：' + e.message;
    }
    await refresh();
  }

  async function refresh(){
    try {
      DATA = await get('/api/slack/conversations');
      ERR = DATA.error || '';
    } catch (e){
      ERR = e.message; DATA = null;
    }
    if (CUR){
      try { CONVO = await get('/api/slack/history?channel=' + encodeURIComponent(CUR)); }
      catch (e){ CONVO = null; ERR = e.message; }
    }
    render();
  }

  /* ── 列表 ─────────────────────────────────────────────────────────── */
  function visible(){
    if (!DATA) return [];
    const q = (document.getElementById('sl-search') || {}).value || '';
    const needle = q.trim().toLowerCase();
    return (DATA.conversations || []).filter(c => {
      if (FILTER === 'mention' && !c.mention) return false;
      if (FILTER === 'dm' && c.kind !== 'im' && c.kind !== 'mpim') return false;
      if (FILTER === 'channel' && (c.kind === 'im' || c.kind === 'mpim')) return false;
      if (!c.watched && !MANAGE) return false;
      if (!needle) return true;
      return (c.name + ' ' + c.preview).toLowerCase().indexOf(needle) >= 0;
    });
  }

  function rowHtml(c){
    const cls = ['sl-row'];
    if (c.unread && !c.muted) cls.push('unread');
    if (c.muted) cls.push('muted');
    return '<li><button class="' + cls.join(' ') + '" data-sl-open="' + esc(c.id) + '"'
      + (c.id === CUR ? ' aria-current="true"' : '') + '>'
      + avatar(c.id, c.name, c.kind)
      + '<span style="min-width:0">'
      + '<span class="sl-name">' + esc(c.name)
      + (c.mention ? '<span class="sl-at">@你</span>' : '')
      + (c.muted ? '<span class="sl-note">（靜音）</span>' : '')
      + '</span>'
      + '<span class="sl-prev">' + esc(String(c.preview || '').slice(0, PREVIEW_MAX)) + '</span>'
      + '</span>'
      + '<span class="sl-right"><span title="' + esc(full(c.last_ts)) + '">' + esc(shortTime(c.last_ts)) + '</span>'
      + (c.unread && !c.muted ? '<span class="sl-dot" aria-hidden="true"></span>'
        + '<span class="sl-sr">面板未讀 ' + c.unread + '</span>' : '')
      + '</span></button></li>';
  }

  function listHtml(){
    const rows = visible();
    const dm = rows.filter(c => c.kind === 'im' || c.kind === 'mpim' || c.mention);
    const ch = rows.filter(c => dm.indexOf(c) < 0);
    let out = '<ul class="sl-rows" id="sl-rows">';
    if (dm.length) out += '<li class="sl-section">@我 與 DM</li>' + dm.map(rowHtml).join('');
    if (ch.length) out += '<li class="sl-section">頻道</li>' + ch.map(rowHtml).join('');
    if (!rows.length) out += '<li class="sl-empty">沒有符合的對話。要看哪些對話在下面「管理要看的對話」裡勾。</li>';
    return out + '</ul>' + manageHtml();
  }

  function manageHtml(){
    if (!DATA) return '';
    const all = DATA.conversations || [];
    const rows = all.map(c => '<label><input type="checkbox" data-sl-watch="' + esc(c.id) + '"'
      + (c.watched ? ' checked' : '') + '> ' + esc(c.name)
      + ' <span class="sl-note">' + esc(c.kind) + '</span></label>').join('');
    const tokenBox = isLocal() ? '<form class="sl-token" data-sl-form="token">'
      + '<input id="sl-token-input" type="password" autocomplete="off" placeholder="貼上 user token（xoxp-…）"'
      + ' aria-label="Slack user token">'
      + '<button type="submit">存入</button>'
      + '<button type="button" data-sl-clear="1">清除</button></form>'
      + '<p class="sl-note">存進 ~/.cat-cafe-panel/slack-token（600）。面板不會回印它，也不會寫進頁面。</p>' : '';
    return '<details class="sl-manage"' + (MANAGE ? ' open' : '') + ' id="sl-manage">'
      + '<summary>管理要看的對話（' + (DATA.watch || []).length + '／' + (DATA.watch_max || 20) + '）</summary>'
      + '<p class="sl-note">沒勾的不輪詢、也讀不到。上限 ' + (DATA.watch_max || 20)
      + ' 個是為了把每分鐘的呼叫數壓在 Slack 的 Tier 3（50+/分）之內。</p>'
      + (rows || '<p class="sl-note">還沒抓到對話清單。' + (DATA.token && DATA.token.configured
        ? '下一輪會有。' : '先放 token。') + '</p>')
      + tokenBox
      + '<p class="sl-note">' + esc(statusLine()) + '</p>'
      + '</details>';
  }

  function statusLine(){
    if (!DATA) return '';
    const lr = DATA.last_round || {};
    const bits = [];
    if (DATA.token && DATA.token.from) bits.push('token 來自 ' + DATA.token.from);
    if (lr.finished_at) bits.push('最後同步 ' + lr.finished_at + '（' + (lr.calls || 0) + ' 次呼叫）');
    if (DATA.interval_s) bits.push('每 ' + DATA.interval_s + ' 秒一輪');
    (DATA.cooldown || []).forEach(c => bits.push(c.method + ' 退避中 ' + c.seconds + ' 秒'));
    (lr.errors || []).forEach(e => bits.push('⚠ ' + e));
    return bits.join(' · ');
  }

  /* ── 對話 ─────────────────────────────────────────────────────────── */
  function bubbleHtml(m, names){
    let out = '<div class="sl-b">' + mrkdwn(m.text, names)
      + (m.edited ? ' <span class="sl-edited">（已編輯）</span>' : '') + '</div>';
    (m.unfurls || []).forEach(u => {
      out += '<div class="sl-unfurl">' + (u.title ? '<b>' + esc(u.title) + '</b>' : '')
        + (u.service ? '<span class="sl-note">' + esc(u.service) + '</span> ' : '')
        + esc(u.text) + '</div>';
    });
    (m.files || []).forEach(f => {
      /* 只有檔名與大小。`url_private` 要 Bearer token（§2.7-9），伺服器根本沒送。 */
      out += '<div class="sl-file">📎 ' + esc(f.name) + ' · ' + esc(size(f.size))
        + ' <span class="sl-note">（在 Slack 開啟才看得到內容）</span></div>';
    });
    if ((m.reactions || []).length){
      out += '<div class="sl-react">' + m.reactions.map(r =>
        '<span>:' + esc(r.name) + ': ' + esc(String(r.count)) + '</span>').join('') + '</div>';
    }
    if (m.reply_count > 0 && m.thread_ts === m.ts){
      out += '<button class="sl-thread" data-sl-thread="' + esc(m.ts) + '">💬 '
        + esc(String(m.reply_count)) + ' 則回覆'
        + (m.latest_reply ? ' · 最後 ' + esc(clock(m.latest_reply)) : '') + '</button>';
    }
    return out;
  }

  function size(n){
    const b = Number(n) || 0;
    return b < 1024 ? b + ' B' : (b < 1048576 ? Math.round(b / 1024) + ' KB' : (b / 1048576).toFixed(1) + ' MB');
  }

  /* 先把訊息切成「時間分隔」與「同一人的一組」，再畫。
     切完再畫（而不是邊畫邊把上一段 HTML 剪掉）是刻意的——字串上的 replace 會被
     訊息內文影響，而訊息內文是外人寫得進來的。分組只看數字與 id。 */
  function groups(messages){
    const mergeGap = (CONVO && CONVO.merge_gap_s) || 300;
    const dayGap = (CONVO && CONVO.day_gap_s) || 1800;
    const out = [];
    let cur = null, prev = null;
    (messages || []).forEach(m => {
      const gap = prev ? (Number(m.ts) - Number(prev.ts)) : Infinity;
      if (!prev || gap > dayGap || at(m.ts).toDateString() !== at(prev.ts).toDateString()){
        out.push({sep: m.ts});
        cur = null;
      }
      if (!(cur && cur.user === m.user && cur.mine === m.mine
            && (Number(m.ts) - Number(cur.last)) <= mergeGap)){
        cur = {user: m.user, bot: m.bot, name: m.name, mine: m.mine, ts: m.ts, last: m.ts, items: []};
        out.push(cur);
      }
      cur.items.push(m);
      cur.last = m.ts;
      prev = m;
    });
    return out;
  }

  function logHtml(messages, names, seen){
    const parts = groups(messages).map(g => {
      if (g.sep) return '<div class="sl-sep">' + esc(daySep(g.sep)) + '</div>';
      const unread = seen && g.last > seen;
      return '<div class="sl-grp' + (g.mine ? ' mine' : '') + '">'
        + (g.mine ? '' : avatar(g.user || g.bot, g.name, 'user'))
        + '<span class="sl-time" title="' + esc(full(g.ts)) + '">' + esc(clock(g.ts)) + '</span>'
        + '<div class="sl-bubbles">'
        + (g.mine ? '' : '<span class="sl-who">' + esc(g.name)
          + (unread ? ' <span class="sl-dot" aria-hidden="true"></span>' : '') + '</span>')
        + g.items.map(m => bubbleHtml(m, names)).join('')
        + '</div></div>';
    });
    return parts.join('') || '<p class="sl-empty">還沒有抓到訊息。面板每 '
      + ((DATA && DATA.interval_s) || 60) + ' 秒抓一次，剛勾選的對話要等下一輪。</p>';
  }

  function names(){
    const out = {};
    ((CONVO && CONVO.messages) || []).forEach(m => { if (m.user) out[m.user] = m.name; });
    if (DATA && DATA.me && DATA.me.id) out[DATA.me.id] = DATA.me.name || '你';
    return out;
  }

  function convoHtml(){
    if (!CUR) return '<div class="sl-convo"><p class="sl-empty">左邊挑一個對話。</p></div>';
    const row = ((DATA && DATA.conversations) || []).find(c => c.id === CUR) || {id: CUR, name: CUR, kind: 'channel'};
    const nm = names();
    const link = 'https://slack.com/app_redirect?channel=' + encodeURIComponent(CUR);
    let out = '<div class="sl-convo">'
      + '<div class="sl-head">'
      + '<button class="sl-back icon-button" data-sl-back="1" aria-label="回訊息列表">←</button>'
      + avatar(row.id, row.name, row.kind)
      + '<span style="min-width:0"><h2>' + esc(row.name) + '</h2>'
      + '<span class="sl-sub">' + esc(kindName(row.kind)) + ' · 面板未讀 ' + (row.unread || 0) + '</span></span>'
      + '<span class="sl-spacer"></span>'
      + '<button data-sl-read="1">標為已讀（僅面板）</button>'
      + '<a href="' + link + '" target="_blank" rel="noopener noreferrer" data-external>在 Slack 開啟 ↗</a>'
      + '</div>';
    if (CONVO && CONVO.messages && CONVO.messages.length){
      out += '<div class="sl-foot"><button data-sl-older="1">↑ 載入更早</button>'
        + '<span class="sl-note">記憶體裡有 ' + CONVO.messages.length + ' 則（不寫磁碟）</span></div>';
    }
    out += '<div class="sl-log" id="sl-log" role="log" aria-live="polite" aria-label="' + esc(row.name) + ' 的訊息">'
      + logHtml((CONVO && CONVO.messages) || [], nm, (CONVO && CONVO.seen_ts) || '')
      + '</div>';
    out += '<div class="sl-foot">唯讀（P1）· 要回覆請按上面的「在 Slack 開啟 ↗」</div></div>';
    if (THREAD) out += threadHtml(nm);
    return out;
  }

  function kindName(kind){
    return {im: 'DM', mpim: '群組 DM', private: '私人頻道', channel: '頻道'}[kind] || '頻道';
  }

  function threadHtml(nm){
    return '<div class="sl-panel" id="sl-thread" role="group" aria-labelledby="sl-thread-title" tabindex="-1">'
      + '<div class="sl-head" style="padding:0 0 8px;border:0"><h2 id="sl-thread-title">串（'
      + ((THREAD.messages || []).length) + ' 則）</h2><span class="sl-spacer"></span>'
      + '<button data-sl-thread-close="1">← 回對話</button></div>'
      + (THREAD.error ? '<p class="sl-note bad">' + esc(THREAD.error) + '</p>' : '')
      + '<div class="sl-log" style="padding:0">' + logHtml(THREAD.messages || [], nm, '') + '</div></div>';
  }

  /* ── 畫 ───────────────────────────────────────────────────────────── */
  function render(){
    const host = document.getElementById('msgs-view');
    if (!host) return;
    if (THREAD) document.body.dataset.thread = 'open';
    else delete document.body.dataset.thread;
    const focus = document.activeElement && document.activeElement.dataset
      ? document.activeElement.dataset.slOpen : null;
    const scroll = (document.getElementById('sl-log') || {}).scrollTop;
    const atBottom = bottomed();
    const q = (document.getElementById('sl-search') || {}).value || '';
    host.innerHTML = '<div class="sl-list">'
      + '<div class="sl-list-head"><h2>訊息 <span class="sl-note">（面板未讀）</span></h2>'
      + '<input id="sl-search" class="sl-search" type="search" placeholder="搜尋已載入的對話與訊息"'
      + ' aria-label="搜尋已載入的對話與訊息" value="' + esc(q) + '">'
      + '<div class="sl-filters segmented" role="group" aria-label="訊息篩選">'
      + ['all:全部', 'mention:@我', 'dm:DM', 'channel:頻道'].map(x => {
        const k = x.split(':')[0];
        return '<button data-sl-filter="' + k + '" aria-pressed="' + (FILTER === k) + '">'
          + esc(x.split(':')[1]) + '</button>';
      }).join('')
      + '</div></div>'
      + (ERR ? '<p class="sl-msg sl-note bad">' + esc(ERR) + '</p>' : '')
      + (MSG ? '<p class="sl-msg" role="status">' + esc(MSG) + '</p>' : '')
      + listHtml()
      + '</div>' + convoHtml();
    badge();
    if (q) document.getElementById('sl-search').value = q;
    if (focus){
      const back = host.querySelector('[data-sl-open="' + focus + '"]');
      if (back) back.focus({preventScroll: true});
    }
    const log = document.getElementById('sl-log');
    if (log) log.scrollTop = atBottom ? log.scrollHeight : (scroll || log.scrollHeight);
    announce();
  }

  function bottomed(){
    const log = document.getElementById('sl-log');
    if (!log) return true;
    return log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  }

  /* §3.7：aria-live 只在「正在看的對話」有新訊息時播報。背景對話不播——
     不然每一輪都會唸一次，螢幕閱讀器的使用者會被淹沒。 */
  function announce(){
    const msgs = (CONVO && CONVO.messages) || [];
    const last = msgs.length ? msgs[msgs.length - 1].ts : '';
    LAST_TS = last;
  }

  function badge(){
    const el = document.getElementById('nav-msgs');
    if (!el) return;
    const n = DATA ? (DATA.unread || 0) : 0;
    el.textContent = n ? String(n) : '–';
    el.title = n ? ('面板未讀 ' + n + ' 則（不跟 Slack 用戶端同步）') : '沒有面板未讀';
  }

  /* ── 事件（全部掛在自己的容器上，不碰 document 的按鍵）──────────────── */
  function onClick(e){
    const t = e.target;
    const open = t.closest('[data-sl-open]');
    if (open){ select(open.dataset.slOpen); return; }
    const f = t.closest('[data-sl-filter]');
    if (f){ FILTER = f.dataset.slFilter; render(); return; }
    if (t.closest('[data-sl-back]')){ document.body.dataset.msgs = 'list'; render(); return; }
    if (t.closest('[data-sl-read]')){ post('read', {channel: CUR}); return; }
    if (t.closest('[data-sl-older]')){ older(); return; }
    if (t.closest('[data-sl-clear]')){ post('token', {token: ''}); return; }
    const th = t.closest('[data-sl-thread]');
    if (th){ openThread(th.dataset.slThread); return; }
    if (t.closest('[data-sl-thread-close]')){ closeThread(); return; }
  }

  function onChange(e){
    const box = e.target.closest('[data-sl-watch]');
    if (box) post('watch', {channel: box.dataset.slWatch, on: !!box.checked});
  }

  /* ↑／↓ 在列之間移動、Enter 開啟。**掛在列表上**，不是 document 上——
     全域鍵會跟右欄終端搶（§3.7 最後一列）。 */
  function onKey(e){
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const rows = [...document.querySelectorAll('#sl-rows [data-sl-open]')];
    const i = rows.indexOf(document.activeElement);
    if (i < 0) return;
    const next = rows[i + (e.key === 'ArrowDown' ? 1 : -1)];
    if (!next) return;
    e.preventDefault();
    next.focus();
  }

  function select(id){
    if (!CH_RE.test(String(id))) return;
    CUR = id;
    CONVO = null;
    THREAD = null;
    document.body.dataset.msgs = 'convo';
    refresh();
  }

  async function older(){
    const msgs = (CONVO && CONVO.messages) || [];
    if (!msgs.length) return;
    MSG = '載入更早…';
    render();
    try {
      CONVO = await get('/api/slack/history?channel=' + encodeURIComponent(CUR)
        + '&before=' + encodeURIComponent(msgs[0].ts));
      MSG = CONVO.error || '';
    } catch (e){ MSG = e.message; }
    render();
  }

  async function openThread(ts){
    if (!TS_RE.test(String(ts))) return;
    THREAD = {ts: ts, messages: [], error: ''};
    render();
    try {
      const out = await get('/api/slack/replies?channel=' + encodeURIComponent(CUR)
        + '&ts=' + encodeURIComponent(ts));
      THREAD = {ts: ts, messages: out.messages || [], error: out.error || ''};
    } catch (e){ THREAD = {ts: ts, messages: [], error: e.message}; }
    render();
    const panel = document.getElementById('sl-thread');
    if (panel) panel.focus({preventScroll: true});
  }

  function closeThread(){
    const ts = THREAD && THREAD.ts;
    THREAD = null;
    render();
    /* §3.7：關閉後把焦點還給開它的那顆膠囊 */
    const pill = ts && document.querySelector('[data-sl-thread="' + ts + '"]');
    if (pill) pill.focus({preventScroll: true});
  }

  /* Esc 只在串裡有作用，而且掛在串自己身上——不搶右欄終端的按鍵 */
  function onHostKeydown(e){
    if (e.key === 'Escape' && THREAD && e.target.closest && e.target.closest('#sl-thread')){
      e.stopPropagation();
      closeThread();
    }
  }

  /* ── 啟動 ─────────────────────────────────────────────────────────── */
  async function boot(){
    const style = document.createElement('style');
    style.id = 'slack-style';
    style.textContent = CSS;
    document.head.appendChild(style);

    const host = document.getElementById('msgs-view');
    const nav = document.querySelector('[data-view-select="msgs"]');
    if (!host || !nav) return;
    /* 沒開（PANEL_SLACK 沒設）或遠端層：**把那顆按鈕整個拿掉，而且一個請求都不發**。
       畫一顆按了會壞的按鈕比沒有那顆按鈕糟；而「先打一次看看會不會 404」會在
       console 留下一條紅字，tests/right-term-browser.cjs 的「面板頁全程沒有 JS 錯誤」
       會因此變紅（2026-09-16 實測撞到，所以才有 data-slack 這個旗標）。 */
    if (document.body.dataset.slack !== '1'){
      nav.remove();
      host.remove();
      return;
    }
    try {
      DATA = await get('/api/slack/conversations');
    } catch (e){
      nav.remove();
      host.remove();
      return;
    }
    nav.hidden = false;
    document.body.dataset.msgs = 'list';
    host.addEventListener('click', onClick);
    host.addEventListener('change', onChange);
    host.addEventListener('keydown', onKey);
    host.addEventListener('keydown', onHostKeydown);
    host.addEventListener('input', e => { if (e.target.id === 'sl-search') render(); });
    host.addEventListener('toggle', e => { if (e.target.id === 'sl-manage') MANAGE = e.target.open; }, true);
    host.addEventListener('submit', e => {
      if (!e.target.matches('[data-sl-form="token"]')) return;
      e.preventDefault();
      const input = document.getElementById('sl-token-input');
      const value = input ? input.value.trim() : '';
      if (input) input.value = '';                 // 送出即清空，不留在 DOM 裡
      if (value) post('token', {token: value});
    });
    render();
    timer = setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
    refresh();
  }

  window.PanelSlack = {mrkdwn: mrkdwn, boot: boot, refresh: refresh,
                       stop: () => clearInterval(timer)};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
