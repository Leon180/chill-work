/* 新版切換（DESIGN-release-deploy §7；後端 panel_release.py）。
 *
 * 兩段式，**一定要 Leon 按兩次**：
 *   1. 「看變更」→ POST /api/releases/switch {release, target}（沒帶確認碼＝只算計畫，什麼都不動）
 *      → 畫出：會換哪些連結（從哪版到哪版）、kind（UI／控制平面）、這版的 commit 清單。
 *   2. 「確認切換」→ 同一個端點帶 confirm_token（一次性、5 分鐘）→ 後端在背景跑 chill_release.py switch，
 *      切完跑自我測試，失敗自動回退。這裡每 3 秒讀一次 /api/releases 的「最近的切換」，最多 2 分鐘。
 * 切到自己這個面板時面板會重啟幾秒；fetch 失敗就繼續等，不當成切換失敗。
 * commit 訊息等內容一律 textContent（repo 內容也當不可信資料）。
 */
(function (global) {
  'use strict';

  var NAME_RE = /^\d+\.\d+\.\d+\+[0-9a-f]{12}$/;
  var OPTS = {};
  var DLG = null;
  var CSS = [
    '.rel-dlg{max-width:640px;width:calc(100vw - 32px);border:1px solid var(--line);border-radius:10px;',
    '  background:var(--surface);color:var(--text);padding:16px 18px}',
    '.rel-dlg::backdrop{background:rgba(0,0,0,.35)}',
    '.rel-dlg h3{margin:0 0 8px;font-size:15px}',
    '.rel-kind{display:inline-block;font-size:11.5px;border-radius:4px;padding:1px 6px;margin-left:6px;background:var(--sunken)}',
    '.rel-kind.control{background:var(--warn-soft);box-shadow:inset 0 0 0 1px var(--warn)}',
    '.rel-dlg ul{margin:6px 0 10px;padding-left:18px;font-size:12.5px}',
    '.rel-log{max-height:200px;overflow:auto;font-family:ui-monospace,Menlo,monospace;font-size:11.5px;white-space:pre-wrap;',
    '  background:var(--sunken);border-radius:6px;padding:6px 8px;margin:0 0 10px}',
    '.rel-msg{font-size:12.5px;color:var(--muted);min-height:1.2em}',
    '.rel-msg.bad{color:var(--danger)}',
    '.rel-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:10px}'
  ].join('\n');

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  function dialog() {
    if (DLG) return DLG;
    DLG = el('dialog', 'rel-dlg');
    DLG.id = 'rel-dlg';
    document.body.appendChild(DLG);
    return DLG;
  }

  function msg(text, bad) {
    var m = DLG && DLG.querySelector('.rel-msg');
    if (m) { m.textContent = text || ''; m.className = 'rel-msg' + (bad ? ' bad' : ''); }
  }

  async function post(body) {
    var r = await fetch('/api/releases/switch', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': OPTS.token || ''}, body: JSON.stringify(body)});
    var j = await r.json().catch(function () { return {}; });
    return {status: r.status, body: j};
  }

  function renderPlan(name, target, res) {
    var d = dialog();
    while (d.firstChild) d.removeChild(d.firstChild);
    var plan = (res.body && res.body.plan) || {};
    var h = el('h3', null, '切換到 ' + name);
    var kind = plan.kind === 'ui' ? 'ui' : 'control';
    h.appendChild(el('span', 'rel-kind ' + kind, kind === 'ui' ? '只動畫面' : '控制平面'));
    d.appendChild(h);
    d.appendChild(el('p', 'rel-msg', '目標：' + target + (target === 'work' ? '（含共用的 hooks／skills／orchestrator，work 的 worker 下一次 hook 就用新版）' : '')));
    var ul = el('ul');
    (plan.changes || []).forEach(function (c) { ul.appendChild(el('li', null, c.link + '：' + (c.from || '（沒有）') + ' → ' + c.to)); });
    if (!(plan.changes || []).length) ul.appendChild(el('li', null, '連結已經指著這一版，不會有變化'));
    d.appendChild(ul);
    d.appendChild(el('div', 'rel-log', (plan.log || []).join('\n') || '（沒有 commit 清單：第一版或上一版不在這個 repo）'));
    d.appendChild(el('p', 'rel-msg' + (res.status === 200 ? '' : ' bad'), (res.body && res.body.message) || ('HTTP ' + res.status)));
    var row = el('div', 'rel-actions');
    var cancel = el('button', null, '取消');
    cancel.type = 'button';
    cancel.addEventListener('click', function () { d.close(); });
    row.appendChild(cancel);
    if (res.status === 200 && res.body.confirm_token) {
      var ok = el('button', null, '確認切換');
      ok.type = 'button';
      ok.id = 'rel-confirm';
      ok.addEventListener('click', function () { confirm(name, target, res.body.confirm_token, ok); });
      row.appendChild(ok);
    }
    d.appendChild(row);
    if (!d.open) d.showModal();
  }

  async function confirm(name, target, token, btn) {
    btn.disabled = true;
    msg('切換中…（背景執行；完成後會跑自我測試）');
    var res;
    try { res = await post({release: name, target: target, confirm_token: token}); } catch (e) { msg('送不出去：' + e.message, true); return; }
    if (res.status !== 202) { msg((res.body && res.body.message) || ('HTTP ' + res.status), true); return; }
    msg(res.body.message + '（log：' + res.body.log + '）');
    watch(name, Date.now());
  }

  async function watch(name, started) {
    if (Date.now() - started > 120000) { msg('2 分鐘還沒有結果：看 log 或 chill_release.py status', true); return; }
    try {
      var r = await fetch('/api/releases');
      var j = await r.json();
      var last = (j.recent || []).slice().reverse().find(function (e) {
        return e.release === name && (e.action === 'selftest-pass' || e.action === 'auto-rollback') && Date.parse(e.at) >= started - 5000;
      });
      if (last && last.action === 'selftest-pass') { msg('已切到 ' + name + '，自我測試通過。'); finish(); return; }
      if (last && last.action === 'auto-rollback') { msg('自我測試失敗，已自動回退到 ' + (last.to || '上一版'), true); finish(); return; }
      msg('切換中…（自我測試還在跑）');
    } catch (e) { /* 自己這個面板在重啟：繼續等 */ }
    setTimeout(function () { watch(name, started); }, 3000);
  }

  function finish() { if (typeof OPTS.onDone === 'function') OPTS.onDone(); }

  async function open(name, target) {
    if (!NAME_RE.test(String(name || '')) || !/^(personal|work|all)$/.test(String(target || ''))) return;
    var res;
    try { res = await post({release: name, target: target}); } catch (e) { res = {status: 0, body: {message: '送不出去：' + e.message}}; }
    renderPlan(name, target, res);
  }

  function init(opts) {
    OPTS = opts || {};
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  global.PanelRelease = {init: init, open: open};
})(window);
