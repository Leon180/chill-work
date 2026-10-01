/* 「全部復原」的前端（後端見 panel_restore.py／panel_restore_run.py）。
 *
 * 兩段式：預覽（GET，零副作用）→ 勾選 → 執行（POST，帶預覽的 plan_hash）。
 * 伺服器會重新分類一次，跟預覽不同的拒絕；這裡把拒絕理由、每一支的 exit code 與原文照樣顯示。
 * 前端的上限（wake 4、respawn 8）只是提早告訴你，真正的守門在伺服器。
 * 內容全部用 textContent 組，不用 innerHTML——session 名稱與指令輸出是任意文字。 */
(function (global) {
  'use strict';

  var TOKEN = '', onDone = function () {};
  var PLAN = null, EXPIRY = null, POLL = null;
  var LIMITS = {wake: 4, respawn: 8};
  var GROUPS = [
    ['display_mismatch', '畫面顯示不實際——牠其實在跑。面板直接改顯示，不需要任何動作。'],
    ['idle_retired', '停在提示處被 daemon 回收。叫回（orch.sh --respawn）後回到提示處，就是原狀。'],
    ['disconnected', '做到一半斷線：沒有行程、transcript 超過 10 分鐘沒動。喚醒並帶固定的續跑訊息。'],
    ['undetermined', '看起來不對勁，但證據不夠下結論。不自動處理，理由照列。'],
    ['normal', '不需要復原。']
  ];

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function post(path, body) {
    return fetch(path, {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN}, body: JSON.stringify(body)});
  }
  function hhmmss(epoch) { return new Date(epoch * 1000).toTimeString().slice(0, 8); }

  function evidenceText(it) {
    var e = it.evidence || {}, bits = ['agents：' + (it.state || '?')];
    if (e.daemon_reason) bits.push('daemon.log：' + e.daemon_reason);
    if (e.timeline_last) bits.push('timeline 最後：' + e.timeline_last);
    bits.push(e.transcript_age_s == null ? 'transcript：找不到' : 'transcript：' + Math.round(e.transcript_age_s / 60) + ' 分鐘前');
    return bits.join(' · ');
  }

  function row(it) {
    var r = el('div', 'restore-row'); r.dataset.id = it.id;
    var box = el('span');
    if (it.action) {
      var cb = el('input'); cb.type = 'checkbox'; cb.dataset.id = it.id; cb.dataset.action = it.action;
      cb.dataset.state = it.state || '';
      cb.setAttribute('aria-label', '執行 ' + it.id + ' 的 ' + it.action);
      box.append(cb);
    }
    var body = el('div');
    var who = el('div', 'who', it.name || it.id); who.append(el('small', null, it.id));
    if (it.burns_tokens) who.append(el('span', 'burn', '🔥 燒 token（重讀 100–600K 前綴）'));
    body.append(who, el('div', 'why', (it.reasons || []).join('；')), el('div', 'ev', evidenceText(it)));
    r.append(box, body, el('div', 'result'));
    return r;
  }

  function render(pv) {
    var wrap = $('restore-groups'); wrap.textContent = '';
    GROUPS.forEach(function (g) {
      var items = pv.items.filter(function (i) { return i.category === g[0]; });
      if (!items.length && g[0] !== 'disconnected' && g[0] !== 'idle_retired') return;
      var sec = el(g[0] === 'normal' ? 'details' : 'section', 'restore-group');
      sec.dataset.group = g[0];
      var h = el(g[0] === 'normal' ? 'summary' : 'h3', null, (items[0] ? items[0].label : labelOf(g[0])) + ' ');
      h.append(el('span', null, items.length + ' 支'));
      sec.append(h, el('p', null, g[1]));
      items.forEach(function (it) { sec.append(row(it)); });
      wrap.append(sec);
    });
    // 預設勾選，但不超過上限（wake 超過 4 支要分批）。agents 記 stopped 的預設不勾：
    // stop 是明確的動作，叫回又佔常駐行程（理由寫在那一列上），由人決定。
    ['wake', 'respawn'].forEach(function (a) {
      var n = 0;
      boxes(a).forEach(function (cb) {
        cb.checked = cb.dataset.state !== 'stopped' && n < LIMITS[a];
        if (cb.checked) n += 1;
      });
    });
    enforceLimits();
  }
  function labelOf(cat) {
    return {idle_retired: '被閒置回收', disconnected: '中途斷線'}[cat] || cat;
  }
  function boxes(action) {
    return Array.prototype.slice.call(document.querySelectorAll('#restore-groups input[data-action="' + action + '"]'));
  }
  /* 沒有可用的預覽（還沒預覽、執行中、或這一批已跑完）時：全部鎖住、**不碰摘要文字**。
     2026-09-11 踩到：跑完時先寫「這一批跑完」、再呼叫這裡，摘要馬上被勾選數蓋掉——
     使用者看不到結果，瀏覽器測試等 30 秒逾時。15 秒的計時器也會蓋，還會把執行中鎖住的勾選框解開。 */
  function enforceLimits() {
    var all = boxes('wake').concat(boxes('respawn'));
    if (!PLAN || POLL) {
      all.forEach(function (c) { c.disabled = true; });
      $('restore-run').disabled = true;
      return;
    }
    var picked = {wake: 0, respawn: 0};
    ['wake', 'respawn'].forEach(function (a) {
      var list = boxes(a), n = list.filter(function (c) { return c.checked; }).length;
      picked[a] = n;
      list.forEach(function (c) { c.disabled = !c.checked && n >= LIMITS[a]; });
    });
    var total = picked.wake + picked.respawn;
    var expired = EXPIRY && Date.now() > EXPIRY;
    $('restore-run').disabled = !total || expired;
    $('restore-summary').textContent = expired ? '預覽已超過 10 分鐘，請重新預覽'
      : '勾選：respawn ' + picked.respawn + '／' + LIMITS.respawn + '、wake ' + picked.wake + '／' + LIMITS.wake
        + (picked.wake ? '（wake 會燒 token）' : '');
  }

  async function preview() {
    PLAN = null; enforceLimits();
    $('restore-errors').textContent = '';
    $('restore-stamp').textContent = '預覽中…（會讀 claude agents、daemon.log、transcript，約幾秒）';
    try {
      var r = await fetch('/api/restore/preview');
      if (!r.ok) throw new Error('HTTP ' + r.status + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : ''));
      var pv = await r.json();
      PLAN = pv; EXPIRY = Date.now() + pv.ttl_s * 1000;
      $('restore-stamp').textContent = '預覽於 ' + hhmmss(pv.at) + '，' + Math.round(pv.ttl_s / 60) + ' 分鐘內可以拿來執行。共 '
        + pv.items.length + ' 支：' + GROUPS.map(function (g) { return (pv.items.find(function (i) { return i.category === g[0]; }) || {label: labelOf(g[0])}).label + ' ' + (pv.counts[g[0]] || 0); }).join('、');
      $('restore-errors').textContent = (pv.errors || []).join('\n');
      render(pv);
    } catch (e) {
      $('restore-stamp').textContent = '';
      $('restore-errors').textContent = '預覽失敗：' + (e.message || e);
    }
  }

  function showResult(id, text, bad) {
    var r = document.querySelector('#restore-groups .restore-row[data-id="' + id + '"] .result');
    if (!r) return;
    r.textContent = ''; r.className = 'result' + (bad ? ' bad' : '');
    var lines = String(text).split('\n');
    r.append(el('div', null, lines[0]));
    if (lines.length > 1) r.append(el('pre', null, lines.slice(1).join('\n')));
  }

  async function poll(job) {
    var st;
    try {
      var r = await fetch('/api/restore/job?id=' + encodeURIComponent(job));
      st = await r.json();
    } catch (e) {                 // 輪詢失敗不代表那一批停了，講出來、下一輪再問
      $('restore-errors').textContent = '讀不到執行進度（下一輪再試）：' + (e.message || e);
      return;
    }
    $('restore-errors').textContent = '';
    (st.items || []).forEach(function (it) {
      var head = {pending: '⏳ 排隊中', running: '⏳ 執行中…', done: '✅ 完成', failed: '⚠️ 失敗', skipped: '⏭ 跳過'}[it.status] || it.status;
      var meta = it.command ? ' — ' + it.command + (it.rc == null ? '' : ' → rc=' + it.rc) : '';
      showResult(it.id, head + meta + (it.message ? '\n' + it.message : ''), it.status === 'failed' || it.status === 'skipped');
    });
    if (st.state === 'finished') {
      clearInterval(POLL); POLL = null;
      var n = (st.items || []).filter(function (i) { return i.status === 'done'; }).length;
      $('restore-summary').textContent = '這一批跑完：成功 ' + n + '／' + (st.items || []).length + '。要再處理請重新預覽。';
      PLAN = null; enforceLimits(); onDone();
    }
  }

  async function run() {
    if (!PLAN) return;
    var picked = boxes('respawn').concat(boxes('wake')).filter(function (c) { return c.checked; })
      .map(function (c) { return {id: c.dataset.id, action: c.dataset.action}; });
    var wakes = picked.filter(function (p) { return p.action === 'wake'; }).length;
    if (!picked.length) return;
    var hash = PLAN.plan_hash;              // 確認框是非同步的：等人按的期間可能重新預覽過
    if (!await global.PanelConfirm.ask({title: '執行勾選的動作？',
        body: '要執行勾選的 ' + picked.length + ' 項嗎？'
          + (wakes ? '\n其中 ' + wakes + ' 支 wake 會重讀整個前綴、燒 token。' : '')
          + '\n伺服器會先重新分類，跟預覽不同的會被拒絕。',
        confirmLabel: '執行', danger: true})) return;
    if (!PLAN || PLAN.plan_hash !== hash) {  // 換了一份預覽：這次確認的不是現在畫面上的東西
      $('restore-errors').textContent = '預覽在你確認的期間更新過了，請重新勾選再執行。';
      return;
    }
    $('restore-run').disabled = true;
    $('restore-errors').textContent = '';
    try {
      var r = await post('/api/restore/run', {plan_hash: hash, items: picked});
      var j = await r.json();
      (j.rejected || []).forEach(function (x) { showResult(x.id, '⛔ 伺服器拒絕：\n' + x.reason, true); });
      if (!j.ok) {
        $('restore-errors').textContent = j.message || j.error || ('HTTP ' + r.status);
        enforceLimits();
        return;
      }
      document.querySelectorAll('#restore-groups input[type=checkbox]').forEach(function (c) { c.disabled = true; });
      POLL = setInterval(function () { poll(j.job); }, 2000);
      poll(j.job);
    } catch (e) {
      $('restore-errors').textContent = '連不上面板後端：' + (e.message || e);
      enforceLimits();
    }
  }

  function open() {
    $('restore-dialog').showModal();
    if (!POLL) preview();
  }

  function init(opts) {
    TOKEN = opts.token; onDone = opts.onDone || onDone;
    $('restore-open').addEventListener('click', open);
    $('restore-close').addEventListener('click', function () { $('restore-dialog').close(); });
    $('restore-refresh').addEventListener('click', function () { if (!POLL) preview(); });
    $('restore-run').addEventListener('click', run);
    $('restore-groups').addEventListener('change', enforceLimits);
    setInterval(function () { if ($('restore-dialog').open) enforceLimits(); }, 15000);
  }

  global.PanelRestore = {init: init};
})(window);
