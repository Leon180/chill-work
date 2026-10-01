/* 第 (b) 層：抽象動作 → 外觀。
 *
 * 這一層**不知道 session 是什麼，也不知道舞台長什麼樣**。
 * 給它一個角色定義、一個動作名、一個身分字串，回傳「要塞進 DOM 的 HTML」
 * 與「該套哪個 CSS 動畫 class」。
 *
 * 主要路徑是**圖檔**（GIF／動圖／PNG／WebP／動畫 SVG），向量角色是 fallback。
 *
 * 角色定義（來自 worlds/actors/<id>/actor.json，或 actors-vector.js 註冊的內建角色）：
 *   { id, label,
 *     kind: 'sprite' | 'vector',
 *     size: {w,h},
 *     base: '/worlds/actors/<id>/',          // sprite 專用
 *     frames: { <action>: '檔名', default: '檔名' },
 *     fallback: 'vector:soft-cat',           // frames 落空時退到哪
 *     anims: { <action>: 'css class', default: 'css class' },
 *     identity: { mode:'coat'|'collar'|'none', ... },
 *     coats: [{b,e}] }
 */
(function (global) {
  'use strict';

  var A = global.Actions;

  /* 允許的素材副檔名。這是外部資料進來的地方之一，**白名單而不是黑名單**。 */
  var FRAME_EXT = /\.(gif|png|webp|apng|svg|jpg|jpeg)$/i;

  /** 毛色：由 id 雜湊決定，所以同一支 session 每次重整都是同一個顏色。 */
  function coatFor(actorDef, identity) {
    var coats = (actorDef && actorDef.coats && actorDef.coats.length)
      ? actorDef.coats : [{ b: '#ffffff', e: '#ffc9c2' }];
    return coats[A.stableHash(identity) % coats.length];
  }

  function animFor(actorDef, action) {
    var anims = (actorDef && actorDef.anims) || {};
    if (Object.prototype.hasOwnProperty.call(anims, action)) return anims[action];
    return anims['default'] || '';
  }

  /* 跳脫只有一份實作，在 js/escape.js。這裡本來自己寫了一份，而且**比另外兩份少跳 `'`**
     ——複製出來的跳脫函式各自漂移，正是這次稽核要消掉的東西。 */
  var esc = global.PanelEscape.esc;

  /* 圖檔角色沒有毛色，而毛色是這個面板唯一「一眼分得出誰是誰」的欄位。
   * 所以疊一條項圈上去。**這條要用截圖確認真的看得出來**——
   * 上一輪六色毛色「資料上不同、畫面上一模一樣」就是這個坑。 */
  function identityOverlay(actorDef, coat, size) {
    var mode = (actorDef.identity && actorDef.identity.mode) || 'coat';
    if (mode !== 'collar') return '';
    var cfg = actorDef.identity || {};
    var cx = cfg.x == null ? 50 : cfg.x;          // 百分比，相對於角色框
    var cy = cfg.y == null ? 72 : cfg.y;
    var w = cfg.w == null ? 46 : cfg.w;
    var h = cfg.h == null ? 13 : cfg.h;
    /* 項圈用**強調色（coat.e）**當底，不是主色（coat.b）。
     * 第一版用 coat.b，而半數毛色的 b 是白或近白——疊在一隻白貓身上等於沒畫。
     * 截圖才看得出這件事：DOM 上每隻的 fill 都不一樣，畫面上四隻全是白的。
     * 這正是這個 repo 上一輪踩過的坑，換成圖檔角色之後它又長回來了一次。 */
    /* cfg.* 與 coat.* 來自 manifest（worlds/actors/<id>/actor.json）——**外部資料**。
       走匯入 API 進來的已經被 panel_import.py 夾成數字／固定色票，但手改的 manifest
       沒有人擋（README 明說手改沒問題），而這裡每一個都是屬性值，不跳脫就是屬性逃逸。
       數字經過 esc() 輸出一模一樣，所以這不改變任何既有畫面。 */
    return '<svg class="collar" viewBox="0 0 100 100" preserveAspectRatio="none"'
      + ' width="' + esc(size.w) + '" height="' + esc(size.h) + '">'
      + '<rect x="' + esc(cx - w / 2) + '" y="' + esc(cy - h / 2) + '" width="' + esc(w) + '" height="' + esc(h) + '"'
      + ' rx="' + esc(h / 2) + '" fill="' + esc(coat.e) + '" stroke="#6f6058" stroke-width="2"/>'
      + '<circle cx="' + esc(cx) + '" cy="' + esc(cy + h / 2 + 1) + '" r="3.4"'
      + ' fill="#f2c14e" stroke="#6f6058" stroke-width="1.6"/>'
      + '</svg>';
  }

  /** 向量角色：poses[action] → poses.default，都沒有就是 null。 */
  function drawVector(def, action, coat) {
    var poses = def.poses || {};
    var fn = poses[action] || poses['default'];
    if (typeof fn !== 'function') return null;
    var size = def.size || { w: 66, h: 60 };
    return '<svg width="' + esc(size.w) + '" height="' + esc(size.h) + '" viewBox="'
      + esc(def.viewBox || '0 0 100 95') + '">' + fn(action, coat) + '</svg>';
  }

  /** 圖檔角色：frames[action] → frames.default → null（讓呼叫端去 fallback）。 */
  function drawSprite(def, action, coat) {
    var frames = def.frames || {};
    var file = frames[action] || frames['default'];
    if (!file || !FRAME_EXT.test(file)) return null;
    var size = def.size || { w: 66, h: 60 };
    var src = (def.base || '') + file;
    return '<img class="actor-img" src="' + esc(src) + '" width="' + esc(size.w)
      + '" height="' + esc(size.h) + '" alt="" draggable="false">'
      + identityOverlay(def, coat, size);
  }

  /* fallback 字串的形狀是 'vector:<內建角色 id>'。
   * 只認 vector: 這一種——不讓 manifest 指到任意 URL。 */
  function resolveFallback(spec) {
    if (typeof spec !== 'string') return null;
    var m = /^vector:([A-Za-z0-9_-]+)$/.exec(spec);
    if (!m) return null;
    return global.VectorActors.get(m[1]);
  }

  /**
   * 主要進入點。
   * @returns {{html:string, anim:string, coat:object, via:string}}
   *          via 說明最後是誰畫的，除錯用（'sprite' / 'vector' / 'fallback' / 'none'）
   */
  function drawActor(actorDef, action, identity) {
    var def = actorDef || global.VectorActors.get('soft-cat');
    var coat = coatFor(def, identity);
    var html = null, via = 'none';

    if (def.kind === 'sprite') {
      html = drawSprite(def, action, coat);
      via = 'sprite';
    } else {
      html = drawVector(def, action, coat);
      via = 'vector';
    }

    if (html == null) {
      // 圖檔角色沒宣告這個動作、也沒有 default → 退到內建向量角色。
      // **不開天窗**：新增一個擺設不會讓沒準備圖的角色變成空白。
      var fb = resolveFallback(def.fallback) || global.VectorActors.get('soft-cat');
      if (fb) {
        // 用 fallback 的形狀畫，但毛色仍用原角色的（身分不能跟著換）
        html = drawVector(fb, action, coatFor(fb, identity));
        via = 'fallback:' + fb.id;
      }
    }
    if (html == null) { html = ''; via = 'none'; }

    return { html: html, anim: animFor(def, action), coat: coat, via: via };
  }

  /** 給載入層用：這個角色定義有沒有辦法畫出這個動作（不實際畫）。 */
  function canDraw(actorDef, action) {
    if (!actorDef) return false;
    if (actorDef.kind === 'sprite') {
      var f = actorDef.frames || {};
      if ((f[action] || f['default']) && FRAME_EXT.test(f[action] || f['default'])) return true;
      return !!(resolveFallback(actorDef.fallback) || global.VectorActors.get('soft-cat'));
    }
    var p = actorDef.poses || {};
    return typeof (p[action] || p['default']) === 'function';
  }

  global.Appearance = {
    drawActor: drawActor,
    canDraw: canDraw,
    coatFor: coatFor,
    FRAME_EXT: FRAME_EXT
  };
})(window);
