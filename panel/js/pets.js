/* 桌面寵物的頁面邏輯（pets.html；macOS 殼見 pets/ChillPets，PROPOSAL-desktop-pets-v2）。
 *
 * 資料只有一個來源：GET /api/open-items（A-1），對應表是 /pets.json（資料，不是程式）。
 * 殼（Swift 的 NSPanel＋WKWebView）只做三件事：透明置頂視窗、依這頁回報的熱區切換滑鼠穿透、開 URL。
 * 業務邏輯全在這裡，換殼（Electron／Tauri／手機 WebView）不用重寫。
 *
 * 與殼的訊息（window.webkit.messageHandlers.pets，沒有就退回瀏覽器行為，方便在一般瀏覽器裡測）：
 *   → {type:'rects', rects:[{x,y,w,h}]}  每次重畫／拖曳後回報寵物的熱區（CSS px，相對視窗）
 *   → {type:'open',  url}                 點一下：殼用預設瀏覽器開面板（只允許本機面板的 URL）
 *
 * 點擊＝跟在面板上點那一件一樣：session → `/#session=<id>`（面板既有的深連結），其他 → `/?view=open`。
 * 長按 longPressMs 之後才進入拖曳；放開時位置存進 localStorage（每件依 ref 記）。 */
(function (global) {
  'use strict';

  var esc = global.PanelEscape.esc;
  var SESSION_RE = /^[0-9a-f]{8}$/;
  var CFG = null, ITEMS = [], timer = null;

  /* ── 純函式（測試直接呼叫）──────────────────────────────── */
  function selectPets(items, cfg) {
    var show = (cfg && cfg.show) || {};
    var owners = show.owners || [], sevs = show.severities || [];
    return (items || []).filter(function (i) {
      return owners.indexOf(i.owner) >= 0 || sevs.indexOf(i.severity) >= 0;
    }).slice(0, show.max || 12);
  }

  function motionFor(ageS, cfg) {
    var tiers = (cfg && cfg.motionByStall) || [];
    for (var n = 0; n < tiers.length; n++) {
      if (tiers[n].under_s === null || (typeof ageS === 'number' && ageS < tiers[n].under_s)) return tiers[n].motion;
    }
    return 'bob';
  }

  function lookFor(item, cfg) {
    var byKind = (cfg && cfg.actionByKind) || {}, byOwner = (cfg && cfg.actionByOwner) || {};
    var rings = (cfg && cfg.ringBySeverity) || {};
    return {action: byKind[item.kind] || byOwner[item.owner] || 'idle',
            motion: motionFor(item.age_s, cfg),
            ring: rings[item.severity] || rings.none || 'line'};
  }

  function linkFor(item, origin) {
    var a = item.action || {};
    var sid = String(a.id || item.ref || '').slice(0, 8);
    if (a.kind === 'session' && SESSION_RE.test(sid)) return origin + '/#session=' + sid;
    return origin + '/?view=open';
  }

  /* ── 殼的橋 ─────────────────────────────────────────────── */
  function post(msg) {
    var h = global.webkit && global.webkit.messageHandlers && global.webkit.messageHandlers.pets;
    if (h) { h.postMessage(msg); return; }
    if (typeof global.__petsBridge === 'function') { global.__petsBridge(msg); return; }
    if (msg.type === 'open') global.open(msg.url, '_blank', 'noopener');
  }

  function reportRects() {
    var rects = Array.prototype.map.call(document.querySelectorAll('.pet'), function (el) {
      var r = el.getBoundingClientRect();
      return {x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height)};
    });
    post({type: 'rects', rects: rects});
  }

  /* ── 位置 ─────────────────────────────────────────────── */
  function posKey(ref) { return 'chill-pets-pos:' + ref; }
  function loadPos(ref, fallback) {
    try {
      var p = JSON.parse(global.localStorage.getItem(posKey(ref)) || 'null');
      if (p && typeof p.x === 'number' && typeof p.y === 'number') return p;
    } catch (e) { /* 讀不到就用預設位置 */ }
    return fallback;
  }
  function savePos(ref, p) {
    try { global.localStorage.setItem(posKey(ref), JSON.stringify(p)); } catch (e) { /* 存不了就下次回預設 */ }
  }
  function defaultPos(n) {
    var w = global.innerWidth || 1440, h = global.innerHeight || 900;
    return {x: w - 110 - (n % 6) * 96, y: h - 130 - Math.floor(n / 6) * 110};
  }

  /* ── 畫 ──────────────────────────────────────────────── */
  function render() {
    var host = document.getElementById('pets');
    if (!host || !CFG) return;
    var actor = global.VectorActors && global.VectorActors.get(CFG.actor);
    host.innerHTML = selectPets(ITEMS, CFG).map(function (item, n) {
      var look = lookFor(item, CFG), pos = loadPos(item.ref, defaultPos(n));
      var art = global.Appearance.drawActor(actor, look.action, item.ref).html;
      return '<div class="pet ' + esc(look.motion) + '" data-ref="' + esc(item.ref) + '" data-n="' + n + '"'
        + ' style="left:' + Math.round(pos.x) + 'px;top:' + Math.round(pos.y) + 'px;--ring:var(--' + esc(look.ring) + ')"'
        + ' title="' + esc(item.title + ' — ' + item.next) + '">'
        + '<div class="pet-art">' + art + '</div><div class="pet-tag">' + esc(item.title).slice(0, 60) + '</div></div>';
    }).join('');
    reportRects();
  }

  /* ── 點一下 vs 長按拖曳 ─────────────────────────────────── */
  function wire(host) {
    var press = null;
    host.addEventListener('pointerdown', function (e) {
      var el = e.target.closest('.pet');
      if (!el) return;
      press = {el: el, x0: e.clientX, y0: e.clientY, left: el.offsetLeft, top: el.offsetTop, dragging: false};
      press.timer = setTimeout(function () { if (press) { press.dragging = true; el.classList.add('dragging'); } },
                               CFG.longPressMs || 400);
      el.setPointerCapture && el.setPointerCapture(e.pointerId);
    });
    host.addEventListener('pointermove', function (e) {
      if (!press || !press.dragging) return;
      press.el.style.left = (press.left + e.clientX - press.x0) + 'px';
      press.el.style.top = (press.top + e.clientY - press.y0) + 'px';
      reportRects();
    });
    host.addEventListener('pointerup', function () {
      if (!press) return;
      clearTimeout(press.timer);
      var el = press.el, ref = el.dataset.ref;
      if (press.dragging) {
        el.classList.remove('dragging');
        savePos(ref, {x: el.offsetLeft, y: el.offsetTop});
        reportRects();
      } else {
        var item = ITEMS.filter(function (i) { return i.ref === ref; })[0];
        if (item) post({type: 'open', url: linkFor(item, global.location.origin)});
      }
      press = null;
    });
  }

  async function load() {
    try {
      if (!CFG) CFG = await (await fetch('/pets.json')).json();
      var r = await fetch('/api/open-items');
      var j = await r.json();
      ITEMS = Array.isArray(j.items) ? j.items : [];
    } catch (e) {
      ITEMS = [];             // 面板沒開：不畫任何寵物，熱區清空（殼就整片穿透，不擋到桌面）
    }
    render();
  }

  function init() {
    var host = document.getElementById('pets');
    if (host) wire(host);
    load().then(function () { timer = setInterval(load, (CFG && CFG.pollMs) || 10000); });
    global.addEventListener('resize', reportRects);
  }

  global.ChillPets = {init: init, selectPets: selectPets, lookFor: lookFor, linkFor: linkFor, motionFor: motionFor};
  var me = global.document && global.document.currentScript;
  if (me && me.dataset && me.dataset.autostart) init();
})(window);
