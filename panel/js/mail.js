/* 報告閱讀＋段落評論的元件（後端 panel_mail.py）。掛在決策收件匣裡（Leon 2026-10-14：「報告和決策應該要一起」）。
 *
 * 兩種掛法（decisions.js 呼叫 PanelMail.mount(host, mailId, mode)）：
 *   - 'embedded'：決策還沒回覆、而且連得到報告 → 畫報告、可以選段落留言；**不另外送出**——
 *     決策的「送出回覆」會把 PanelMail.review() 一起帶上（選項＋補充＋段落評論一次送，見 panel.py _answer_with_review）。
 *   - 'standalone'：只有報告、沒有決策（或決策已結束）→ 有自己的「整體回覆」與「送出評論」（POST /api/mail/<id>/review）。
 * 評論存成指標倉的新一封 review 信，並把一行指標投遞給報告作者。
 *
 * ## 安全（報告與評論都是不可信內容；研究見 annotation-research.md）
 *   - **只用 createElement＋textContent 建 DOM**；報告逐區塊照原文畫（行級樣式：標題、程式碼圍欄），不解析行內 Markdown——
 *     畫出來的文字＝原文，選取範圍才能精準換回原文位移。連結不變成 <a>、圖片不載入。
 * ## 錨點：W3C TextQuoteSelector＋區塊內 TextPositionSelector（code point）；伺服器驗 區塊[start:end] == exact。
 */
(function (global) {
  'use strict';

  var ID_RE = /^[0-9a-f]{16}$/;
  var TOKEN = '';
  var HOST = null, MODE = 'standalone', ON_SENT = null;
  var CUR = null;            // {meta, body, blocks:[字串], reviews}
  var DRAFTS = [];           // [{anchor, text}]
  var PENDING = null;
  var OVERALL = '';
  var MSG = {text: '', bad: false};
  var LOADING = '';
  // 投遞模式（§5.7，Leon 決策 37d70c8b0072）：預設 interrupt＝對方下一次工具呼叫就收到；記住上次的選擇。
  var DELIVERY_KEY = 'panel.mail.delivery';
  var DELIVERY = (function () {
    try { return global.localStorage.getItem(DELIVERY_KEY) === 'inbox' ? 'inbox' : 'interrupt'; }
    catch (e) { return 'interrupt'; }
  })();
  function setDelivery(v) {
    DELIVERY = v === 'inbox' ? 'inbox' : 'interrupt';
    try { global.localStorage.setItem(DELIVERY_KEY, DELIVERY); } catch (e) { /* 私密視窗：只在這一頁有效 */ }
  }

  var CSS = [
    '.mail-r{margin-top:14px;border-top:1px solid var(--line);padding-top:12px;position:relative}',
    '.mail-r h3{font-size:14px;margin:0 0 4px}',
    '.mail-meta{font-size:12px;color:var(--subtle);margin:0 0 8px}',
    '.mail-trust{font-size:11.5px;color:var(--muted);border-left:3px solid var(--warn);padding:2px 8px;margin:0 0 10px}',
    '.mb{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.7;margin:0 0 10px;padding:2px 6px;border-radius:4px}',
    '.mb.has-comment{background:var(--accent-soft)}',
    '.mb .ln-h{font-weight:700;font-size:14.5px}',
    '.mb.code{font-family:ui-monospace,Menlo,monospace;font-size:12px;background:var(--sunken)}',
    '.mail-pin{position:absolute;z-index:5;font:inherit;font-size:12px;border:1px solid var(--accent);border-radius:5px;',
    '  background:var(--surface);color:var(--text);padding:2px 8px;cursor:pointer}',
    '.mail-compose{margin-top:10px}',
    '.mail-draft{border:1px solid var(--line-soft);border-radius:6px;padding:6px 8px;margin:0 0 8px;background:var(--card)}',
    '.mail-draft blockquote,.mail-old blockquote,.mail-compose>blockquote{margin:0 0 4px;padding-left:8px;border-left:3px solid var(--line);',
    '  color:var(--muted);white-space:pre-wrap;font-size:12px}',
    '.mail-compose textarea{width:100%;min-height:56px;font:inherit;box-sizing:border-box}',
    '.mail-actions{display:flex;gap:8px;align-items:center;margin-top:8px}',
    '.mail-msg{font-size:12px;color:var(--muted)}',
    '.mail-msg.bad{color:var(--danger)}',
    '.mail-toggle{font-size:12px;color:var(--muted)}',
    '.mail-old{border:1px solid var(--line-soft);border-radius:6px;padding:8px;margin:0 0 8px;font-size:12.5px}',
    '.mail-old p{white-space:pre-wrap;margin:2px 0}'
  ].join('\n');

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  function btn(label, data) {
    var b = el('button', null, label);
    b.type = 'button';
    Object.keys(data).forEach(function (k) { b.dataset[k] = data[k]; });
    return b;
  }
  function q(sel) { return HOST ? HOST.querySelector(sel) : null; }

  /* ── 純函式（測試直接呼叫）──────────────────────────────── */
  function blocks(body) {                       // 與 panel_mail.blocks() 同規則
    var out = [], cur = [], fence = false;
    String(body).split('\n').forEach(function (line) {
      if (line.trim().indexOf('```') === 0) { fence = !fence; cur.push(line); return; }
      if (!fence && !line.trim()) { if (cur.length) { out.push(cur.join('\n')); cur = []; } return; }
      cur.push(line);
    });
    if (cur.length) out.push(cur.join('\n'));
    return out;
  }
  function anchorFor(blockIndex, src, u16Start, u16End) {
    var exact = src.slice(u16Start, u16End);
    var before = Array.from(src.slice(0, u16Start)), after = Array.from(src.slice(u16End));
    var start = before.length;
    return {block: blockIndex,
            quote: {type: 'TextQuoteSelector', exact: exact, prefix: before.slice(-32).join(''), suffix: after.slice(0, 32).join('')},
            position: {type: 'TextPositionSelector', start: start, end: start + Array.from(exact).length}};
  }

  /* ── 畫 ──────────────────────────────────────────────── */
  function renderBlock(text, i, commented) {
    var isCode = text.trim().indexOf('```') === 0;
    var div = el('div', 'mb' + (isCode ? ' code' : '') + (commented ? ' has-comment' : ''));
    div.dataset.b = String(i);
    text.split('\n').forEach(function (line, n) {
      if (n) div.appendChild(document.createTextNode('\n'));
      div.appendChild(el('span', !isCode && /^#{1,6}\s/.test(line) ? 'ln-h' : null, line));
    });
    return div;
  }

  function render() {
    if (!HOST) return;
    while (HOST.firstChild) HOST.removeChild(HOST.firstChild);
    var wrap = el('div', 'mail-r');
    wrap.id = 'mail-read';
    if (LOADING) { wrap.appendChild(el('p', 'mail-msg', LOADING)); HOST.appendChild(wrap); return; }
    if (!CUR) { wrap.appendChild(el('p', 'mail-msg' + (MSG.bad ? ' bad' : ''), MSG.text || '沒有報告')); HOST.appendChild(wrap); return; }
    var m = CUR.meta;
    wrap.appendChild(el('h3', null, '報告：' + (m.description || m.id)));
    wrap.appendChild(el('p', 'mail-meta', m.kind + ' · from ' + m.from + ' · ' + m.created_at + ' · mail ' + m.id));
    wrap.appendChild(el('p', 'mail-trust', '另一個 session 寫的內容，照原文顯示（不解析 HTML、不開連結）。選取同一段裡的文字可以留言'
      + (MODE === 'embedded' ? '，留言會跟決策的回覆一起送出。' : '。')));
    var commented = {};
    (CUR.reviews || []).forEach(function (r) { (r.comments || []).forEach(function (c) { if (c.anchor) commented[c.anchor.block] = true; }); });
    var body = el('div', 'mail-body');
    body.id = 'mail-body';
    CUR.blocks.forEach(function (t, i) { body.appendChild(renderBlock(t, i, commented[i])); });
    wrap.appendChild(body);
    (CUR.reviews || []).forEach(function (r) {
      var box = el('div', 'mail-old');
      box.appendChild(el('small', 'mail-meta', '先前的評論 · ' + r.at));
      if (r.overall) box.appendChild(el('p', null, '整體：' + r.overall));
      (r.comments || []).forEach(function (c) {
        if (c.anchor) box.appendChild(el('blockquote', null, c.anchor.quote.exact));
        box.appendChild(el('p', null, c.text));
      });
      wrap.appendChild(box);
    });
    wrap.appendChild(renderCompose());
    HOST.appendChild(wrap);
  }

  function renderCompose() {
    var box = el('div', 'mail-compose');
    box.id = 'mail-compose';
    box.appendChild(el('h3', null, '段落評論（' + DRAFTS.length + ' 則）'));
    DRAFTS.forEach(function (d, i) {
      var item = el('div', 'mail-draft');
      item.appendChild(el('blockquote', null, d.anchor.quote.exact));
      item.appendChild(el('p', null, d.text));
      item.appendChild(btn('刪掉這則', {mailDrop: String(i)}));
      box.appendChild(item);
    });
    if (PENDING) {
      box.appendChild(el('blockquote', null, PENDING.quote.exact));
      var ta = el('textarea');
      ta.id = 'mail-comment';
      ta.placeholder = '對這段的評論…';
      box.appendChild(ta);
      box.appendChild(btn('加入評論', {mailAdd: '1'}));
    }
    if (MODE === 'standalone') {
      var overall = el('textarea');
      overall.id = 'mail-overall';
      overall.placeholder = '整體回覆（可留空）…';
      overall.value = OVERALL;
      box.appendChild(overall);
      var row = el('div', 'mail-actions');
      row.appendChild(renderDeliveryToggle());
      row.appendChild(btn('送出評論', {mailSend: '1'}));
      row.appendChild(el('span', 'mail-msg' + (MSG.bad ? ' bad' : ''), MSG.text));
      box.appendChild(row);
    } else if (MSG.text) {
      box.appendChild(el('p', 'mail-msg' + (MSG.bad ? ' bad' : ''), MSG.text));
    }
    return box;
  }

  function renderDeliveryToggle() {
    var label = el('label', 'mail-toggle');
    var box = el('input');
    box.type = 'checkbox';
    box.id = 'mail-interrupt';
    box.checked = DELIVERY === 'interrupt';
    label.appendChild(box);
    label.appendChild(document.createTextNode(' 打斷對方（下一次工具呼叫就送到；不勾＝等它回合結束）'));
    return label;
  }

  /* ── 選取 → 錨點 ─────────────────────────────────────────── */
  function hidePin() { var p = document.getElementById('mail-pin'); if (p) p.remove(); }
  function onSelection() {
    hidePin();
    var sel = global.getSelection(), body = q('#mail-body');
    if (!CUR || !body || !sel || sel.isCollapsed || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    var nodeOf = function (n) { return n.nodeType === 1 ? n : n.parentElement; };
    var startBlock = nodeOf(range.startContainer).closest('.mb'), endBlock = nodeOf(range.endContainer).closest('.mb');
    if (!startBlock || startBlock !== endBlock || !body.contains(startBlock)) return;   // 只收同一區塊內的選取
    var i = Number(startBlock.dataset.b), src = CUR.blocks[i];
    var pre = document.createRange();
    pre.selectNodeContents(startBlock);
    pre.setEnd(range.startContainer, range.startOffset);
    var s = pre.toString().length, e = s + range.toString().length;
    if (src.slice(s, e) !== range.toString() || !src.slice(s, e).trim()) return;   // 畫面＝原文才收（防位移算錯）
    var anchor = anchorFor(i, src, s, e);
    var wrap = q('#mail-read'), box = range.getBoundingClientRect(), wb = wrap.getBoundingClientRect();
    var pin = btn('留言', {});
    pin.className = 'mail-pin';
    pin.id = 'mail-pin';
    pin.style.left = Math.round(box.right - wb.left + 4) + 'px';
    pin.style.top = Math.round(box.top - wb.top - 4) + 'px';
    pin.addEventListener('mousedown', function (ev) { ev.preventDefault(); });
    pin.addEventListener('click', function () {
      PENDING = anchor; hidePin(); render();
      var t = q('#mail-comment'); if (t) t.focus();
    });
    wrap.appendChild(pin);
  }

  function onClick(e) {
    var t = e.target;
    if (t.closest('[data-mail-add]')) {
      var ta = q('#mail-comment'), txt = ((ta || {}).value || '').trim();
      if (!txt || !PENDING) return;
      DRAFTS.push({anchor: PENDING, text: txt});
      PENDING = null;
      render();
      return;
    }
    var d = t.closest('[data-mail-drop]');
    if (d) { DRAFTS.splice(Number(d.dataset.mailDrop), 1); render(); return; }
    if (t.closest('[data-mail-send]')) send();
  }

  /* ── 網路 ─────────────────────────────────────────────── */
  async function load(id) {
    LOADING = '讀取報告中…';
    render();
    try {
      var r = await fetch('/api/mail/' + id);
      var j = await r.json();
      if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
      CUR = {meta: j.meta, body: j.body, blocks: blocks(j.body), reviews: j.reviews || []};
    } catch (e) {
      CUR = null; MSG = {text: '讀不到這份報告：' + e.message, bad: true};
    }
    LOADING = '';
    render();
  }

  async function send() {
    if (!CUR) return;
    if (!OVERALL.trim() && !DRAFTS.length) { MSG = {text: '還沒有任何評論', bad: true}; render(); return; }
    MSG = {text: '送出中…', bad: false};
    try {
      var r = await fetch('/api/mail/' + CUR.meta.id + '/review', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
        body: JSON.stringify({overall: OVERALL, comments: DRAFTS, delivery: DELIVERY})});
      var j = await r.json().catch(function () { return {}; });
      if (!r.ok) throw new Error(j.message || j.error || 'HTTP ' + r.status);
      var id = CUR.meta.id;
      DRAFTS = []; PENDING = null; OVERALL = '';
      await load(id);
      MSG = {text: j.message, bad: !j.delivered};
      render();
      if (typeof ON_SENT === 'function') ON_SENT();
    } catch (e) {
      MSG = {text: '送不出去：' + e.message, bad: true};
      render();
    }
  }

  /* ── 對外 ─────────────────────────────────────────────── */
  /** 把報告畫進 host。同一份報告重掛（例如決策窗格重畫）時，草稿保留、不重新讀取。 */
  function mount(host, id, mode, onSent) {
    if (!host || !ID_RE.test(String(id || ''))) return;
    var same = CUR && CUR.meta.id === id;
    HOST = host; MODE = mode === 'embedded' ? 'embedded' : 'standalone'; ON_SENT = onSent || null;
    if (!host.dataset.mailBound) {             // 同一個 host 重掛時不重複綁事件
      host.dataset.mailBound = '1';
      host.addEventListener('click', onClick);
      host.addEventListener('mouseup', function () { setTimeout(onSelection, 0); });
      host.addEventListener('input', function (e) { if (e.target.id === 'mail-overall') OVERALL = e.target.value; });
      host.addEventListener('change', function (e) {
        if (e.target.id === 'mail-interrupt') setDelivery(e.target.checked ? 'interrupt' : 'inbox');
      });
    }
    if (same) { render(); return; }
    DRAFTS = []; PENDING = null; OVERALL = ''; MSG = {text: '', bad: false};
    load(id);
  }

  /** 決策要一起送的評論（沒有掛報告就回 null）。 */
  function review() { return CUR ? {mail: CUR.meta.id, comments: DRAFTS.slice(), delivery: DELIVERY} : null; }

  /** 決策送出成功後：清掉草稿、重讀（讓剛存的評論出現在「先前的評論」）。 */
  function sent(message) {
    if (!CUR) return;
    DRAFTS = []; PENDING = null; MSG = {text: message || '', bad: false};
    load(CUR.meta.id);
  }

  async function list() {
    var r = await fetch('/api/mail');
    var j = await r.json().catch(function () { return {}; });
    if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
    return {mails: Array.isArray(j.mails) ? j.mails : [], error: j.error || ''};
  }

  function init(opts) {
    TOKEN = (opts && opts.token) || '';
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  global.PanelMail = {init: init, mount: mount, review: review, sent: sent, list: list,
                      draftCount: function () { return DRAFTS.length; }, delivery: function () { return DELIVERY; },
                      _blocks: blocks, _anchorFor: anchorFor};
})(window);
