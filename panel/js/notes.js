/* 個人便條紙的前端（後端見 panel_notes.py）。
 *
 * Leon 2026-09-09／09-11 的規格：寫給自己看的本機筆記，**不用到 AI**，
 * 只以 session id 綁定、耦合性極低、簡單的 CRUD。所以這個檔案：
 *   - 只打三條端點：GET /api/notes（讀）、POST /api/note（新增／修改）、
 *     POST /api/note/delete（刪除）。**不碰任何會碰到 session 的端點**。
 *   - 不讀 session 的任何欄位，只拿 id；面板對它只有三個接點：
 *     init()（開頁時）、show(id)／flush()（側欄開關時）、renderOrphans(snapshot)（每次重畫）。
 *
 * 輸入框屬於 MEMO.id 那一支——換貓之前先把沒存的存掉，而且存完回來時
 * 只在「還是同一支」才動畫面，否則 A 的字會被記到 B 頭上。
 */
(function (global) {
  'use strict';

  var MAX = 4096;
  var TOKEN = '';
  var NOTES = {};
  var MEMO = {id: null, dirty: false, timer: null};
  var INFLIGHT = '';          // 「id 換行 內容」：失焦＋換貓會連發兩次同一筆，第二次省掉
  var LAST = null;            // 最近一次的 snapshot，給「不在名單上的便條」用

  function $(id) { return document.getElementById(id); }
  function bytes(text) { return new TextEncoder().encode(text).length; }
  function stamp(note) {
    return note && note.updated_at ? '已存 ' + note.updated_at.replace('T', ' ').slice(0, 19) : '';
  }
  function status(text, bad) {
    var el = $('d-memo-status');
    el.textContent = text; el.className = bad ? 'bad' : '';
  }
  function counter() {
    var n = bytes($('d-memo').value), el = $('d-memo-bytes');
    el.textContent = n + ' / ' + MAX + ' bytes'; el.className = n > MAX ? 'bad' : '';
  }
  function syncDeleteButton() {
    $('d-memo-delete').hidden = !(MEMO.id && (NOTES[MEMO.id] || $('d-memo').value));
  }
  function withNote(id, note) {
    var next = Object.assign({}, NOTES);
    if (note) next[id] = note; else delete next[id];
    NOTES = next;
    renderOrphans(LAST);
  }
  /* panel.html 每次請求重讀、panel.py 不會——合併後沒重啟時，前端是新的、後端是舊的。
     那時端點是 404，要講成「後端還沒重啟」，不是一個看不懂的 undefined。 */
  function failText(r, j) {
    return (j.message || j.error || 'HTTP ' + r.status)
      + (r.status === 404 ? '（面板後端可能還沒重啟到新版）' : '');
  }
  function post(path, body, keepalive) {
    return fetch(path, {method: 'POST', keepalive: !!keepalive,
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
      body: JSON.stringify(body)});
  }

  async function load() {
    try {
      var r = await fetch('/api/notes');
      if (!r.ok) return '讀不到便條（HTTP ' + r.status + '；面板後端可能還沒重啟到新版）';
      var j = await r.json();
      NOTES = j.notes || {};
      if (j.path) $('d-memo-path').textContent = j.path;
      renderOrphans(LAST);
      return j.error || '';
    } catch (e) { return '讀不到便條：' + (e.message || e); }
  }

  /* ── C／U：新增與修改 ─────────────────────────────────── */
  async function save(id, text) {
    if (bytes(text) > MAX) { status('超過 ' + MAX + ' bytes，沒有存（也沒有截斷）', true); return; }
    var key = id + '\n' + text;
    if (INFLIGHT === key) return;
    INFLIGHT = key;
    if (MEMO.id === id) status('存檔中…', false);
    try {
      var r = await post('/api/note', {id: id, text: text});
      var j = await r.json();
      if (j.ok) withNote(id, j.note);
      if (MEMO.id !== id) return;
      if (j.ok && $('d-memo').value === text) MEMO.dirty = false;   // 存的途中又打了字：保持未存
      status(j.ok ? (j.note ? stamp(j.note) : '已清除') : '沒存到：' + failText(r, j), !j.ok);
      syncDeleteButton();
    } catch (e) {
      if (MEMO.id === id) status('沒存到：' + (e.message || e), true);
    } finally {
      if (INFLIGHT === key) INFLIGHT = '';
    }
  }

  /* ── D：刪除 ─────────────────────────────────────────── */
  async function remove(id) {
    try {
      var r = await post('/api/note/delete', {id: id});
      var j = await r.json();
      if (!j.ok) return '沒刪掉：' + failText(r, j);
      withNote(id, null);
      return '';
    } catch (e) { return '沒刪掉：' + (e.message || e); }
  }
  async function deleteCurrent() {
    var id = MEMO.id;
    if (!id) return;
    if (!await global.PanelConfirm.ask({title: '刪除便條？',
        body: '刪除這張便條？刪了就沒了（它只存在這台電腦）。',
        confirmLabel: '刪除', danger: true})) return;
    clearTimeout(MEMO.timer);
    MEMO.dirty = false;
    var err = await remove(id);
    if (MEMO.id !== id) return;
    if (!err) { $('d-memo').value = ''; counter(); }
    status(err || '已刪除', !!err);
    syncDeleteButton();
  }

  /* ── R：側欄開關 ─────────────────────────────────────── */
  function flush() {
    clearTimeout(MEMO.timer);
    if (MEMO.id && MEMO.dirty) save(MEMO.id, $('d-memo').value);
  }
  async function show(id) {
    flush();
    clearTimeout(MEMO.timer);
    MEMO = {id: id, dirty: false, timer: null};
    var box = $('d-memo');
    box.value = (NOTES[id] || {}).text || '';
    counter(); status(stamp(NOTES[id]), false); syncDeleteButton();
    var err = await load();                     // 別的分頁可能改過，拿最新的
    if (MEMO.id !== id || MEMO.dirty) return;   // 換貓了或已經開始打字：不要蓋掉
    box.value = (NOTES[id] || {}).text || '';
    counter(); status(err || stamp(NOTES[id]), !!err); syncDeleteButton();
  }

  /* ── 不在名單上的便條 ─────────────────────────────────
   * 便條刻意獨立於 session 生命週期（claude rm 刪不掉它），代價是那支 session
   * 不在板子上時就點不到牠、也就看不到便條。「在單一畫面上做完所有動作」
   * 的要求下，這裡補一個入口：列出來、看得到、刪得掉。
   * 用 textContent 組 DOM，不用 innerHTML——便條內容是任意文字。 */
  function orphanReason(id, s) {
    var g = (s && s.groups) || {};
    if ((g.missing || []).indexOf(id) >= 0) return '已結案、session 已被 claude rm';
    if ((g.hidden || []).some(function (k) { return k.id === id; })) {
      return '交件超過 ' + g.window_h + ' 小時，不在板子上';
    }
    return '目前名單上沒有這支';
  }
  function renderOrphans(s) {
    LAST = s || LAST;
    var box = $('orphan-notes');
    if (!box || !LAST) return;
    var onBoard = {};
    (LAST.cats || []).forEach(function (k) { onBoard[k.id] = true; });
    var ids = Object.keys(NOTES).filter(function (id) { return !onBoard[id]; }).sort();
    box.hidden = !ids.length;
    $('orphan-count').textContent = ids.length;
    var list = $('orphan-list');
    list.textContent = '';
    ids.forEach(function (id) {
      var item = document.createElement('div'); item.className = 'orphan-note';
      var head = document.createElement('div'); head.className = 'orphan-head';
      var title = document.createElement('b'); title.textContent = id;
      var why = document.createElement('span'); why.textContent = orphanReason(id, LAST) + ' · ' + stamp(NOTES[id]);
      var del = document.createElement('button'); del.textContent = '刪除'; del.dataset.orphanDelete = id;
      head.append(title, why, del);
      var body = document.createElement('pre'); body.textContent = NOTES[id].text;
      item.append(head, body);
      list.append(item);
    });
  }

  function init(opts) {
    TOKEN = opts.token;
    var box = $('d-memo');
    box.addEventListener('input', function () {
      if (!MEMO.id) return;
      MEMO.dirty = true; counter(); status('未存', false); syncDeleteButton();
      clearTimeout(MEMO.timer);
      var id = MEMO.id;
      MEMO.timer = setTimeout(function () { if (MEMO.id === id && MEMO.dirty) save(id, box.value); }, 1000);
    });
    box.addEventListener('blur', flush);
    $('d-memo-delete').addEventListener('click', deleteCurrent);
    $('orphan-list').addEventListener('click', async function (e) {
      var id = e.target.dataset && e.target.dataset.orphanDelete;
      if (!id) return;
      if (!await global.PanelConfirm.ask({title: '刪除便條？',
          body: '刪除 ' + id + ' 的便條？刪了就沒了（它只存在這台電腦）。',
          confirmLabel: '刪除', danger: true})) return;
      var err = await remove(id);
      $('orphan-status').textContent = err || (id + ' 的便條已刪除');
    });
    /* 關分頁時還沒存的那幾個字：keepalive 讓請求在頁面卸載後仍送得出去。 */
    global.addEventListener('pagehide', function () {
      if (!MEMO.id || !MEMO.dirty || bytes(box.value) > MAX) return;
      post('/api/note', {id: MEMO.id, text: box.value}, true);
    });
    load();
  }

  global.PanelNotes = {init: init, show: show, flush: flush, renderOrphans: renderOrphans};
})(window);
