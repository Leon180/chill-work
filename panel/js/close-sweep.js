/* 「結案盤點」的前端（後端見 panel_close_sweep.py／panel_close_sweep_close.py）。
 *
 * 流程：按鈕 → GET /api/close-sweep（慢，顯示盤點中）→ 每支一列、附依據（✅/⛔/❔）
 *       → 勾選（建議結的預設勾）→ 理由可編輯 → 頁內確認框（PanelConfirm，不用 confirm()）
 *       → POST /api/close-sweep/close → 每支結果照伺服器原話顯示。
 * 復原：orch.sh --reopen <id>（面板目前沒有取消結案的按鈕，照實寫出指令）。
 *
 * 樣式與 DOM 都在這一檔自己長出來（同 js/confirm.js），panel.html 只多按鈕、<script> 與 init 一行。
 * 內容全部用 textContent 組——session 名稱與依據是任意文字。 */
(function (global) {
  'use strict';

  var CSS = [
    '#close-sweep-dialog{position:fixed;inset:0 auto 0 0;margin:0;width:min(720px,100%);max-width:100%;',
    // 高度要自己除掉字級倍率：CSS zoom 底下 100dvh 仍是整個視窗的高，會被再乘一次（ADR-0019）
    '  height:calc(var(--vh) * 100);max-height:calc(var(--vh) * 100);',
    '  padding:0;border:0;border-right:2px solid var(--line);border-radius:0;background:var(--surface);color:var(--text)}',
    '#close-sweep-dialog[open]{display:flex;flex-direction:column}',
    '#close-sweep-dialog::backdrop{background:var(--backdrop)}',
    '#close-sweep-dialog .drawer-content{flex:1;overflow:auto;padding:12px 20px}',
    '.cs-errors{color:var(--danger);font-size:12px;white-space:pre-wrap}',
    '.cs-group{margin-top:16px}',
    '.cs-group h3{margin:0 0 4px;font-size:14px}',
    '.cs-group h3 span{font-weight:500;color:var(--subtle);font-size:12px;margin-left:6px}',
    '.cs-row{display:grid;grid-template-columns:22px minmax(0,1fr);gap:8px;border:1px solid var(--line-soft);border-radius:4px;padding:8px 10px;margin-top:6px}',
    '.cs-row .who{font-weight:700;font-size:13px;overflow-wrap:anywhere}',
    '.cs-row .who small{font-weight:400;color:var(--subtle);margin-left:6px}',
    '.cs-row ul{margin:4px 0;padding:0;list-style:none;font-size:12px}',
    '.cs-row li{overflow-wrap:anywhere}',
    '.cs-row li[data-ok="false"]{color:var(--danger)}',
    '.cs-row textarea{width:100%;box-sizing:border-box;min-height:42px;font:12px/1.5 inherit;resize:vertical}',
    '.cs-row .cs-result{font-size:12px;margin-top:4px;white-space:pre-wrap}',
    '.cs-row .cs-result.bad{color:var(--danger)}',
    '.cs-summary{margin-right:auto;font-size:12px;color:var(--subtle);align-self:center}',
    'body[data-skin="pocket"] .cs-row{border-radius:7px}'
  ].join('\n');

  var GROUPS = [
    ['suggest', '建議結案', '五條規則都 ✅'],
    ['unknown', '無法判定', '有規則讀不到（❔）——不猜成可結'],
    ['hold', '不建議結案', '至少一條 ⛔']
  ];
  var ICON = {'true': '✅', 'false': '⛔', 'null': '❔'};
  var TOKEN = '', onDone = function () {}, dialog = null, busy = false;

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function build() {
    if (dialog) return;
    var style = el('style'); style.id = 'close-sweep-style'; style.textContent = CSS;
    document.head.appendChild(style);
    dialog = el('dialog'); dialog.id = 'close-sweep-dialog';
    dialog.setAttribute('aria-labelledby', 'cs-title');
    var head = el('div', 'drawer-head'), title = el('h2', null, '結案盤點'), close = el('button', 'icon-button', '✕');
    title.id = 'cs-title'; close.id = 'cs-close'; close.type = 'button';
    close.title = '關閉'; close.setAttribute('aria-label', '關閉');
    head.append(title, close);
    var content = el('div', 'drawer-content');
    content.append(
      el('p', 'muted', '逐支檢查尚未結案的 session（orchestrator 除外）：交付、待決、產物、落地、活體。' +
        '結案只寫結案帳本，不碰 session；復原用 orch.sh --reopen <id>。'),
      Object.assign(el('p', 'muted'), {id: 'cs-status'}),
      Object.assign(el('div', 'cs-errors'), {id: 'cs-errors'}),
      Object.assign(el('div'), {id: 'cs-list'}));
    $cs(content, 'cs-status').setAttribute('role', 'status');
    $cs(content, 'cs-errors').setAttribute('role', 'alert');
    var foot = el('div', 'drawer-footer');
    var summary = el('span', 'cs-summary'); summary.id = 'cs-summary'; summary.setAttribute('role', 'status');
    var refresh = el('button', null, '重新盤點'); refresh.id = 'cs-refresh'; refresh.type = 'button';
    var go = el('button', 'primary', '結案勾選的'); go.id = 'cs-go'; go.type = 'button'; go.disabled = true;
    foot.append(summary, refresh, go);
    dialog.append(head, content, foot);
    document.body.appendChild(dialog);
    close.addEventListener('click', function () { dialog.close(); });
    refresh.addEventListener('click', function () { if (!busy) load(); });
    go.addEventListener('click', function () { if (!busy) submit(); });
  }
  function $cs(root, id) { return root.querySelector('#' + id); }

  function picked() {
    return Array.prototype.filter.call(document.querySelectorAll('#cs-list .cs-pick'),
      function (c) { return c.checked && !c.disabled; });
  }
  function updateSummary() {
    var n = picked().length;
    $('cs-summary').textContent = '已勾 ' + n + ' 支';
    $('cs-go').disabled = busy || n === 0;
  }

  function row(it) {
    var r = el('div', 'cs-row'); r.dataset.id = it.id; r.dataset.verdict = it.verdict;
    var cb = el('input', 'cs-pick'); cb.type = 'checkbox'; cb.checked = it.verdict === 'suggest';
    cb.setAttribute('aria-label', '結案 ' + it.id);
    cb.addEventListener('change', updateSummary);
    var body = el('div'), who = el('div', 'who', String(it.name || it.id));
    who.append(el('small', null, it.id + ' · state=' + (it.state || '?')));
    var list = el('ul');
    (it.reasons || []).forEach(function (x) {
      var key = String(x.ok === true ? 'true' : x.ok === false ? 'false' : 'null');
      var li = el('li', 'cs-reason', ICON[key] + ' ' + String(x.label || x.rule) + '：' + String(x.evidence || ''));
      li.dataset.ok = key; li.dataset.rule = String(x.rule || '');
      list.append(li);
    });
    var why = el('textarea', 'cs-why'); why.value = String(it.summary || '');
    why.setAttribute('aria-label', it.id + ' 的結案理由');
    body.append(who, list, why, el('div', 'cs-result'));
    r.append(cb, body);
    return r;
  }

  function render(data) {
    var wrap = $('cs-list'); wrap.textContent = '';
    var items = Array.isArray(data.items) ? data.items : [];
    GROUPS.forEach(function (g) {
      var mine = items.filter(function (i) { return i.verdict === g[0]; });
      if (!mine.length) return;
      var sec = el('section', 'cs-group'); sec.dataset.verdict = g[0];
      var h = el('h3', null, g[1] + ' ' + mine.length); h.append(el('span', null, g[2]));
      sec.append(h);
      mine.forEach(function (it) { sec.append(row(it)); });
      wrap.append(sec);
    });
    var ex = data.excluded || {};
    $('cs-status').textContent = '盤點於 ' + String(data.at || '?') + '，共 ' + items.length + ' 支' +
      '（略過已結案 ' + (ex.closed || 0) + '、orchestrator ' + (ex.orchestrator || 0) + '）' +
      (data.elapsed_s != null ? '，耗時 ' + data.elapsed_s + ' 秒' : '');
    $('cs-errors').textContent = (data.errors || []).join('\n');
    updateSummary();
  }

  async function load() {
    busy = true;
    $('cs-list').textContent = ''; $('cs-errors').textContent = '';
    $('cs-status').textContent = '盤點中…（逐 worktree 查 git／gh，可能要數十秒）';
    updateSummary();
    try {
      var r = await fetch('/api/close-sweep');
      var j = await r.json().catch(function () { return {}; });
      busy = false;
      if (!r.ok) {
        $('cs-status').textContent = '';
        $('cs-errors').textContent = '盤點失敗（HTTP ' + r.status + '）：' + String(j.message || j.error || '');
        updateSummary();
        return;
      }
      render(j);
    } catch (e) {
      busy = false;
      $('cs-status').textContent = '';
      $('cs-errors').textContent = '盤點失敗：' + e;
      updateSummary();
    }
  }

  function showResult(id, text, bad) {
    var r = document.querySelector('#cs-list .cs-row[data-id="' + CSS_escape(id) + '"]');
    if (!r) return;
    var box = r.querySelector('.cs-result');
    box.textContent = text; box.classList.toggle('bad', !!bad);
  }
  function CSS_escape(s) { return String(s).replace(/[^0-9a-f]/g, ''); }

  async function submit() {
    var boxes = picked();
    if (!boxes.length) return;
    var items = [], empty = false;
    boxes.forEach(function (cb) {
      var r = cb.closest('.cs-row'), reason = r.querySelector('.cs-why').value.trim();
      if (!reason) { empty = true; showResult(r.dataset.id, '⛔ 理由不能空白', true); }
      items.push({id: r.dataset.id, reason: reason, name: r.querySelector('.who').firstChild.textContent,
                  verdict: r.dataset.verdict});
    });
    if (empty) return;
    var risky = items.filter(function (i) { return i.verdict !== 'suggest'; }).length;
    var ok = await global.PanelConfirm.ask({
      title: '結案勾選的 ' + items.length + ' 支？',
      body: items.map(function (i) { return '・' + i.id + '  ' + i.name; }).join('\n') +
        (risky ? '\n\n⚠️ 其中 ' + risky + ' 支不是「建議結案」。' : '') +
        '\n\n只寫結案帳本，不碰 session。復原：orch.sh --reopen <id>',
      confirmLabel: '結案'});
    if (!ok) return;
    busy = true; updateSummary();
    try {
      var r = await fetch('/api/close-sweep/close', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
        body: JSON.stringify({items: items.map(function (i) { return {id: i.id, reason: i.reason}; })})});
      var j = await r.json().catch(function () { return {}; });
      if (!r.ok) $('cs-errors').textContent = '結案失敗（HTTP ' + r.status + '）：' + String(j.message || j.error || '');
      (j.results || []).forEach(function (x) {
        showResult(x.id, (x.ok ? '✅ ' : '⛔ ') + String(x.message || ''), !x.ok);
        if (!x.ok) return;
        var row_ = document.querySelector('#cs-list .cs-row[data-id="' + CSS_escape(x.id) + '"]');
        if (row_) row_.querySelectorAll('input, textarea').forEach(function (n) { n.disabled = true; });
      });
      if (j.closed) onDone();
    } catch (e) {
      $('cs-errors').textContent = '結案失敗：' + e;
    }
    busy = false; updateSummary();
  }

  function open() {
    build();
    if (!dialog.open) dialog.showModal();
    load();
  }

  function init(opts) {
    TOKEN = (opts && opts.token) || '';
    onDone = (opts && opts.onDone) || onDone;
    var btn = $('close-sweep-open');
    if (btn) btn.addEventListener('click', open);
  }

  global.PanelCloseSweep = {init: init, open: open};
})(window);
