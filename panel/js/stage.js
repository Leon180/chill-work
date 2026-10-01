/* 第 (c) 層：場景與互動。
 *
 * 這一層**不知道角色長什麼樣**（沒有一行 SVG、沒有一個檔名），
 * 也不知道 session 是什麼（只收第 (a) 層算好的意圖）。
 * 它負責的是：誰去用哪個擺設、用了之後在做什麼動作、站在哪裡。
 *
 * 原本這件事寫成 `near(14,26) ? 'drink' : near(25,19) ? 'eat' : …`
 * ——**由座標反推動作**。所以加一個擺設要改 render()，而且動作跟位置永遠可能對不上。
 * 現在反過來：擺設宣告它提供什麼（物對人），角色宣告它能不能用、用了做什麼（人對物）。
 *
 * 兩張表都在 worlds/relations/<id>.json：
 *   propGives: [{ prop, gives:[動作], layout|seats, effect }]      物對人
 *   actorUses: [{ actor, prop, can, does, say }]                    人對物
 */
(function (global) {
  'use strict';

  var A = global.Actions;

  /* 由 session 狀態直接產生的意圖。propGives 只提供這幾個之外的動作時，
   * 那個擺設就是「工作中的貓會去用的東西」。
   * 'working' 不在這裡：想做一張「辦公桌」提供 working 是合理的，要讓它通過。 */
  /* ⚠️ `delivered` / `archived` 一定要列進來。busyPool 是「工作中的貓可以去用的
   * 擺設」，判準是「這個擺設提供的動作**不全都**是狀態直接決定的意圖」。
   * 漏掉的話，交件檯會被收進 busyPool，於是**一隻正在跑的貓有機會被排到交件檯
   * 並標成 delivered**——畫面上長得跟真的交件一模一樣。這是這個檔案唯一一處
   * 「加一筆 relations 資料會製造假訊號」的地方，所以新增族群意圖時要回來加。 */
  var INTENT_ONLY = ['asking', 'blocked', 'sleeping', 'idle', 'delivered', 'archived'];

  function isIntentOnly(entry) {
    return (entry.gives || []).every(function (g) { return INTENT_ONLY.indexOf(g) >= 0; });
  }

  /* 人對物的比對優先序。愈具體愈優先——
   * 精確到「這隻角色 × 這個擺設」的那條，蓋過任何萬用字元寫法。 */
  function ruleScore(rule, actorId, propId) {
    var a = rule.actor == null || rule.actor === '*' ? 0 : (rule.actor === actorId ? 2 : -1);
    var p = rule.prop == null || rule.prop === '*' ? 0 : (rule.prop === propId ? 2 : -1);
    if (a < 0 || p < 0) return -1;          // 明確指名別人／別的擺設 → 不適用
    return a * 2 + p;                        // {角色,擺設}=6 > {*,擺設}=2 > {角色,*}=4 …
  }

  /** 找出最具體的一條 actorUses 規則；沒有就回 null。 */
  function matchUse(relations, actorId, propId) {
    var best = null, bestScore = -1;
    (relations.actorUses || []).forEach(function (rule) {
      var s = ruleScore(rule, actorId, propId);
      // 同分時後寫的贏，方便在檔尾追加覆寫
      if (s >= 0 && s >= bestScore) { bestScore = s; best = rule; }
    });
    return best;
  }

  function clampTo(bounds, p) {
    return {
      x: Math.min(bounds.x[1], Math.max(bounds.x[0], p.x)),
      y: Math.min(bounds.y[1], Math.max(bounds.y[0], p.y))
    };
  }

  // ------------------------------------------------------------------ 佈局

  /* 單欄排隊，以某個 y 為中心往上下展開。
   * 等你回話的貓用這個：提示文字寫「跑到你旁邊的貓＝在等你回話」，
   * 版面必須與說明一致，所以是**以沙發的高度為中心**，不是從房間上緣往下排。
   * 也刻意不排兩欄——兩欄會被右邊界切掉名字，而名字是這一區唯一的辨識依據。 */
  function layoutColumn(cfg, prop, idx, n) {
    // n actors span n - 1 gaps; dividing by n shrinks uncrowded queues early.
    var gap = Math.min(cfg.gap == null ? 11 : cfg.gap,
      (cfg.maxSpan == null ? 58 : cfg.maxSpan) / Math.max(n - 1, 1));
    var span = (n - 1) * gap;
    var cx = cfg.x == null ? prop.x + 14 : cfg.x;
    var cy = cfg.centerOnY == null ? prop.y : cfg.centerOnY;
    return { x: cx, y: cy - span / 2 + idx * gap,
      scale: cfg.minGap ? Math.min(1, gap / cfg.minGap) : 1 };
  }

  /* 網格。睡覺的貓用這個——第一版 13 隻疊成一坨，數不出幾隻。 */
  function layoutGrid(cfg, prop, idx, n) {
    // Bounded display rows keep busy review queues inside their own region.
    var baseColumns = cfg.perRow || 7;
    var perRow = cfg.maxRows ? Math.max(baseColumns, Math.ceil(n / cfg.maxRows)) : baseColumns;
    var gap = cfg.gap == null ? 5.6 : cfg.gap;
    if (cfg.maxSpan != null) gap = Math.min(gap, cfg.maxSpan / Math.max(1, perRow - 1));
    var ox = cfg.originX == null ? prop.x : cfg.originX;
    var oy = cfg.originY == null ? prop.y : cfg.originY;
    return {
      x: ox + (idx % perRow) * gap,
      y: oy + Math.floor(idx / perRow) * (cfg.rowGap == null ? 7 : cfg.rowGap),
      scale: Math.min(1, baseColumns / perRow)
    };
  }

  /* 座位。擺設宣告幾個相對位置，多出來的貓繞回去並用雜湊微調，避免完全重疊。 */
  function layoutSeats(seats, prop, idx, h) {
    var s = seats[idx % seats.length] || { dx: 0, dy: 0 };
    var wrap = Math.floor(idx / seats.length);
    return {
      x: prop.x + s.dx + (wrap ? ((h >> 2) % 5) - 2 : 0),
      y: prop.y + s.dy + (wrap ? ((h >> 5) % 5) - 2 : 0)
    };
  }

  /** 遊蕩：沒去用任何擺設時待的地方。由雜湊決定，跨輪詢穩定。 */
  function layoutRoam(scene, h, idx) {
    var spots = (scene.roam && scene.roam.length) ? scene.roam : [{ x: 30, y: 30 }];
    var sp = spots[(idx + h) % spots.length];
    return { x: sp.x + ((h >> 2) % 7) - 3, y: sp.y + ((h >> 5) % 7) - 3 };
  }

  var STAGE_WIDTH = 1100, STAGE_HEIGHT = 720, MAX_OVERLAP = 0.05;

  function actorBox(spot) {
    var size = (spot.actor || {}).size || {};
    function dimension(value, fallback) {
      return typeof value === 'number' && isFinite(value) && value > 0 ? value : fallback;
    }
    var scale = dimension(spot.scale, 1);
    var width = dimension(size.w, 66), height = dimension(size.h, 60);
    // Object effects rotate around the feet, so reserve their swept area as well.
    var padding = 8 + (spot.effect ? Math.max(width, height) * 0.25 : 0);
    return { x: spot.x * STAGE_WIDTH / 100, y: spot.y * STAGE_HEIGHT / 100,
      w: (width + padding) * scale, h: (height + padding) * scale };
  }

  function overlapRatio(a, b) {
    var w = Math.max(0, Math.min(a.x + a.w / 2, b.x + b.w / 2) - Math.max(a.x - a.w / 2, b.x - b.w / 2));
    var h = Math.max(0, Math.min(a.y + a.h / 2, b.y + b.h / 2) - Math.max(a.y - a.h / 2, b.y - b.h / 2));
    return w * h / Math.min(a.w * a.h, b.w * b.h);
  }

  function separateActors(placed, bounds) {
    var result = placed.map(function (spot) { return Object.assign({}, spot); });
    var order = result.slice().sort(function (a, b) {
      return String(a.session.id).localeCompare(String(b.session.id), 'en');
    });
    var occupied = [], fallback = false;
    var left = bounds.x[0] * STAGE_WIDTH / 100, right = bounds.x[1] * STAGE_WIDTH / 100;
    var top = bounds.y[0] * STAGE_HEIGHT / 100, bottom = bounds.y[1] * STAGE_HEIGHT / 100;
    for (var i = 0; i < order.length; i++) {
      var spot = order[i], box = actorBox(spot), best = null, distance = Infinity;
      var minX = Math.max(left, box.w / 2), maxX = Math.min(right, STAGE_WIDTH - box.w / 2);
      var minY = Math.max(top, box.h / 2), maxY = Math.min(bottom, STAGE_HEIGHT - box.h / 2);
      function consider(x, y) {
        if (minX > maxX || minY > maxY) return;
        x = Math.max(minX, Math.min(maxX, x)); y = Math.max(minY, Math.min(maxY, y));
        var d = (x - box.x) * (x - box.x) + (y - box.y) * (y - box.y);
        if (d >= distance) return;
        var candidate = {x:x, y:y, w:box.w, h:box.h};
        if (occupied.some(function (other) { return overlapRatio(candidate, other) > MAX_OVERLAP; })) return;
        best = candidate; distance = d;
      }
      consider(box.x, box.y);
      if (!best) {
        // Exact neighbour edges handle narrow gaps before a coarse nearest-space search.
        occupied.forEach(function (other) {
          [-1, 1].forEach(function (sign) {
            var x = other.x + sign * ((other.w + box.w) / 2 + 1);
            var y = other.y + sign * ((other.h + box.h) / 2 + 1);
            consider(x, box.y); consider(box.x, y);
            consider(x, other.y); consider(other.x, y);
          });
        });
        if (!best) {
          for (var y = minY; y <= maxY; y += 12) {
            for (var x = minX; x <= maxX; x += 12) consider(x, y);
          }
        }
      }
      if (!best) { fallback = true; break; }
      spot.x = best.x / STAGE_WIDTH * 100; spot.y = best.y / STAGE_HEIGHT * 100;
      occupied.push(best);
    }
    if (fallback && order.length) {
      // A finite room cannot fit arbitrary populations at full size. Pack all actors,
      // scaling the whole group equally only when local displacement cannot fit them.
      var boxes = order.map(actorBox), maxW = Math.max.apply(null, boxes.map(function (b) { return b.w; }));
      var maxH = Math.max.apply(null, boxes.map(function (b) { return b.h; }));
      var bestScale = 0, columns = 1;
      for (var c = 1; c <= order.length; c++) {
        var rows = Math.ceil(order.length / c);
        var scale = Math.min(1, (right - left) / (c * (maxW + 2)), (bottom - top) / (rows * (maxH + 2)));
        if (scale > bestScale) { bestScale = scale; columns = c; }
      }
      var rowCount = Math.ceil(order.length / columns);
      order.forEach(function (spot, index) {
        spot.scale = (spot.scale || 1) * bestScale;
        spot.x = (left + (index % columns + 0.5) * (right - left) / columns) / STAGE_WIDTH * 100;
        spot.y = (top + (Math.floor(index / columns) + 0.5) * (bottom - top) / rowCount) / STAGE_HEIGHT * 100;
      });
    }
    return {placed:result, packed:fallback};
  }

  // ------------------------------------------------------------ 主要解析

  /* 第 0 步：**這個場景收哪一群。**
   *
   * 場景原本只管背景與邊界，所以「換場景」換掉的只有地板顏色——同一批貓在夜色裡。
   * 缺的概念不是背景圖，是族群：`scene.json` 的 `population` 宣告它收哪幾群，
   * 沒宣告的退回 World.DEFAULT_POPULATION（＝這一輪之前板子上唯一會有的那三群）。
   *
   * 放在這一層而不是 panel.html：這是「誰在這個舞台上」，跟座標與擺設同一件事。
   * 被擋在外面的照樣回傳（offstage），**不能靜靜丟掉**——
   * 「這個場景不收」與「這隻不存在」在畫面上長得一樣，那正是這一輪在修的錯。
   *
   * 後端沒給 group 的 row（舊版 payload）一律當成 working：寧可讓它出現在
   * 咖啡廳裡，也不要因為一個缺欄位讓貓整批消失。 */
  function splitByPopulation(sessions, scene) {
    var want = {}, on = [], off = [];
    (scene.population || []).forEach(function (g) { want[g] = 1; });
    sessions.forEach(function (s) {
      (want[s.group || 'working'] ? on : off).push(s);
    });
    return { on: on, off: off };
  }

  /**
   * @param sessions 後端的 cats 陣列
   * @param world    {scene, props:{byId, list}, relations, actor}
   * @param opts     {expandCollapsed:boolean}
   * @returns {{placed:Array, hidden:Array, offstage:Array, collapse:{propId,count}|null}}
   */
  function resolveStage(sessions, world, opts) {
    opts = opts || {};
    var scene = world.scene, relations = world.relations;
    var byId = world.props.byId;
    var gives = (relations.propGives || []).filter(function (e) { return byId[e.prop]; });

    var split = splitByPopulation(sessions, scene);

    /* 第 1 步：狀態 → 意圖。這一步完全交給第 (a) 層。 */
    var withIntent = split.on.map(function (s) {
      var actor = opts.actorForSession ? opts.actorForSession(s) : world.actor;
      return { session: s, actor: actor, intent: A.actionForSession(s), h: A.stableHash(s.id) };
    });

    /* 第 2 步：為每一隻決定「去用哪個擺設、用了做什麼」。 */
    var busyPool = gives.filter(function (e) { return !isIntentOnly(e); });

    withIntent.forEach(function (it) {
      var actorId = it.actor ? it.actor.id : '*';
      var candidates;
      if (A.isBusyIntent(it.intent)) {
        // 工作中：在所有「工作中的貓會去用的擺設」裡挑，外加遊蕩
        candidates = busyPool.slice();
      } else {
        // 有明確意圖（等你回話／睡）：只找宣告提供這個意圖的擺設
        candidates = gives.filter(function (e) {
          return (e.gives || []).indexOf(it.intent) >= 0;
        });
      }

      // 人對物：can:false 的排掉
      candidates = candidates.filter(function (e) {
        var rule = matchUse(relations, actorId, e.prop);
        return !(rule && rule.can === false);
      });

      if (!candidates.length) {
        // 沒有任何擺設收容 → 遊蕩，動作維持意圖本身
        it.prop = null; it.action = it.intent; it.effect = ''; it.say = '';
        return;
      }

      /* 工作中的貓多給一個「什麼都不用，就在店裡晃」的選項——
       * 否則所有工作中的貓都會擠在水碗飯碗那幾個點。 */
      var slots = candidates.slice();
      if (A.isBusyIntent(it.intent)) {
        var roamWeight = Math.max(1, Math.round(slots.length * 0.6));
        for (var i = 0; i < roamWeight; i++) slots.push(null);
      }

      var pick = slots[it.h % slots.length];
      if (!pick) { it.prop = null; it.action = A.ACTIONS.GROOMING; it.effect = ''; it.say = ''; return; }

      var rule = matchUse(relations, actorId, pick.prop);
      it.prop = pick;
      // 人對物的 does 蓋過物對人的 gives[0]
      var offered = pick.gives || [];
      it.action = (rule && rule.does) || (offered.indexOf(it.intent) >= 0 ? it.intent : offered[0]) || it.intent;
      it.effect = pick.effect || '';
      it.say = (rule && rule.say) || '';
    });

    /* 第 3 步：同一個擺設的排在一起，順序用雜湊固定。
     * 用雜湊而不是後端回傳的順序——後端重排時位置才不會跟著跳。 */
    var groups = {};
    withIntent.forEach(function (it) {
      var key = it.prop ? it.prop.prop : '__roam__';
      (groups[key] = groups[key] || []).push(it);
    });
    Object.keys(groups).forEach(function (k) {
      groups[k].sort(function (a, b) { return a.h - b.h || (a.session.id < b.session.id ? -1 : 1); });
    });

    /* 第 4 步：收合。擺設可以宣告 collapseAfter——「版面份量要對應重要性」。
     * 睡著的貓是最不需要注意的一群（已經停下、不在等任何人），
     * 22 隻排成 7×4 佔掉左下角一大塊，最吵的變成最不重要的。
     * 收起來不是隱藏資訊：牌子上有數字，點一下全部展開。 */
    var hidden = [], collapse = null;
    Object.keys(groups).forEach(function (k) {
      var entry = groups[k][0] && groups[k][0].prop;
      var limit = entry && entry.collapseAfter;
      if (!limit || opts.expandCollapsed || groups[k].length <= limit) return;
      hidden = hidden.concat(groups[k].splice(limit));
      collapse = { propId: k, count: hidden.length };
    });
    if (!collapse) {
      // 已展開但本來會收合的，也要讓面板知道有「收起來」這個選項
      Object.keys(groups).forEach(function (k) {
        var entry = groups[k][0] && groups[k][0].prop;
        if (entry && entry.collapseAfter && groups[k].length > entry.collapseAfter) {
          collapse = { propId: k, count: groups[k].length, expanded: true };
        }
      });
    }

    /* 第 5 步：座標。來源只有三種：擺設的 layout、擺設的 seats、場景的 roam。 */
    var placed = [];
    Object.keys(groups).forEach(function (k) {
      var g = groups[k], n = g.length;
      g.forEach(function (it, idx) {
        var p;
        if (!it.prop) {
          p = layoutRoam(scene, it.h, idx);
        } else {
          var prop = byId[it.prop.prop];
          var cfg = it.prop.layout;
          if (cfg && cfg.mode === 'column') p = layoutColumn(cfg, prop, idx, n);
          else if (cfg && cfg.mode === 'grid') p = layoutGrid(cfg, prop, idx, n);
          else if (it.prop.seats && it.prop.seats.length) p = layoutSeats(it.prop.seats, prop, idx, it.h);
          else p = { x: prop.x, y: prop.y };
        }
        var scale = p.scale || 1;
        p = clampTo(scene.bounds, p);
        placed.push({
          session: it.session, actor: it.actor, action: it.action, intent: it.intent,
          x: p.x, y: p.y, scale: scale, propId: it.prop ? it.prop.prop : null,
          effect: it.effect, say: it.say
        });
      });
    });

    var separated = separateActors(placed, scene.bounds);
    return {
      placed: separated.placed,
      collisionPacked: separated.packed,
      hidden: hidden.map(function (it) { return it.session; }),
      offstage: split.off,
      collapse: collapse
    };
  }

  global.Stage = {
    actorBox: actorBox,
    overlapRatio: overlapRatio,
    separateActors: separateActors,
    resolveStage: resolveStage,
    splitByPopulation: splitByPopulation,
    matchUse: matchUse,      // 匯出給 dev-preview 與除錯用
    ruleScore: ruleScore
  };
})(window);
