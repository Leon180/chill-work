/* 刪除 session（claude rm）的前端。守門全在伺服器端（panel_remove.py），這裡只負責：
 *   - 打字確認：輸入框逐字等於 id 才解鎖按鈕（伺服器會再比一次，前端解鎖不算數）
 *   - 伺服器回什麼就顯示什麼：拒絕理由、claude rm 的 stdout／stderr 原文，不改寫成「失敗」
 * 對面板的接點只有 init() 與 show(k)。 */
(function (global) {
  'use strict';

  var TOKEN = '', CUR_ID = null, onDone = function () {};
  function $(id) { return document.getElementById(id); }

  function reset(id) {
    CUR_ID = id;
    $('d-rm').open = false;
    $('d-rm-id').textContent = id;
    $('d-rm-confirm').value = '';
    $('d-rm-go').disabled = true;
    $('d-rm-meta').hidden = true;
    $('d-rm-out').hidden = true;
  }

  async function run(dryRun) {
    var id = CUR_ID;
    if (!id) return;
    var confirmText = $('d-rm-confirm').value;
    if (!dryRun && confirmText !== id) return;
    var meta = $('d-rm-meta'), out = $('d-rm-out'), buttons = [$('d-rm-go'), $('d-rm-check')];
    buttons.forEach(function (b) { b.disabled = true; });
    meta.hidden = false; meta.className = 'respawn-meta'; out.hidden = true;
    meta.textContent = dryRun ? '檢查中…' : '刪除中…（claude rm，完成後會再查一次 claude agents 確認它真的不在了）';
    try {
      var r = await fetch('/api/rm', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
        body: JSON.stringify({id: id, confirm: dryRun ? '' : confirmText, dry_run: dryRun})});
      var j = await r.json();
      if (CUR_ID !== id) return;
      meta.className = 'respawn-meta' + (j.ok ? '' : ' bad');
      meta.textContent = (j.ok ? '✅ ' : '⚠️ ') + (j.command ? j.command + (dryRun ? '（只檢查）' : '') + ' → ' : '')
        + (j.rc === undefined || j.rc === null ? (j.ok ? '沒有執行' : '沒有執行（被守門擋下）') : 'rc=' + j.rc);
      out.hidden = false;
      out.textContent = j.message || j.error || ('HTTP ' + r.status
        + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : ''));
      if (j.ok && !dryRun) { $('d-rm-confirm').value = ''; onDone(id); }
    } catch (e) {
      meta.className = 'respawn-meta bad'; meta.textContent = '⚠️ 連不上面板後端：' + (e.message || e);
    } finally {
      $('d-rm-check').disabled = false;
      $('d-rm-go').disabled = $('d-rm-confirm').value !== CUR_ID;
    }
  }

  function init(opts) {
    TOKEN = opts.token;
    onDone = opts.onDone || onDone;
    $('d-rm-confirm').addEventListener('input', function () {
      $('d-rm-go').disabled = this.value !== CUR_ID;
    });
    $('d-rm-check').addEventListener('click', function () { run(true); });
    $('d-rm-go').addEventListener('click', function () { run(false); });
  }

  global.PanelRemove = {init: init, show: function (k) { reset(k.id); }};
})(window);
