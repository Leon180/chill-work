/* 面板的顯示偏好：字級倍率與配色（淺／深／跟隨系統）。ADR-0019。
 *
 * 這一支是**這兩個偏好的唯一擁有者**。放成獨立檔案而不是塞進 panel.html 的內嵌 script，
 * 有兩個理由：
 *   1. 終端頁（另一個 origin）與面板要對同一份倍率白名單，白名單散成兩份遲早會對不上；
 *      這裡匯出 SCALES，js/right-term.js 發訊息前先過一次，js/term.js 收到再過一次
 *      （**兩邊都過**——收訊息那一端不能相信發訊息那一端，見 js/term.js 的 onParentMessage）。
 *   2. panel.html 的內嵌 script 正在被搬成 /js/*.js 以拿掉 CSP 的 script-src 'unsafe-inline'
 *      （panel.py §CSP），新東西不再往那塊加。
 *
 * **不引入任何外部來源**：沒有外部字型、沒有 CDN。面板的 CSP 是 default-src 'self'，
 * 一個外部 URL 就是一條被擋掉的規則加一個看不出原因的畫面。字級只改倍率，字型不動。
 *
 * localStorage 讀寫一律包 try/catch：私密視窗、站台資料被清、企業政策擋 storage 都會丟例外，
 * 而「記不住偏好」不該讓整個面板白畫（js/splitter.js 的寬度記憶是同一條規矩）。
 * 讀到的值一律過白名單——localStorage 是使用者（或同源的任何東西）寫得進去的地方，
 * 直接把它塞進 CSS 等於讓別人決定版面。
 *
 * 鍵盤：**刻意不攔** Ctrl/Cmd + = / - / 0。那是瀏覽器自己的縮放，攔掉等於把使用者本來就有的
 * 、而且對整頁（含終端 iframe 內部）都有效的工具搶走，換成我們這個只影響面板的。
 * 兩個縮放疊加是允許的，也是預期的。
 */
(function (global) {
  'use strict';

  /* 四段。**封閉集合**：白名單以外的值一律忽略，不做夾值（夾值會把打錯的 9 變成 0.9，
     看起來像成功）。1 是預設，也是「沒存過」與「存的值不合法」共同的退路。 */
  var SCALES = [0.9, 1, 1.15, 1.3];
  var SCHEMES = ['light', 'dark', 'system'];
  var DEFAULT_SCALE = 1;
  var DEFAULT_SCHEME = 'system';
  var SCALE_KEY = 'panel.fontScale';
  var SCHEME_KEY = 'panel.colorScheme';

  /* 合法就回那個值，不合法回 null。呼叫端自己決定 null 要退到哪裡——
     有時是預設值（讀 localStorage），有時是「整個訊息丟掉」（收 postMessage）。 */
  function validScale(v) {
    var n = typeof v === 'number' ? v : Number(v);
    for (var i = 0; i < SCALES.length; i++) if (SCALES[i] === n) return n;
    return null;
  }
  function validScheme(v) {
    var s = String(v);
    return SCHEMES.indexOf(s) >= 0 ? s : null;
  }

  function readKey(key) {
    try { return global.localStorage.getItem(key); } catch (e) { return null; }
  }
  function writeKey(key, value) {
    try { global.localStorage.setItem(key, value); } catch (e) { /* 這一次照樣生效，只是記不住 */ }
  }

  /* 系統此刻是不是深色。沒有 matchMedia（很舊的殼）就當淺色。 */
  function systemDark() {
    try { return !!(global.matchMedia && global.matchMedia('(prefers-color-scheme: dark)').matches); }
    catch (e) { return false; }
  }

  function create(opts) {
    opts = opts || {};
    var root = opts.root || global.document.documentElement;
    var scale = validScale(readKey(SCALE_KEY)) || DEFAULT_SCALE;
    var scheme = validScheme(readKey(SCHEME_KEY)) || DEFAULT_SCHEME;
    var mq = null;

    /* 解析後的配色：system 時看系統，其餘照使用者選的。 */
    function resolved() { return scheme === 'system' ? (systemDark() ? 'dark' : 'light') : scheme; }

    /* notify＝要不要叫回呼。建立時**刻意不叫**：右欄終端與分隔線那時還沒建好，
       在這裡叫回去等於逼呼叫端去處理一個半成品的頁面。CSS 變數照樣先設好（那不需要任何人），
       建立後的第一次同步由呼叫端自己挑時機做（panel.html 在 SPLIT 建好之後）。 */
    function applyScale(notify) {
      root.style.setProperty('--ui-zoom', String(scale));
      if (notify && opts.onScale) opts.onScale(scale);
    }
    function applyScheme(notify) {
      /* 兩個屬性各有用途：data-color-scheme 是 CSS 真正配色用的（只會是 light|dark），
         data-color-scheme-pref 是給控制項標出「哪一顆被按下」用的（含 system）。
         合成一個的話，「跟隨系統且系統是深色」跟「使用者自己選深色」在 CSS 裡會長得一樣，
         按鈕就標不出使用者選的是哪一個。 */
      var r = resolved();
      root.dataset.colorScheme = r;
      root.dataset.colorSchemePref = scheme;
      /* 讓瀏覽器自己畫的東西（捲軸、表單控制項、iframe 預設底色）跟著換。 */
      root.style.colorScheme = r;
      if (notify && opts.onScheme) opts.onScheme(r, scheme);
    }

    /* 跟隨系統時要跟著系統變。**沒有** removeEventListener 的舊 Safari 走 addListener。 */
    function watchSystem() {
      try { mq = global.matchMedia('(prefers-color-scheme: dark)'); } catch (e) { return; }
      if (!mq) return;
      var onChange = function () { if (scheme === 'system') applyScheme(true); };
      if (mq.addEventListener) mq.addEventListener('change', onChange);
      else if (mq.addListener) mq.addListener(onChange);
    }

    applyScale(false);
    applyScheme(false);
    watchSystem();

    return {
      scale: function () { return scale; },
      scheme: function () { return scheme; },
      resolved: resolved,
      /* 回 true＝值合法且已套用。不合法回 false 且**什麼都不做**。 */
      setScale: function (v) {
        var next = validScale(v);
        if (next === null) return false;
        scale = next;
        writeKey(SCALE_KEY, String(next));
        applyScale(true);
        return true;
      },
      setScheme: function (v) {
        var next = validScheme(v);
        if (next === null) return false;
        scheme = next;
        writeKey(SCHEME_KEY, next);
        applyScheme(true);
        return true;
      }
    };
  }

  global.PanelPrefs = {
    create: create,
    SCALES: SCALES, SCHEMES: SCHEMES,
    DEFAULT_SCALE: DEFAULT_SCALE, DEFAULT_SCHEME: DEFAULT_SCHEME,
    SCALE_KEY: SCALE_KEY, SCHEME_KEY: SCHEME_KEY,
    validScale: validScale, validScheme: validScheme
  };
})(window);
