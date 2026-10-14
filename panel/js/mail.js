/* 報告檢視：指標倉（orch-mail）＋段落評論（Leon 決策 f0e11233ad54；後端見 panel_mail.py）。
 *
 * 像在 plan mode 裡標註計畫：選取報告裡的任一段文字 →「留言」；也可以只寫「整體回覆」。
 * 按「送出評論」後，評論存成倉庫裡的**新一封** review 信，並把**一行指標**投遞給寫報告的 session。
 *
 * ## 安全（報告與評論都是別的 session／人寫的不可信內容；研究見 annotation-research.md）
 *   - 這個檢視**只用 createElement＋textContent 建 DOM**，不把任何不可信字串放進 innerHTML。
 *   - 報告逐區塊「照原文」畫（行級樣式：標題、程式碼圍欄），不解析行內 Markdown——
 *     畫出來的文字＝原文，所以選取範圍可以精準換回原文位移；`**粗體**` 會以原樣顯示，這是刻意的取捨。
 *   - 連結不變成 <a>（原文顯示）；圖片不載入。
 *
 * ## 錨點：W3C Web Annotation（TextQuoteSelector＋區塊內 TextPositionSelector，以 code point 計）
 *   區塊切法與 panel_mail.blocks() 相同（空行分段、``` 整段一塊）。伺服器會驗 區塊[start:end] == exact。
 */
(function (global) {
  'use strict';

  var ID_RE = /^[0-9a-f]{16}$/;
  var POLL_MS = 20000;
  var TOKEN = '';
  var LIST = [], LIST_ERR = '';
  var CUR = null;            // {meta, body, blocks:[字串], reviews}
  var DRAFTS = [];           // [{anchor|null, text}]
  var PENDING = null;        // 選取中、還沒寫評論的錨點
  var OVERALL = '';          // 整體回覆的草稿（重畫時不能丟）
  var MSG = {text: '', bad: false};

  var CSS = [
    '.mail-view{grid-area:main;display:none;min-width:0;min-height:0}',
    'body[data-view="mail"] .mail-view{display:grid;grid-template-columns:320px minmax(0,1fr)}',
    'body[data-view="mail"] .focus-view,body[data-view="mail"] .list-view{display:none}',
    '.mail-list{border-right:1px solid var(--line);overflow:auto;min-height:0;padding:12px 10px;background:var(--surface)}',
    '.mail-item{display:block;width:100%;text-align:left;border:1px solid var(--line-soft);border-radius:6px;background:var(--card);',
    '  color:var(--text);padding:8px 10px;margin:0 0 6px;cursor:pointer;font:inherit}',
    '.mail-item[aria-current="true"]{border-color:var(--accent);box-shadow:inset 3px 0 0 var(--accent)}',
    '.mail-item b{display:block;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.mail-item small{color:var(--subtle);font-size:11px}',
    '.mail-read{overflow:auto;min-height:0;padding:18px 24px;position:relative}',
    '.mail-meta{font-size:12px;color:var(--subtle);margin:0 0 10px}',
    '.mail-trust{font-size:11.5px;color:var(--muted);border-left:3px solid var(--warn);padding:2px 8px;margin:0 0 12px}',
    '.mb{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13.5px;line-height:1.7;margin:0 0 12px;padding:2px 6px;border-radius:4px}',
    '.mb.has-comment{background:var(--accent-soft)}',
    '.mb .ln-h{font-weight:700;font-size:15px}',
    '.mb.code{font-family:ui-monospace,Menlo,monospace;font-size:12px;background:var(--sunken)}',
    '.mail-pin{position:absolute;z-index:5;font:inherit;font-size:12px;border:1px solid var(--accent);border-radius:5px;',
    '  background:var(--surface);color:var(--text);padding:2px 8px;cursor:pointer}',
    '.mail-compose{border-top:1px solid var(--line);margin-top:16px;padding-top:12px}',
    '.mail-draft{border:1px solid var(--line-soft);border-radius:6px;padding:6px 8px;margin:0 0 8px;background:var(--card)}',
    '.mail-draft blockquote,.mail-old blockquote{margin:0 0 4px;padding-left:8px;border-left:3px solid var(--line);color:var(--muted);',
    '  white-space:pre-wrap;font-size:12px}',
    '.mail-compose textarea{width:100%;min-height:64px;font:inherit;box-sizing:border-box}',
    '.mail-actions{display:flex;gap:8px;align-items:center;margin-top:8px}',
    '.mail-actions button{font:inherit;font-size:12.5px;padding:3px 10px}',
    '.mail-msg{font-size:12px;color:var(--muted)}',
    '.mail-msg.bad{color:var(--danger)}',
    '.mail-old{border:1px solid var(--line-soft);border-radius:6px;padding:8px;margin:0 0 8px;font-size:12.5px}',
    '.mail-old p{white-space:pre-wrap;margin:2px 0}'
  ].join('\n');

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  function clear(n) { while (n && n.firstChild) n.removeChild(n.firstChild); }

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
  function cp(s) { return Array.from(s).length; }   // UTF-16 → code point 數
  function anchorFor(blockIndex, src, u16Start, u16End) {
    var exact = src.slice(u16Start, u16End);
    var before = Array.from(src.slice(0, u16Start)), after = Array.from(src.slice(u16End));
    var start = before.length;
    return {block: blockIndex,
            quote: {type: 'TextQuoteSelector', exact: exact,
                    prefix: before.slice(-32).join(''), suffix: after.slice(0, 32).join('')},
            position: {type: 'TextPositionSelector', start: start, end: start + cp(exact)}};
  }

  /* ── 畫 ──────────────────────────────────────────────── */
  function renderList() {
    var host = $('mail-list');
    if (!host) return;
    clear(host);
    host.appendChild(el('h2', null, '報告'));
    if (LIST_ERR) host.appendChild(el('p', 'mail-msg bad', LIST_ERR));
    LIST.forEach(function (m) {
      if (!ID_RE.test(m.id)) return;
      var b = el('button', 'mail-item');
      b.type = 'button';
      b.dataset.mailOpen = m.id;
      b.setAttribute('aria-current', String(!!(CUR && CUR.meta.id === m.id)));
      b.appendChild(el('b', null, m.description || m.id));
      b.appendChild(el('small', null, (m.kind || '') + ' · from ' + (m.from || '?') + ' · ' + String(m.created_at || '').slice(0, 16)
        + (m.reviews ? ' · 已評論 ' + m.reviews : '')));
      host.appendChild(b);
    });
    var nav = $('nav-mail');
    if (nav) nav.textContent = String(LIST.length);
  }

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

  function renderReader() {
    var host = $('mail-read');
    if (!host) return;
    clear(host);
    if (!CUR) { host.appendChild(el('p', 'mail-msg', '從左邊選一份報告。')); return; }
    var m = CUR.meta;
    host.appendChild(el('h2', null, m.description || m.id));
    host.appendChild(el('p', 'mail-meta', m.kind + ' · from ' + m.from + ' → ' + m.to + ' · ' + m.created_at + ' · mail ' + m.id));
    host.appendChild(el('p', 'mail-trust', '這是另一個 session 寫的內容，照原文顯示（不解析 HTML、不開連結）。選取任一段文字可以留言。'));
    var commented = {};
    (CUR.reviews || []).forEach(function (r) {
      (r.comments || []).forEach(function (c) { if (c.anchor) commented[c.anchor.block] = true; });
    });
    var body = el('div', 'mail-body');
    body.id = 'mail-body';
    CUR.blocks.forEach(function (t, i) { body.appendChild(renderBlock(t, i, commented[i])); });
    host.appendChild(body);
    host.appendChild(renderOld());
    host.appendChild(renderCompose());
  }

  function renderOld() {
    var wrap = el('div');
    (CUR.reviews || []).forEach(function (r) {
      var box = el('div', 'mail-old');
      box.appendChild(el('small', 'mail-meta', '先前的評論 · ' + r.at + ' · ' + (r.pointer || '')));
      if (r.overall) box.appendChild(el('p', null, '整體：' + r.overall));
      (r.comments || []).forEach(function (c) {
        if (c.anchor) box.appendChild(el('blockquote', null, c.anchor.quote.exact));
        box.appendChild(el('p', null, c.text));
      });
      wrap.appendChild(box);
    });
    return wrap;
  }

  function renderCompose() {
    var box = el('div', 'mail-compose');
    box.id = 'mail-compose';
    box.appendChild(el('h3', null, '這次的評論（' + DRAFTS.length + ' 則段落評論）'));
    DRAFTS.forEach(function (d, i) {
      var item = el('div', 'mail-draft');
      if (d.anchor) item.appendChild(el('blockquote', null, d.anchor.quote.exact));
      item.appendChild(el('p', null, d.text));
      var rm = el('button', null, '刪掉這則');
      rm.type = 'button';
      rm.dataset.mailDrop = String(i);
      item.appendChild(rm);
      box.appendChild(item);
    });
    if (PENDING) {
      box.appendChild(el('blockquote', null, PENDING.quote.exact));
      var ta = el('textarea');
      ta.id = 'mail-comment';
      ta.placeholder = '對這段的評論…';
      box.appendChild(ta);
      var add = el('button', null, '加入評論');
      add.type = 'button';
      add.dataset.mailAdd = '1';
      box.appendChild(add);
    }
    var overall = el('textarea');
    overall.id = 'mail-overall';
    overall.placeholder = '整體回覆（可留空）…';
    overall.value = OVERALL;
    box.appendChild(overall);
    var row = el('div', 'mail-actions');
    var send = el('button', null, '送出評論');
    send.type = 'button';
    send.dataset.mailSend = '1';
    row.appendChild(send);
    row.appendChild(el('span', 'mail-msg' + (MSG.bad ? ' bad' : ''), MSG.text));
    box.appendChild(row);
    return box;
  }

  /* ── 選取 → 錨點 ─────────────────────────────────────────── */
  function hidePin() { var p = $('mail-pin'); if (p) p.remove(); }
  function onSelection() {
    hidePin();
    var sel = global.getSelection();
    if (!CUR || !sel || sel.isCollapsed || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    var startBlock = (range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement).closest('.mb');
    var endBlock = (range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentElement).closest('.mb');
    if (!startBlock || startBlock !== endBlock || !$('mail-body').contains(startBlock)) return;   // 只收同一區塊內的選取
    var i = Number(startBlock.dataset.b), src = CUR.blocks[i];
    var pre = document.createRange();
    pre.selectNodeContents(startBlock);
    pre.setEnd(range.startContainer, range.startOffset);
    var s = pre.toString().length, e = s + range.toString().length;
    if (src.slice(s, e) !== range.toString() || !src.slice(s, e).trim()) return;   // 畫面＝原文才收（防位移算錯）
    var anchor = anchorFor(i, src, s, e);
    var box = range.getBoundingClientRect(), host = $('mail-read'), hb = host.getBoundingClientRect();
    var pin = el('button', 'mail-pin', '留言');
    pin.type = 'button';
    pin.id = 'mail-pin';
    pin.style.left = Math.round(box.right - hb.left + host.scrollLeft + 4) + 'px';
    pin.style.top = Math.round(box.top - hb.top + host.scrollTop - 4) + 'px';
    pin.addEventListener('mousedown', function (ev) { ev.preventDefault(); });   // 不要讓點按鈕先清掉選取
    pin.addEventListener('click', function () { PENDING = anchor; hidePin(); renderReader(); focusComment(); });
    host.appendChild(pin);
  }
  function focusComment() { var t = $('mail-comment'); if (t) t.focus(); }

  /* ── 網路 ─────────────────────────────────────────────── */
  async function loadList() {
    try {
      var r = await fetch('/api/mail');
      var j = await r.json().catch(function () { return {}; });
      LIST = Array.isArray(j.mails) ? j.mails : [];
      LIST_ERR = j.error || (r.ok ? '' : 'HTTP ' + r.status + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : ''));
    } catch (e) {
      LIST_ERR = '讀不到報告清單：' + e.message;
    }
    renderList();
  }

  async function open(id) {
    if (!ID_RE.test(id)) return;
    try {
      var r = await fetch('/api/mail/' + id);
      var j = await r.json();
      if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
      CUR = {meta: j.meta, body: j.body, blocks: blocks(j.body), reviews: j.reviews || []};
      DRAFTS = []; PENDING = null; OVERALL = ''; MSG = {text: '', bad: false};
    } catch (e) {
      CUR = null; MSG = {text: '讀不到這份報告：' + e.message, bad: true};
    }
    renderList();
    renderReader();
  }

  async function send() {
    if (!CUR) return;
    var overall = OVERALL;
    if (!overall.trim() && !DRAFTS.length) { MSG = {text: '還沒有任何評論', bad: true}; renderReader(); return; }
    MSG = {text: '送出中…', bad: false};
    try {
      var r = await fetch('/api/mail/' + CUR.meta.id + '/review', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
        body: JSON.stringify({overall: overall, comments: DRAFTS})});
      var j = await r.json().catch(function () { return {}; });
      if (!r.ok) throw new Error(j.message || j.error || 'HTTP ' + r.status);
      var id = CUR.meta.id;
      await open(id);
      MSG = {text: j.message, bad: !j.delivered};
      renderReader();
      loadList();
    } catch (e) {
      MSG = {text: '送不出去：' + e.message, bad: true};
      renderReader();
    }
  }

  function onClick(e) {
    var t = e.target;
    var o = t.closest('[data-mail-open]');
    if (o) { open(o.dataset.mailOpen); return; }
    if (t.closest('[data-mail-add]')) {
      var txt = (($('mail-comment') || {}).value || '').trim();
      if (!txt || !PENDING) return;
      DRAFTS.push({anchor: PENDING, text: txt});
      PENDING = null;
      renderReader();
      return;
    }
    var d = t.closest('[data-mail-drop]');
    if (d) { DRAFTS.splice(Number(d.dataset.mailDrop), 1); renderReader(); return; }
    if (t.closest('[data-mail-send]')) send();
  }

  function init(opts) {
    TOKEN = (opts && opts.token) || '';
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);
    var host = $('mail-view');
    if (host) {
      var list = el('div', 'mail-list'); list.id = 'mail-list';
      var read = el('div', 'mail-read'); read.id = 'mail-read';
      host.appendChild(list);
      host.appendChild(read);
      host.addEventListener('click', onClick);
      host.addEventListener('input', function (e) { if (e.target.id === 'mail-overall') OVERALL = e.target.value; });
      read.addEventListener('mouseup', function () { setTimeout(onSelection, 0); });
    }
    renderReader();
    loadList();
    setInterval(loadList, POLL_MS);
  }

  global.PanelMail = {init: init, open: open, _blocks: blocks, _anchorFor: anchorFor};
})(window);
