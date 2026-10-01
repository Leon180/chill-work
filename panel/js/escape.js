/* HTML 跳脫的**唯一一份實作**。
 *
 * 為什麼要獨立一支檔：這之前同一個函式在三個地方各寫了一份——
 * `panel.html` 的 `esc()`、`js/appearance.js` 的 `esc()`、`js/tracking.js` 的 `esc`。
 * 三份裡有兩份跳 5 個字元，`appearance.js` 那份只跳 4 個（**漏了 `'`**）。
 * 複製出來的跳脫函式會各自漂移，而漂移的那一份不會有人發現——
 * 它平常看起來完全正常，只有被攻擊時才不一樣。
 *
 * ## 契約（用之前先確認你的 context 在裡面）
 *
 * 這個函式跳 `& < > " '` 五個字元。**它只對兩種 context 成立**：
 *
 *   1. 元素內容      `<div>` + esc(x) + `</div>`
 *   2. 被引號包住的屬性值   `<div title="` + esc(x) + `">`（單雙引號都可以）
 *
 * **以下 context 它擋不住，不要用它**：
 *
 *   - 沒有引號的屬性值：`<div title=` + esc(x) + `>` —— 空白就能加出新屬性
 *   - URL 的 scheme：`<a href="` + esc(x) + `">` 擋得住屬性逃逸，但擋不住
 *     `javascript:`。要另外過白名單（`js/tracking.js` 的 `safeUrl()`、
 *     `js/external.js` 的 `httpUrl()` 就是在做這件事）
 *   - `<script>` 裡面、`<style>` 裡面、事件處理屬性（`onclick="…"`）裡面
 *
 * 能用 `textContent` 就不要走這裡——`js/notes.js`、`js/restore.js`、
 * `js/session-remove.js`、`js/confirm.js` 都是那樣做的，那才是最穩的做法。
 */
(function (global) {
  'use strict';

  var MAP = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};

  /* `null`／`undefined` 變空字串而不是字面的 "null"：呼叫端大量是
     `esc(a.b || '')` 這種形狀，少一個 `|| ''` 少一個漏掉的機會。
     數字進來就是它本身的十進位字串（`esc(66) === '66'`），
     所以把它套在本來就是數字的欄位上**不會改變任何輸出**。 */
  function esc(t) {
    return String(t == null ? '' : t).replace(/[&<>"']/g, function (c) { return MAP[c]; });
  }

  global.PanelEscape = {esc: esc};
})(window);
