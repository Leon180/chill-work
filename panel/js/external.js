/* 「開一個新視窗／分頁」的**唯一出口**，兩個函式，用途刻意分開。
 *
 * 集中起來是為了之後做 Tauri：WKWebView 裡 `window.open` 回 null、
 * 點 target=_blank 的連結伺服器一個請求都收不到（APP-ASSESSMENT.md §4 實測），
 * 那時只要改這裡，呼叫點都不用動。
 *
 * ┌──────────────────────┬─────────────────────────────┬──────────────────────────────┐
 * │                      │ open(url)                   │ openLocalWindow(url, name)   │
 * ├──────────────────────┼─────────────────────────────┼──────────────────────────────┤
 * │ 開什麼               │ 第三方網址                  │ 本機自家的另一個 port        │
 * │                      │ （GitHub／ClickUp／素材站） │ （終端機橋 127.0.0.1:8788）  │
 * │ 視窗目標             │ _blank，每次都是新的        │ 具名，同名再點是切回那一頁   │
 * │ noopener,noreferrer  │ 帶                          │ **不帶**（見下）             │
 * │ 允許的 host          │ 交給呼叫端的白名單          │ 只有本機（127.0.0.1／同 host）│
 * │ Tauri 之後會變成     │ 交給系統瀏覽器 on_new_window│ app 內的本地視窗＋綁 label 的 │
 * │                      │                             │ capability（§5 階段 2）      │
 * └──────────────────────┴─────────────────────────────┴──────────────────────────────┘
 *
 * **為什麼不是一個函式加旗標**：這兩條在 Tauri 會走到完全不同的地方（系統瀏覽器 vs
 * app 內視窗），旗標最後還是要在裡面分岔；而且 `noopener` 跟「具名視窗重用」是互斥的
 * （見 openLocalWindow 的註解），把它變成可選旗標等於留一個一設就壞的開關。
 *
 * open() 的兩種用法：
 *   - 程式要開：PanelExternal.open(url)
 *   - 動態產生的 HTML 裡的 <a>：加上 data-external，由這裡的委派攔下來改走 open()
 *     （href 照舊留著：hover 看得到、可以「複製連結」、爬得到，也是沒有 JS 時的退路）
 *
 * **第三方網址的白名單留在呼叫端**，這裡不放寬也不收緊：
 *   - js/tracking.js 的 safeUrl() 只放行 app.clickup.com／github.com（外部 API 回來的資料）
 *   - panel.html 的 md() 只認 markdown 裡的 https?: 連結
 *   - panel.html 的素材搜尋是自己用 new URL() 組出來的
 * 這裡只擋掉「連 http/https 都不是」的（javascript: 之類），那是所有呼叫端本來就不會產生的，
 * 不改變任何現有行為，純粹是最後一道網。
 * openLocalWindow 相反：**host 的白名單在這裡**，因為「只准開本機」就是它的定義。
 */
(function (global) {
  'use strict';

  function httpUrl(url) {
    var s = String(url == null ? '' : url);
    return /^https?:\/\//i.test(s) ? s : '';
  }

  /* 回傳 true＝真的開了。開不了（空的、不是 http/https）就什麼都不做，不要偷偷導到別的地方。 */
  function open(url) {
    var href = httpUrl(url);
    if (!href) return false;
    global.open(href, '_blank', 'noopener,noreferrer');
    return true;
  }

  /* 帶修飾鍵／中鍵的點擊不攔：那是瀏覽器自己的「背景開新分頁」「開新視窗」，
     攔下來會把它們統一變成前景分頁——網頁版的行為就變了。
     Tauri 那邊這幾種一樣走 on_new_window，跟 open() 收斂到同一個出口。 */
  function isPlainLeftClick(e) {
    return e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
  }

  /* 本機自家服務的具名視窗。目前的呼叫者是還沒合併的終端機分支（`openTerm()`，
     `http://127.0.0.1:<TERM_PORT>/term?id=…`）——**同一台機器、不同 port，所以是不同 origin，
     但不是第三方網站**，用 open() 那一套會壞掉兩件事：

     1. `_blank` 每次都開新的一頁 → 同一支 session 會多出第二條 PTY 連線。
        具名視窗（`term-<id>`）才有「再點一次是切回那一頁」。
     2. `noopener` 會把新視窗放進**另一個 browsing context group**，於是具名查找找不到
        既有那一頁，又變回每次開新的 → 具名的意義整個消失。
        所以這裡**刻意不帶 noopener,noreferrer**，不是漏寫。
        代價（誠實列，給 TERMINAL.md 的威脅模型）：終端機那一頁拿得到 `window.opener`，
        跨 origin 雖然讀不到內容，但 `opener.location = …` 是允許的 → 它可以把面板那一頁
        導走。要擋就得放棄跨分頁的具名重用（改成自己用 Map 記 handle，重整面板就失效）。

     host 只允許本機：127.0.0.1／localhost／[::1]／目前這一頁的 hostname。**port 不限**
     （終端機橋就是靠不同 port 隔出另一個 origin）。 */
  var LOCAL_HOSTS = {'127.0.0.1': 1, 'localhost': 1, '[::1]': 1, '::1': 1};

  function openLocalWindow(url, name) {
    var href = httpUrl(url);
    if (!href) return false;
    /* 視窗名稱不能有空白或逗號：舊瀏覽器會把它當成第三個參數（features）去解析。 */
    if (typeof name !== 'string' || !name || /[\s,]/.test(name)) return false;
    var host;
    try { host = new URL(href).hostname; } catch (e) { return false; }
    if (!LOCAL_HOSTS[host] && host !== global.location.hostname) return false;
    /* 第三個參數留空是關鍵：帶了 noopener 具名重用就沒了（見上）。 */
    var win = global.open(href, name);
    /* 「再點一次切回那一頁」在部分瀏覽器不會自動把視窗帶到前面，補一下。
       跨 origin 的 window.focus() 是允許的；被攔或已關掉就算了，不能因此回報失敗。 */
    if (win) { try { win.focus(); } catch (e) { /* 不影響已經開了這件事 */ } }
    return true;
  }

  var api = {open: open, openLocalWindow: openLocalWindow, init: init};

  function onClick(e) {
    if (e.defaultPrevented || !isPlainLeftClick(e)) return;
    var el = e.target;
    if (!el || typeof el.closest !== 'function') return;
    var a = el.closest('a[data-external]');
    if (!a) return;
    e.preventDefault();
    /* 刻意走 api.open 而不是上面那個區域變數 open：
       「唯一的出口」要真的只有一個可觀測的點——換掉 PanelExternal.open（Tauri、或測試要攔）
       連帶就換掉了 <a data-external> 這條路。直接叫 open() 會讓這條路偷偷繞過去。 */
    api.open(a.getAttribute('href'));
  }

  function init() {
    document.addEventListener('click', onClick);
  }

  /* 只有這兩個是出口。Tauri 要改的就是這兩個 —— 不要在別處直接叫 window.open，
     tests/panel-confirm-browser.cjs 會斷言「開出去的視窗數 === 經過這裡的次數」。 */
  global.PanelExternal = api;
})(window);
