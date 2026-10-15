/* 未結案清單（PROPOSAL-panel-progress 方案 A-2；後端 A-1 見 open_items.py、GET /api/open-items）。
 *
 * Leon 2026-10-14：「我很難追蹤到尚未結案的任務的處理進度，目前的提示似乎還不夠明顯。」
 * 決策 4376f34a4115：選 A、門檻用預設、「卡在你」當首頁。
 *
 * 一列一件未結案的事，固定欄位：卡在誰／項目／下一步／停滯多久，最久沒動、最該處理的在上面。
 * 跟「決策」「訊息」同一種：換掉舞台那一格（body[data-view="open"]），不是覆蓋層。
 *
 * ## 只打一條端點、不寫入
 *   GET /api/open-items（唯讀）。每一列的動作都是面板**既有**的動作：
 *   session → 開那一隻的詳情抽屜；decision → 跳到決策檢視那一則；link → 外部連結（data-external）；
 *   close-sweep → 開結案盤點。單一畫面完成所有動作的原則不變——這裡不新增任何動作。
 *
 * ## 渲染：一律 esc()；url 只接受 https?:；id 只接受固定格式才放進 data-*。
 */
(function (global) {
  'use strict';

  var esc = global.PanelEscape.esc;
  var POLL_MS = 15000;
  var SESSION_RE = /^[0-9a-f]{8}$/;
  var DECISION_RE = /^[0-9a-f]{12}$/;
  var URL_RE = /^https?:\/\//;
  var ENTITY_RE = /^clickup:task\/[0-9a-z]{6,20}$/;
  var RELEASE_RE = /^\d+\.\d+\.\d+\+[0-9a-f]{12}$/;
  var OWNER = {you: '卡在你', ci: 'CI／部署', worker: 'worker', external: '外部'};
  var OWNER_ORDER = ['you', 'ci', 'worker', 'external'];

  var DATA = {items: [], counts: {}, gaps: []};
  var LOAD_ERR = '';
  var ACK_ERR = '';           // 「已處理」失敗：下一次 load 顯示一次
  var ONLY_YOU = false;
  var ONLY_REPORT = false;    // 只看有報告的未回覆決策（決策＋報告一起看，Leon 2026-10-14）
  var CATS = {};              // session id(8) → /api/state 的那一列（panel.html 每次重畫時餵進來）
  var OPTS = {};
  var timer = null;

  var CSS = [
    '.oi-view{grid-area:main;display:none;min-width:0;min-height:0;overflow:auto;padding:16px 22px}',
    'body[data-view="open"] .oi-view{display:block}',
    'body[data-view="open"] .focus-view,body[data-view="open"] .list-view{display:none}',
    '.oi-head{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;margin:2px 0 12px}',
    '.oi-head h2{font-size:17px;margin:0}',
    '.oi-count{font-size:12px;color:var(--subtle)}',
    '.oi-count b{color:var(--text)}',
    '.oi-only{margin-left:auto;font-size:12px;display:flex;gap:6px;align-items:center}',
    '.oi-only.oi-rep{margin-left:0}',
    '.oi-err{color:var(--danger);font-size:12.5px;margin:0 0 10px}',
    '.oi-table{width:100%;border-collapse:collapse;font-size:13px}',
    '.oi-table th{font-size:11px;color:var(--subtle);text-align:left;font-weight:600;padding:4px 8px;border-bottom:1px solid var(--line)}',
    '.oi-table td{padding:7px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top}',
    '.oi-table tr.oi-sec td{background:var(--sunken);font-size:11.5px;color:var(--muted);padding:4px 8px}',
    '.oi-title{overflow-wrap:anywhere}',
    '.oi-title small{display:block;color:var(--subtle);font-size:11px}',
    '.oi-next{color:var(--muted);overflow-wrap:anywhere}',
    '.oi-age{white-space:nowrap;font-variant-numeric:tabular-nums}',
    '.oi-sev{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:baseline;background:var(--line)}',
    '.oi-sev.red{background:var(--danger)}',
    '.oi-sev.orange{background:var(--warn)}',
    '.oi-sev.yellow{background:var(--warn-soft);box-shadow:inset 0 0 0 1px var(--warn)}',
    'tr.oi-row.red td.oi-age{color:var(--danger);font-weight:600}',
    '.oi-act{white-space:nowrap}',
    '.oi-act button,.oi-act a{font:inherit;font-size:12px;border:1px solid var(--line);border-radius:5px;padding:2px 8px;',
    '  background:var(--surface);color:var(--text);cursor:pointer;text-decoration:none}',
    '.oi-gaps{font-size:11.5px;color:var(--subtle);margin-top:12px}',
    '.oi-empty{color:var(--muted);padding:18px 4px}'
  ].join('\n');

  function $(id) { return document.getElementById(id); }

  function age(s) {
    if (typeof s !== 'number' || !isFinite(s)) return '—';
    if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' 分';
    if (s < 86400) return (s / 3600).toFixed(1).replace(/\.0$/, '') + ' 時';
    return Math.round(s / 86400) + ' 天';
  }

  function action(item) {
    var a = item.action || {};
    if (a.kind === 'session' && SESSION_RE.test(String(a.id || '').slice(0, 8))) {
      return '<button type="button" data-oi-session="' + esc(String(a.id).slice(0, 8)) + '">開啟</button>';
    }
    if (a.kind === 'reply' && ENTITY_RE.test(String(a.entity || '')) && Number.isInteger(a.seq) && a.seq > 0) {
      // 別人在 ClickUp 留言、你還沒回：開原單；「已處理」＝不用回（寫一則面板 ack，不碰 ClickUp）
      return (URL_RE.test(String(a.url || '')) ? '<a href="' + esc(a.url) + '" target="_blank" rel="noopener noreferrer" data-external>開啟</a> ' : '')
        + '<button type="button" data-oi-ack="' + esc(a.entity) + '" data-oi-seq="' + a.seq + '">已處理</button>';
    }
    if (a.kind === 'decision' && DECISION_RE.test(String(a.id || ''))) {
      return '<button type="button" data-oi-decision="' + esc(a.id) + '">回覆</button>';
    }
    if (a.kind === 'close-sweep') return '<button type="button" data-oi-sweep>結案盤點</button>';
    if (a.kind === 'release' && RELEASE_RE.test(String(a.name || '')) && /^(personal|work)$/.test(String(a.target || ''))) {
      return '<button type="button" data-oi-release="' + esc(a.name) + '" data-oi-target="' + esc(a.target) + '">看變更</button>';
    }
    if (a.kind === 'link' && URL_RE.test(String(a.url || ''))) {
      return '<a href="' + esc(a.url) + '" target="_blank" rel="noopener noreferrer" data-external>開啟</a>';
    }
    return '';
  }

  function row(item) {
    var sev = /^(red|orange|yellow|none)$/.test(item.severity) ? item.severity : 'none';
    var name = item.kind === 'session' && CATS[String(item.ref).slice(0, 8)]
      ? CATS[String(item.ref).slice(0, 8)].name || item.title : item.title;
    return '<tr class="oi-row ' + sev + '">'
      + '<td class="oi-title"><span class="oi-sev ' + sev + '" aria-label="' + esc(sev) + '"></span>' + esc(name || item.ref)
      + '<small>' + esc(item.kind) + ' · ' + esc(item.ref) + (item.has_report ? ' · 有報告' : '') + '</small></td>'
      + '<td class="oi-next">' + esc(item.next) + '</td>'
      + '<td class="oi-age" title="' + esc(item.since ? new Date(item.since * 1000).toLocaleString() : '') + '">' + age(item.age_s) + '</td>'
      + '<td class="oi-act">' + action(item) + '</td></tr>';
  }

  function render() {
    var host = $('oi-view');
    if (!host) return;
    var items = (DATA.items || []).filter(function (i) {
      return (!ONLY_YOU || i.owner === 'you') && (!ONLY_REPORT || (i.kind === 'decision' && i.has_report));
    });
    var counts = DATA.counts || {};
    var head = '<div class="oi-head"><h2>未結案</h2><span class="oi-count">'
      + OWNER_ORDER.map(function (o) { return esc(OWNER[o]) + ' <b>' + (counts[o] || 0) + '</b>'; }).join(' · ')
      + '</span><label class="oi-only"><input type="checkbox" id="oi-only"' + (ONLY_YOU ? ' checked' : '')
      + '> 只看卡在你</label><label class="oi-only oi-rep"><input type="checkbox" id="oi-report"' + (ONLY_REPORT ? ' checked' : '')
      + '> 只看有報告的決策（' + (counts.reports_pending || 0) + '）</label></div>';
    var err = LOAD_ERR ? '<p class="oi-err">' + esc(LOAD_ERR) + '</p>' : '';
    var body = '';
    OWNER_ORDER.forEach(function (o) {
      var group = items.filter(function (i) { return i.owner === o; });
      if (!group.length) return;
      body += '<tr class="oi-sec"><td colspan="4">' + esc(OWNER[o]) + '（' + group.length + '）</td></tr>'
        + group.map(row).join('');
    });
    var table = body ? '<table class="oi-table"><thead><tr><th>項目</th><th>下一步</th><th>停滯</th><th></th></tr></thead><tbody>'
      + body + '</tbody></table>' : '<p class="oi-empty">沒有未結案的事。</p>';
    var gaps = (DATA.gaps || []).length ? '<p class="oi-gaps">還沒接上：' + DATA.gaps.map(esc).join('；') + '</p>' : '';
    var keep = host.scrollTop;
    host.innerHTML = head + err + table + gaps;
    host.scrollTop = keep;
    var nav = $('nav-open');
    if (nav) nav.textContent = String(counts.you || 0);
  }

  async function load() {
    try {
      var r = await fetch('/api/open-items');
      var j = await r.json().catch(function () { return {}; });
      if (!r.ok) {
        LOAD_ERR = '讀不到未結案清單：HTTP ' + r.status + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : '');
      } else {
        DATA = {items: Array.isArray(j.items) ? j.items : [], counts: j.counts || {}, gaps: Array.isArray(j.gaps) ? j.gaps : []};
        LOAD_ERR = (ACK_ERR ? ACK_ERR + '；' : '') + (j.replies_error ? '「別人留言等你回」讀不到：' + j.replies_error : '');
        ACK_ERR = '';
      }
    } catch (e) {
      LOAD_ERR = '讀不到未結案清單：' + e.message;
    }
    render();
  }

  function onClick(e) {
    var t = e.target;
    var s = t.closest('[data-oi-session]');
    if (s) {
      var cat = CATS[s.dataset.oiSession];
      if (cat && typeof OPTS.openCat === 'function') OPTS.openCat(cat);
      return;
    }
    var d = t.closest('[data-oi-decision]');
    if (d && typeof OPTS.openDecision === 'function') { OPTS.openDecision(d.dataset.oiDecision); return; }
    if (t.closest('[data-oi-sweep]') && typeof OPTS.openCloseSweep === 'function') OPTS.openCloseSweep();
    var rel = t.closest('[data-oi-release]');
    if (rel && typeof OPTS.openRelease === 'function') { OPTS.openRelease(rel.dataset.oiRelease, rel.dataset.oiTarget); return; }
    var ack = t.closest('[data-oi-ack]');
    if (ack) acknowledge(ack.dataset.oiAck, Number(ack.dataset.oiSeq));
  }

  async function acknowledge(entity, seq) {
    if (!ENTITY_RE.test(entity) || !(seq > 0)) return;
    try {
      var r = await fetch('/api/open-items/ack', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': OPTS.token || ''},
        body: JSON.stringify({entity: entity, seq: seq})});
      var j = await r.json().catch(function () { return {}; });
      ACK_ERR = r.ok ? '' : '標不了已處理：' + (j.message || j.error || 'HTTP ' + r.status);
    } catch (e) {
      ACK_ERR = '標不了已處理：' + e.message;
    }
    load();
  }

  function onChange(e) {
    if (e.target.id === 'oi-only') { ONLY_YOU = e.target.checked; render(); }
    if (e.target.id === 'oi-report') { ONLY_REPORT = e.target.checked; render(); }
  }

  function init(opts) {
    OPTS = opts || {};
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);
    var host = $('oi-view');
    if (host) {
      host.addEventListener('click', onClick);
      host.addEventListener('change', onChange);
    }
    render();
    load();
    timer = setInterval(load, POLL_MS);
  }

  /* panel.html 每次拿到 /api/state 就餵一次：只拿 id、名字與整列（開抽屜要用），不讀別的欄位。 */
  function cats(snapshot) {
    var next = {};
    ((snapshot && snapshot.cats) || []).forEach(function (k) {
      if (k && SESSION_RE.test(String(k.id || '').slice(0, 8))) next[String(k.id).slice(0, 8)] = k;
    });
    CATS = next;
  }

  global.PanelOpenItems = {init: init, cats: cats, reload: load, _age: age, _row: row, _action: action};
})(window);
