/* 第 (c) 層的另一半：把三份清單載進來並**驗證**。
 *
 * manifest 是外部資料——使用者自己編輯的 JSON。這裡是系統邊界，
 * 所以要驗型別、驗必要欄位、驗 id 唯一、驗跨檔參照對得上。
 *
 * **驗不過就直接失敗，並且說出是哪一個檔的哪一條壞了。**
 * 不能靜靜退化成「畫得出來但東西不見了」——那會讓人以為是自己設定錯，
 * 而這個面板的整個賣點是「畫面上看到的都說得出來源」。
 */
(function (global) {
  'use strict';

  var IMG_EXT = /\.(gif|png|webp|apng|svg|jpg|jpeg)$/i;

  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function isStr(v) { return typeof v === 'string' && v.length > 0; }

  function fail(where, msg) { throw new Error(where + '：' + msg); }

  // --------------------------------------------------------------- 場景

  /* 沒有宣告 `population` 的場景顯示哪一群。
   *
   * **這一行就是「既有場景行為不變」的保證。** 這一輪之前，板子上只可能出現
   * 這三群（panel.py 的 _snap() 只組三個桶），所以 fallback 必須剛好是它們——
   * 換成「除了已結案以外全部」會讓 night 這種沒宣告的場景多出一批交件的貓，
   * 那是行為變了，不是 fallback。
   *
   * night/scene.json 刻意不宣告 population，它就是這條 fallback 的線上證據。 */
  var DEFAULT_POPULATION = ['working', 'waiting', 'stopped'];

  function validateScene(raw, where) {
    if (!raw || typeof raw !== 'object') fail(where, '不是一個 JSON 物件');
    if (!isStr(raw.id)) fail(where, '缺 id');
    var b = raw.bounds;
    if (!b || !Array.isArray(b.x) || !Array.isArray(b.y) || b.x.length !== 2 || b.y.length !== 2)
      fail(where, 'bounds 要長成 {"x":[最小,最大],"y":[最小,最大]}');
    if (!(b.x[0] < b.x[1]) || !(b.y[0] < b.y[1])) fail(where, 'bounds 的最小值要小於最大值');
    if (raw.roam != null && !Array.isArray(raw.roam)) fail(where, 'roam 要是陣列');
    (raw.roam || []).forEach(function (p, i) {
      if (!isNum(p.x) || !isNum(p.y)) fail(where, 'roam[' + i + '] 缺 x 或 y');
    });
    var bg = raw.background || {};
    if (bg.image && !IMG_EXT.test(bg.image)) fail(where, 'background.image 副檔名不在白名單');
    if (raw.rug && (!isNum(raw.rug.x) || !isNum(raw.rug.y)))
      fail(where, 'rug 要有 x 與 y');
    /* 族群。**繫結寫在資料裡，不寫在 JS 裡**——這一整輪的重點就是
     * 「換一個場景不必改一行程式」，如果哪個場景顯示哪一群是寫在 render() 的
     * if 裡，那新增場景就又回到要改 JS。
     *
     * 打錯字要在這裡就吵出來：'close' 少一個 d 的症狀是**一個空場景**，
     * 而空場景與「真的沒有已結案的貓」在畫面上長得一模一樣。 */
    var pop = raw.population;
    if (pop != null) {
      if (!Array.isArray(pop) || !pop.length)
        fail(where, 'population 要是非空陣列（可用：' + global.Actions.GROUPS.join(' / ') + '）');
      pop.forEach(function (g, i) {
        if (global.Actions.GROUPS.indexOf(g) < 0)
          fail(where, 'population[' + i + '] 不是認得的族群：' + g
            + '（可用：' + global.Actions.GROUPS.join(' / ') + '）');
      });
    }
    return {
      id: raw.id, label: raw.label || raw.id,
      background: bg, overlay: raw.overlay || null,
      rug: raw.rug || null,
      population: pop ? pop.slice() : DEFAULT_POPULATION.slice(),
      populationDeclared: pop != null,
      bounds: b, roam: raw.roam || [], base: raw.__base || ''
    };
  }

  // --------------------------------------------------------------- 擺設

  function validateProps(raw, scene, where) {
    if (!raw || !Array.isArray(raw.props)) fail(where, '缺 props 陣列');
    var byId = {}, list = [];
    raw.props.forEach(function (p, i) {
      var at = where + ' props[' + i + ']';
      if (!isStr(p.id)) fail(at, '缺 id');
      if (byId[p.id]) fail(at, 'id 重複：' + p.id);
      if (!isNum(p.x) || !isNum(p.y)) fail(at, '缺 x 或 y');
      /* 座標超出場景邊界不是「畫出去一點」，是這個擺設永遠不會被看到。
       * 寧可在載入時吵，不要讓人對著空畫面猜。 */
      if (p.x < scene.bounds.x[0] - 12 || p.x > scene.bounds.x[1] + 12
        || p.y < scene.bounds.y[0] - 12 || p.y > scene.bounds.y[1] + 12)
        fail(at, 'x/y (' + p.x + ',' + p.y + ') 落在場景 bounds 之外，畫出來看不到');
      var art = p.art || {};
      if (art.image) {
        if (!IMG_EXT.test(art.image)) fail(at, 'art.image 副檔名不在白名單：' + art.image);
      } else if (art.vector) {
        if (!global.PropArt.get(art.vector)) fail(at, '沒有這個內建擺設美術：' + art.vector);
      } else {
        fail(at, 'art 要有 image 或 vector 其中一個');
      }
      var prop = {
        id: p.id, x: p.x, y: p.y, label: p.label || '',
        art: art, base: raw.__base || '', z: p.z == null ? 0 : p.z
      };
      byId[p.id] = prop; list.push(prop);
    });
    return { id: raw.id || 'props', label: raw.label || raw.id || 'props', byId: byId, list: list };
  }

  // --------------------------------------------------------------- 關係

  function validateRelations(raw, props, where) {
    if (!raw || typeof raw !== 'object') fail(where, '不是一個 JSON 物件');
    var gives = raw.propGives || [];
    if (!Array.isArray(gives)) fail(where, 'propGives 要是陣列');
    var seen = {};
    gives.forEach(function (e, i) {
      var at = where + ' propGives[' + i + ']';
      if (!isStr(e.prop)) fail(at, '缺 prop');
      /* 指到不存在的擺設是最常見的手滑，而且症狀是「什麼都沒發生」。
       * 這一條驗證的存在理由就是把那個沉默變成一句話。 */
      if (!props.byId[e.prop]) fail(at, '指到不存在的擺設 id：' + e.prop);
      if (seen[e.prop]) fail(at, '同一個擺設寫了兩條 propGives：' + e.prop);
      seen[e.prop] = 1;
      if (!Array.isArray(e.gives) || !e.gives.length) fail(at, 'gives 要是非空陣列');
      e.gives.forEach(function (g) { if (!isStr(g)) fail(at, 'gives 裡有非字串'); });
      if (e.layout && ['column', 'grid'].indexOf(e.layout.mode) < 0)
        fail(at, 'layout.mode 只支援 column / grid，收到：' + e.layout.mode);
      ['maxRows','maxSpan','minGap'].forEach(function (key) {
        var value = e.layout && e.layout[key];
        if (value != null && (!isNum(value) || value <= 0 ||
            (key === 'maxRows' && !Number.isInteger(value))))
          fail(at, 'layout.' + key + ' 必須是正' + (key === 'maxRows' ? '整數' : '數'));
      });
      if (e.seats && !Array.isArray(e.seats)) fail(at, 'seats 要是陣列');
      if (e.collapseAfter != null && !(isNum(e.collapseAfter) && e.collapseAfter > 0))
        fail(at, 'collapseAfter 要是正整數');
    });
    var uses = raw.actorUses || [];
    if (!Array.isArray(uses)) fail(where, 'actorUses 要是陣列');
    uses.forEach(function (r, i) {
      var at = where + ' actorUses[' + i + ']';
      if (r.prop != null && r.prop !== '*' && !props.byId[r.prop])
        fail(at, '指到不存在的擺設 id：' + r.prop);
      if (r.can != null && typeof r.can !== 'boolean') fail(at, 'can 要是 true/false');
      if (r.does != null && !isStr(r.does)) fail(at, 'does 要是字串');
    });
    return { id: raw.id || 'relations', label: raw.label || raw.id || 'relations',
      propGives: gives, actorUses: uses };
  }

  // --------------------------------------------------------------- 角色

  function validateActor(raw, where) {
    if (!raw || typeof raw !== 'object') fail(where, '不是一個 JSON 物件');
    if (!isStr(raw.id)) fail(where, '缺 id');
    var kind = raw.kind || 'sprite';
    if (['sprite', 'vector'].indexOf(kind) < 0) fail(where, 'kind 只支援 sprite / vector');
    if (kind === 'vector') {
      var built = global.VectorActors.get(raw.id);
      if (!built) fail(where, 'kind 是 vector 但沒有這個內建角色：' + raw.id);
      return built;
    }
    var frames = raw.frames || {};
    var names = Object.keys(frames);
    if (!names.length) fail(where, 'sprite 角色至少要有一個 frames');
    names.forEach(function (k) {
      if (!isStr(frames[k]) || !IMG_EXT.test(frames[k]))
        fail(where, 'frames.' + k + ' 不是允許的圖檔：' + frames[k]);
      if (/[\/\\]|\.\./.test(frames[k]))
        fail(where, 'frames.' + k + ' 不可以含路徑分隔或 ..：' + frames[k]);
    });
    /* 沒有 default 又沒有 fallback，就等著某個動作開天窗。
     * 在載入時講出來，比讓使用者某天看到一格空白好。 */
    if (!frames['default'] && !raw.fallback)
      fail(where, '沒有 frames.default 就必須指定 fallback（例如 "vector:soft-cat"）');
    if (raw.fallback && !/^vector:[A-Za-z0-9_-]+$/.test(raw.fallback))
      fail(where, 'fallback 只支援 "vector:<內建角色 id>"');
    if (raw.fallback && !global.VectorActors.get(raw.fallback.split(':')[1]))
      fail(where, 'fallback 指到不存在的內建角色：' + raw.fallback);
    return {
      id: raw.id, label: raw.label || raw.id, kind: 'sprite',
      size: raw.size || { w: 66, h: 60 },
      base: raw.__base || '', frames: frames,
      fallback: raw.fallback || 'vector:soft-cat',
      anims: raw.anims || {},
      identity: raw.identity || { mode: 'collar' },
      coats: raw.coats || (global.VectorActors.get('soft-cat') || {}).coats || []
    };
  }

  // --------------------------------------------------------------- 組裝

  /**
   * @param catalog /api/world 回傳的目錄
   * @param pick    {actor, props, scene, relations} —— 各自是一個 id
   * @returns {Promise<{actor,props,scene,relations,errors:[]}>}
   */
  function buildWorld(catalog, pick) {
    var errors = [];
    function step(where, fn) {
      try { return fn(); }
      catch (e) { errors.push(String(e.message || e)); return null; }
    }
    var sceneRaw = catalog.scenes[pick.scene] || catalog.scenes[Object.keys(catalog.scenes)[0]];
    var propsRaw = catalog.props[pick.props] || catalog.props[Object.keys(catalog.props)[0]];
    var relRaw = catalog.relations[pick.relations] || catalog.relations[Object.keys(catalog.relations)[0]];
    var actorRaw = catalog.actors[pick.actor] || catalog.actors[Object.keys(catalog.actors)[0]];

    var scene = step('scene', function () { return validateScene(sceneRaw, '場景 ' + pick.scene); });
    var props = scene && step('props', function () { return validateProps(propsRaw, scene, '擺設 ' + pick.props); });
    var relations = props && step('relations', function () { return validateRelations(relRaw, props, '關係 ' + pick.relations); });
    var actor = step('actor', function () { return validateActor(actorRaw, '角色 ' + pick.actor); });

    return { scene: scene, props: props, relations: relations, actor: actor, errors: errors };
  }

  /* 研究過的先例（The Sims 的 smart object、Shimeji 的 affordance）都在同一個地方跌倒：
   * 擺設宣告了一個動作，但沒有人畫得出它專屬的樣子，於是**畫面上跟預設姿勢一模一樣**，
   * 而資料上看起來一切正常。這正是這個 repo 上一輪踩過的
   * 「六色毛色資料上不同、畫面上相同」的同一種錯。
   *
   * 這不是錯誤（退到預設是刻意的），是**警告**：你以為加了一個新互動，
   * 但看的人分不出來。回傳分不出來的那些動作名。 */
  function hasOwnLook(actor, action) {
    if (actor.kind === 'sprite') return !!(actor.frames || {})[action];
    /* 向量角色的 poses 通常只有一個 default 函式，內部再 if 分支——
     * 所以「有沒有 poses[action]」問不出真相（第一版就是這樣誤報了
     * asking/blocked/sleeping 這三個明明畫得不一樣的動作）。
     * 改成由角色自己宣告它視覺上真的區分哪些動作。 */
    return !!(actor.poses || {})[action] || (actor.distinct || []).indexOf(action) >= 0;
  }

  function hasOwnAnim(actor, action) {
    // 動作本身也是訊號：只有動畫不同也算分得出來
    return Object.prototype.hasOwnProperty.call(actor.anims || {}, action);
  }

  function indistinctActions(world) {
    if (!world || !world.relations || !world.actor) return [];
    var declared = {};
    (world.relations.propGives || []).forEach(function (e) {
      (e.gives || []).forEach(function (g) { declared[g] = 1; });
    });
    var a = world.actor;
    return Object.keys(declared).filter(function (act) {
      return !hasOwnLook(a, act) && !hasOwnAnim(a, act);
    }).sort();
  }

  // Keep existing assignments; balance only newcomers in stable task-ID order.
  function assignActors(sessions, pool, previous) {
    var ids = Array.from(new Set(pool)), result = Object.assign(Object.create(null), previous);
    if (!ids.length) return result;
    var counts = Object.create(null);
    ids.forEach(function (id) { counts[id] = 0; });
    var tasks = Array.from(new Set(sessions.map(function (s) { return String(s.id); }))).sort();
    tasks.forEach(function (id) { if (ids.includes(result[id])) counts[result[id]]++; });
    tasks.forEach(function (id) {
      if (ids.includes(result[id])) return;
      var least = Math.min.apply(null, ids.map(function (actor) { return counts[actor]; }));
      var candidates = ids.filter(function (actor) { return counts[actor] === least; });
      var actor = candidates[global.Actions.stableHash(id) % candidates.length];
      result[id] = actor; counts[actor]++;
    });
    return result;
  }

  global.World = {
    assignActors: assignActors,
    DEFAULT_POPULATION: DEFAULT_POPULATION,
    buildWorld: buildWorld,
    indistinctActions: indistinctActions,
    validateScene: validateScene,
    validateProps: validateProps,
    validateRelations: validateRelations,
    validateActor: validateActor
  };
})(window);
