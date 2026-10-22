/* OS-level worker pets (pets.html; native macOS shell: pets/ChillPets).
 *
 * The desktop world is a complete view of tracked, non-closed worker sessions from /api/state.
 * /api/open-items contributes attention context only; it must never decide which pets exist.
 * One pet identity is stable per session. A single comic bubble rotates through new worker
 * updates, with a slow reminder interval when nothing has changed. */
(function (global) {
  'use strict';

  var esc = global.PanelEscape.esc;
  var SESSION_RE = /^[0-9a-f]{8}$/;
  var CFG = null, ITEMS = [], DECISIONS = [], ORCH_DATA = {current:'',presence:'unknown',state:'',label:''}, timer = null, speakerTimer = null, layoutFrame = 0, stopped = false, initialized = false, loading = false, requestController = null;
  var CURRENT = '', CURRENT_DECISION = '', DECISION_TOKEN = '', DECISION_ERROR = '', DECISION_BUSY = false, PAUSED = false, QUIET = false, CADENCE = 30000;
  var SEEN_KEY = 'chill-pets-spoken-v2', PREF_KEY = 'chill-pets-prefs-v2', DISMISSED_KEY = 'chill-pets-decisions-hidden-v1';
  var SEEN = readJson(SEEN_KEY, {}), PREFS = readJson(PREF_KEY, {}), DISMISSED = readJson(DISMISSED_KEY, {});
  /* Use the existing stage resolver for stable desktop positions and session poses.
     Only the stage coordinates change; action and appearance remain the main panel's. */
  var DESKTOP_WORLD = {
    scene:{id:'desktop',bounds:{x:[5,95],y:[8,92]},population:['working','waiting','stopped','delivered','closed','unknown'],
      roam:[{x:9,y:79},{x:25,y:89},{x:42,y:75},{x:59,y:87},{x:77,y:74},{x:91,y:86}]},
    props:{byId:Object.create(null),list:[]},relations:{propGives:[],actorUses:[]}
  };

  function readJson(key, fallback) {
    try { return JSON.parse(global.localStorage.getItem(key) || 'null') || fallback; }
    catch (e) { return fallback; }
  }
  function saveJson(key, value) {
    try { global.localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* optional preference */ }
  }
  function stableIndex(id, count) {
    return global.Actions && global.Actions.stableHash
      ? global.Actions.stableHash(String(id)) % count
      : Array.from(String(id)).reduce(function (n, c) { return (n * 31 + c.charCodeAt(0)) >>> 0; }, 7) % count;
  }
  function actorFor(item) {
    var pool = global.VectorActors && global.VectorActors.list ? global.VectorActors.list() : [];
    var configured = (CFG && CFG.actorPool || []).map(function (id) {
      return global.VectorActors && global.VectorActors.get(id);
    }).filter(Boolean);
    pool = configured.length ? configured : pool;
    if (!pool.length) return global.VectorActors && global.VectorActors.get((CFG && CFG.actor) || 'soft-cat');
    if (item.role === 'orchestrator') return global.VectorActors.get('bold-pup') || pool[0];
    if (item.role === 'decision-inbox') return global.VectorActors.get('classic-cat') || pool[pool.length - 1];
    return pool[stableIndex(item.ref, pool.length)];
  }
  function rolePets() {
    var presence=ORCH_DATA.presence, orchGroup=presence==='alive'?'working':presence==='idle'?'delivered':presence==='gone'?'stopped':'unknown';
    return [
      {ref:'role:orchestrator',id:'role:orchestrator',role:'orchestrator',title:'總管 · '+cleanLine(ORCH_DATA.label||ORCH_DATA.current||'orchestrator',48),group:orchGroup,pose:orchGroup==='working'?'work':orchGroup==='delivered'?'deliver':'',says:[]},
      {ref:'role:decision-inbox',id:'role:decision-inbox',role:'decision-inbox',title:'決策 inbox',group:DECISIONS.length?'waiting':'unknown',pose:DECISIONS.length?'question':'',says:[]}
    ];
  }
  function stateLabel(item) {
    if (item.role === 'orchestrator') return item.group === 'working' ? '正在統籌' : item.group === 'delivered' ? '本輪完成' : item.group === 'stopped' ? '已離線' : '狀態未知';
    if (item.role === 'decision-inbox') return DECISIONS.length ? '等你決定 · '+DECISIONS.length : '目前沒有待決策';
    return ({working:'工作中', waiting:'等你回覆', blocked:'等待核可', delivered:'待驗收',
      stopped:'已停止', unknown:'狀態未知'})[item.group] || '狀態未知';
  }
  function actionFor(item) {
    if (item.group === 'blocked') return 'blocked';
    if (item.group === 'waiting') return 'asking';
    if (item.group === 'delivered') return 'delivered';
    if (item.group === 'stopped') return 'sleeping';
    if (item.group === 'working') return 'working';
    return 'idle';
  }
  function bubbleText(item) {
    if (item.group === 'blocked') return '有一次工具呼叫等你核可。';
    if (item.group === 'waiting') return (item.says && item.says[0]) || '我有一個問題等你回覆。';
    if (item.group === 'delivered') return '我已交件，等你看過並驗收。';
    if (item.group === 'stopped') return '我目前已停止，沒有新的工作進度。';
    if (item.group === 'working') return (item.says && item.says[0]) || '我正在處理目前的工作。';
    return '目前讀不到我的最新進度。';
  }
  function cleanLine(value, max) {
    return String(value || '').replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, max || 80);
  }
  function normalizeState(snapshot) {
    var cats = (snapshot && Array.isArray(snapshot.cats) ? snapshot.cats : []).filter(function (cat) {
      return cat && cat.id && cat.group !== 'closed';
    }).map(function (cat) {
      return {ref:String(cat.id), id:String(cat.id), title:cleanLine(cat.name || cat.id, 90),
        group:cat.pose === 'sign' ? 'blocked' : (cat.group || 'unknown'), pose:cat.pose || '', waking:!!cat.waking,
        says:Array.isArray(cat.says) ? cat.says.map(function (s) { return cleanLine(s, 80); }).filter(Boolean) : [],
        stale_h:typeof cat.stale_h === 'number' ? cat.stale_h : null,
        action:{kind:'session', id:String(cat.id)}};
    });
    /* Older delivered workers are still tracked, though the main board only returns their
       compact hidden summary. Keep them visible in the roster without inventing a progress quote. */
    var hidden = snapshot && snapshot.groups && Array.isArray(snapshot.groups.hidden) ? snapshot.groups.hidden : [];
    hidden.forEach(function (cat) {
      if (!cat || !cat.id || cats.some(function (row) { return row.id === String(cat.id); })) return;
      cats.push({ref:String(cat.id), id:String(cat.id), title:cleanLine(cat.name || cat.id, 90),
        group:'delivered', pose:'deliver', says:[], stale_h:cat.stale_h,
        action:{kind:'session', id:String(cat.id)}});
    });
    return cats;
  }
  function selectPets(items) { return (items || []).slice(); }
  function fingerprint(item) { return [item.group, bubbleText(item)].join('|'); }
  function decisionFingerprint(d) { return [d.title,d.question,(d.options||[]).map(function(o){return o.key+':'+o.text;}).join('|')].join('\n'); }
  function urgent(item) { return item.group === 'blocked' || item.group === 'waiting'; }
  function unseen(item, now) {
    var row = SEEN[item.ref], fp = fingerprint(item);
    if (!row || row.fingerprint !== fp) return true;
    return now - Number(row.at || 0) >= ((CFG && CFG.remindMs) || 300000);
  }
  function eligible(item) { return !QUIET || urgent(item); }
  function recordSpoken(item) {
    SEEN[item.ref] = {fingerprint:fingerprint(item), at:Date.now()};
    saveJson(SEEN_KEY, SEEN);
  }
  function pruneSeen() {
    var active = Object.create(null);
    ITEMS.forEach(function (item) { active[item.ref] = true; });
    Object.keys(SEEN).forEach(function (id) { if (!active[id]) delete SEEN[id]; });
    var ids = Object.keys(SEEN);
    if (ids.length > 128) {
      ids.sort(function (a,b) { return Number((SEEN[b] || {}).at || 0) - Number((SEEN[a] || {}).at || 0); });
      ids.slice(128).forEach(function (id) { delete SEEN[id]; });
    }
    saveJson(SEEN_KEY, SEEN);
  }
  function chooseSpeaker(forceNext) {
    var openDecisions = DECISIONS.filter(function(d){return d.status==='open';});
    var currentDecision = openDecisions.find(function(d){return d.id===CURRENT_DECISION;});
    if (currentDecision) { renderBubble(); return; }
    CURRENT_DECISION = '';
    var pending = openDecisions.filter(function(d){return !DISMISSED[d.id] || DISMISSED[d.id].fingerprint!==decisionFingerprint(d);});
    if (pending.length) { CURRENT_DECISION = pending[0].id; DECISION_ERROR=''; renderBubble(); return; }
    if (!ITEMS.length) { CURRENT = ''; renderBubble(); return; }
    var now = Date.now(), all = ITEMS.filter(eligible);
    if (!all.length) { CURRENT = ''; renderBubble(); return; }
    var newItems = all.filter(function (item) { return unseen(item, now); });
    var queue = newItems.length ? newItems : all.filter(function (item) {
      var last = Number((SEEN[item.ref] || {}).at || 0);
      return now - last >= ((CFG && CFG.remindMs) || 300000);
    });
    if (!queue.length && forceNext) queue = all;
    if (!queue.length) { CURRENT = ''; renderBubble(); return; }
    var currentIndex = all.findIndex(function (item) { return item.ref === CURRENT; });
    queue.sort(function (a, b) {
      var rank = function (item) { return item.group === 'blocked' ? 0 : item.group === 'waiting' ? 1 : 2; };
      return rank(a) - rank(b);
    });
    var next = queue.find(function (item) { return all.indexOf(item) > currentIndex; }) || queue[0];
    CURRENT = next.ref;
    recordSpoken(next);
    renderBubble();
  }
  function bubbleMarkup(item) {
    var decision = DECISIONS.find(function(d){return d.id===CURRENT_DECISION && d.status==='open';});
    if (decision) {
      var options = (decision.options||[]).map(function(o){return '<button type="button" data-decision-choice="'+esc(o.key)+'" data-decision-id="'+esc(decision.id)+'">'+esc(o.key)+' · '+esc(o.text)+'</button>';}).join('');
      return '<div class="bubble decision needs-human" data-ref="'+esc(decision.session||'')+'" role="alert">'
        + '<div class="bubble-head"><strong>需要你決定 · '+esc(decision.urgency==='urgent'?'緊急':'決策收件匣')+'</strong><span>尚未回覆</span></div>'
        + (DECISION_ERROR?'<div class="bubble-error" role="status">'+esc(DECISION_ERROR)+'</div>':'')
        + '<div class="bubble-text"><b>'+esc(decision.title)+'</b><br>'+esc(decision.question.slice(0,700))+'</div>'
        + (options?'<div class="bubble-actions decision-options">'+options+'</div>':'')
        + '<div class="bubble-actions"><button type="button" data-decision-open="'+esc(decision.id)+'">前往決策收件匣</button><button type="button" data-decision-dismiss="'+esc(decision.id)+'">暫時隱藏</button></div></div>';
    }
    if (!item) return '<div class="bubble quiet-empty"><span>目前沒有新的進度播報</span><small>所有 worker 仍顯示在上方狀態列</small></div>';
    var kind = item.group === 'waiting' ? 'thought' : 'speech';
    var text = bubbleText(item);
    return '<div class="bubble '+kind+'" data-ref="'+esc(item.ref)+'" role="status">'
      + '<div class="bubble-head"><strong>'+esc(item.title)+'</strong><span>'+esc(stateLabel(item))+'</span></div>'
      + '<div class="bubble-text">'+esc(text)+'</div>'
      + '<div class="bubble-foot">'+esc(item.group === 'working' ? 'worker 最新摘要' : stateLabel(item) + ' · session 狀態')+'</div>'
      + '<div class="bubble-actions"><button type="button" data-ref="'+esc(item.ref)+'" data-pet-action="open" aria-label="開啟 '+esc(item.title)+' 的 worker 詳情">查看 worker</button>'
      + '<button type="button" data-ref="'+esc(item.ref)+'" data-pet-action="next">下一則</button>'
      + '<button type="button" data-ref="'+esc(item.ref)+'" data-pet-action="ack">已看到</button></div></div>';
  }
  function renderBubble() {
    var host = document.getElementById('bubble');
    if (!host) return;
    var item = ITEMS.find(function (row) { return row.ref === CURRENT; }) || null;
    host.innerHTML = bubbleMarkup(item);
    host.hidden = false;
    host.style.zIndex = '2147483647';
    reportRects();
  }
  function render() {
    var host = document.getElementById('pets-list');
    if (!host || !CFG) return;
    var scrollLeft = host.scrollLeft;
    var visible = selectPets(ITEMS).concat(rolePets());
    host.innerHTML = visible.map(function (item) {
      var actor = actorFor(item), action = global.Actions.actionForSession({pose:item.pose}), look = lookFor(item);
      var art = global.Appearance.drawActor(actor, action, item.ref).html;
      var title = item.title + ' · ' + stateLabel(item);
      return '<button type="button" class="pet '+(item.role?'role-pet role-'+esc(item.role):'')+'" data-role="'+esc(item.role||'')+'" data-ref="'+esc(item.ref)+'" data-state="'+esc(item.group)+'"'
        + ' aria-label="'+esc(title)+'" aria-pressed="'+(CURRENT === item.ref)+'" title="'+esc(title)+'">'
        + '<span class="pet-art '+esc(look.motion)+'" style="--ring:var(--'+esc(look.ring)+')">'+art+'</span>'
        + (item.role?'<span class="role-mark">'+(item.role==='orchestrator'?'總管':'決策 inbox')+'</span>':'')
        + '<span class="pet-tag">'+esc(item.title)+'</span><span class="pet-state"><i aria-hidden="true"></i>'+esc(stateLabel(item))+'</span></button>';
    }).join('');
    host.scrollLeft = scrollLeft;
    var counts = ITEMS.reduce(function (out, item) { out[item.group] = (out[item.group] || 0) + 1; return out; }, {});
    var summary = document.getElementById('fleet-summary');
    if (summary) summary.textContent = ITEMS.length + ' workers · '+DECISIONS.length+' 筆待決策';
    var list = document.getElementById('missing-summary');
    var missing = (((window.__petsSnapshot || {}).groups || {}).missing || []).length;
    if (list) { list.textContent = missing ? missing + ' 支 agent 無法列出 session 明細' : ''; list.hidden = !missing; }
    positionPets();
    reportRects();
  }
  function positionPets() {
    var nodes = Array.from(document.querySelectorAll('.pet'));
    var sessions = ITEMS.concat(rolePets()).map(function (item) {
      return {id:item.ref,name:item.title,group:item.group === 'blocked' ? 'waiting' : item.group,
        pose:item.pose,waking:item.waking,says:item.says,role:item.role};
    });
    if (!DESKTOP_WORLD) return;
    var placed = global.Stage.resolveStage(sessions, DESKTOP_WORLD, {actorForSession:actorFor}).placed;
    var byId = Object.create(null);
    placed.forEach(function (spot) { byId[String(spot.session.id)] = spot; });
    nodes.forEach(function (el) {
      var spot = byId[el.dataset.ref]; if (!spot) return;
      el.style.left = spot.x + '%'; el.style.top = spot.y + '%';
      el.style.transform = 'translate(-50%,-50%) scale(' + (spot.scale || 1) + ')';
      var art = el.querySelector('.pet-art');
      if (art) {
        var look = global.Appearance.drawActor(spot.actor, spot.action, spot.session.id);
        art.className = 'pet-art ' + (look.anim || ''); art.innerHTML = look.html;
      }
    });
    scheduleLayoutRefresh();
  }
  function scheduleLayoutRefresh() {
    if (stopped || layoutFrame) return;
    var until = Date.now() + 1150, last = 0;
    function tick(now) {
      layoutFrame = 0;
      if (stopped) return;
      if (now - last >= 32) { reportRects(); last = now; }
      if (Date.now() < until) layoutFrame = global.requestAnimationFrame(tick);
    }
    layoutFrame = global.requestAnimationFrame(tick);
  }
  function motionFor(item) {
    if (item.group === 'blocked' || item.group === 'waiting') return 'perk';
    if (item.group === 'delivered') return 'present';
    if (item.group === 'stopped') return 'sleepy';
    if (item.group === 'working') return 'walk';
    return '';
  }
  function lookFor(item) {
    var ring = item.group === 'blocked' ? 'danger' : item.group === 'waiting' ? 'warn'
      : item.group === 'delivered' ? 'success' : item.group === 'stopped' ? 'muted' : 'line';
    return {action:actionFor(item), motion:motionFor(item), ring:ring};
  }
  function linkFor(item, origin) {
    var sid = String((item && item.action && item.action.id) || (item && item.ref) || '').slice(0, 8);
    return SESSION_RE.test(sid) ? origin + '/#session=' + sid : origin + '/?view=open';
  }
  function post(msg) {
    var h = global.webkit && global.webkit.messageHandlers && global.webkit.messageHandlers.pets;
    if (h) { h.postMessage(msg); return; }
    if (typeof global.__petsBridge === 'function') { global.__petsBridge(msg); return; }
    if (msg.type === 'open') global.open(msg.url, '_blank', 'noopener');
  }
  function reportRects() {
    var bubble = document.getElementById('bubble');
    if (bubble) {
      var activeDecision = DECISIONS.find(function(d){return d.id===CURRENT_DECISION && d.status==='open';});
      var petRef = activeDecision ? 'role:decision-inbox' : CURRENT;
      var pet = petRef && Array.from(document.querySelectorAll('.pet')).find(function (el) { return el.dataset.ref === petRef; });
      var card = bubble.querySelector('.bubble');
      if (card && pet) {
        var r = (pet.querySelector('.pet-art') || pet).getBoundingClientRect();
        var width = bubble.offsetWidth, height = bubble.offsetHeight, vw = global.innerWidth || 1440, vh = global.innerHeight || 900;
        var gap = 14, margin = 8, cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        var candidates = [
          {side:'top',x:cx-width/2,y:r.top-height-gap,cls:'tail-down'},
          {side:'bottom',x:cx-width/2,y:r.bottom+gap,cls:'tail-up'},
          {side:'left',x:r.left-width-gap,y:cy-height/2,cls:'tail-right'},
          {side:'right',x:r.right+gap,y:cy-height/2,cls:'tail-left'}
        ];
        var obstacles = Array.from(document.querySelectorAll('.pet, #fleet-controls, #missing-summary')).filter(function (el) { return el !== pet && !el.hidden && el.offsetWidth; }).map(function (el) { return el.getBoundingClientRect(); });
        function overlap(a,b) { return Math.max(0,Math.min(a.x+a.w,b.right)-Math.max(a.x,b.left))*Math.max(0,Math.min(a.y+a.h,b.bottom)-Math.max(a.y,b.top)); }
        candidates.forEach(function (c) {
          c.x = Math.max(margin, Math.min(vw-width-margin, c.x)); c.y = Math.max(margin, Math.min(vh-height-margin, c.y));
          var rect={x:c.x,y:c.y,w:width,h:height};
          c.score = Math.max(0,margin-(c.side==='left'?r.left:c.side==='right'?vw-r.right:c.side==='top'?r.top:vh-r.bottom))*10000;
          obstacles.forEach(function (o) { c.score += overlap(rect,o)*4; });
          c.score += Math.abs(c.x-(cx-width/2)) + Math.abs(c.y-(cy-height/2))*.15;
        });
        candidates.sort(function (a,b) { return a.score-b.score; });
        var chosen = candidates[0];
        bubble.style.left=chosen.x+'px'; bubble.style.top=chosen.y+'px';
        ['tail-down','tail-up','tail-left','tail-right'].forEach(function (cls) { card.classList.toggle(cls, cls===chosen.cls); });
        var br=card.getBoundingClientRect();
        card.style.setProperty('--tail-x',Math.max(18,Math.min(br.width-28,cx-br.left))+'px');
        card.style.setProperty('--tail-y',Math.max(18,Math.min(br.height-28,cy-br.top))+'px');
      } else if (card) {
        bubble.style.left='10px'; bubble.style.top='8px';
      }
    }
    var nodes = Array.from(document.querySelectorAll('.pet, #fleet-controls, #bubble')).filter(function (el) { return !el.hidden && el.offsetWidth; });
    nodes.sort(function (a,b) { return a.id === 'bubble' ? -1 : b.id === 'bubble' ? 1 : a.id === 'fleet-controls' ? -1 : b.id === 'fleet-controls' ? 1 : 0; });
    var rects = nodes.map(function (el) { var r=el.getBoundingClientRect(); return {x:Math.round(r.left),y:Math.round(r.top),w:Math.round(r.width),h:Math.round(r.height)}; });
    post({type:'rects', rects:rects});
  }
  function wire(host) {
    host.addEventListener('click', function (e) {
      var button = e.target.closest('button');
      if (!button) return;
      var item = ITEMS.find(function (row) { return row.ref === button.dataset.ref; });
      if (button.matches('.pet') && item) {
        CURRENT = item.ref; render(); renderBubble();
        post({type:'open', url:linkFor(item, global.location.origin)});
        return;
      }
      if (button.matches('.pet') && button.dataset.role) {
        post({type:'open',url:global.location.origin+(button.dataset.role==='decision-inbox'?'/?view=decisions':'/?view=focus')});
        return;
      }
      var action = button.dataset.petAction;
      if (button.dataset.decisionDismiss) { dismissDecision(button.dataset.decisionDismiss); return; }
      if (button.dataset.decisionOpen) { openDecisionInbox(button.dataset.decisionOpen); return; }
      if (button.dataset.decisionChoice) { answerDecision(button.dataset.decisionId, button.dataset.decisionChoice); return; }
      if (action === 'next') { chooseSpeaker(true); return; }
      if (action === 'open' && item) { post({type:'open', url:linkFor(item, global.location.origin)}); return; }
      if (action === 'ack' && item) {
        SEEN[item.ref] = {fingerprint:fingerprint(item), at:Date.now()}; saveJson(SEEN_KEY, SEEN);
        chooseSpeaker(false); return;
      }
      if (button.id === 'bubble-pause') {
        PAUSED = !PAUSED; button.setAttribute('aria-pressed', String(PAUSED)); button.textContent = PAUSED ? '恢復播報' : '暫停';
        saveJson(PREF_KEY, {paused:PAUSED, quiet:QUIET, cadence:CADENCE});
      } else if (button.id === 'bubble-quiet') {
        QUIET = !QUIET; button.setAttribute('aria-pressed', String(QUIET)); button.textContent = QUIET ? '安靜中' : '安靜';
        if (QUIET && item && !urgent(item)) chooseSpeaker(false);
        saveJson(PREF_KEY, {paused:PAUSED, quiet:QUIET, cadence:CADENCE});
      } else if (button.id === 'bubble-next') chooseSpeaker(true);
    });
    host.addEventListener('change', function (e) {
      if (e.target.id !== 'bubble-cadence') return;
      CADENCE = Math.max(10000, Number(e.target.value) || 30000);
      clearInterval(speakerTimer); speakerTimer = setInterval(function () { if (!PAUSED) chooseSpeaker(false); }, CADENCE);
      saveJson(PREF_KEY, {paused:PAUSED, quiet:QUIET, cadence:CADENCE});
    });
  }
  function dismissDecision(id) {
    var d=DECISIONS.find(function(row){return row.id===id;}); if(!d) return;
    DISMISSED[id]={fingerprint:decisionFingerprint(d),at:Date.now()};
    var keys=Object.keys(DISMISSED).sort(function(a,b){return Number(DISMISSED[b].at||0)-Number(DISMISSED[a].at||0);});
    keys.slice(100).forEach(function(key){delete DISMISSED[key];});
    saveJson(DISMISSED_KEY,DISMISSED); CURRENT_DECISION=''; DECISION_ERROR=''; chooseSpeaker(false);
  }
  function openDecisionInbox(id) {
    post({type:'open',url:global.location.origin+'/?view=decisions&decision='+encodeURIComponent(id)});
  }
  async function refreshDecisionToken(signal) {
    var r=await fetch('/api/token',{cache:'no-store',signal:signal});
    var j=await r.json().catch(function(){return {};});
    if(!r.ok||typeof j.token!=='string'||!j.token) throw new Error('無法取得回覆授權');
    DECISION_TOKEN=j.token;
  }
  async function answerDecision(id,choice) {
    if(DECISION_BUSY||!/^[0-9a-f]{12}$/.test(id)||!DECISIONS.some(function(d){return d.id===id&&d.status==='open';})) return;
    DECISION_BUSY=true;
    DECISION_ERROR='送出回覆中…'; renderBubble();
    try {
      if(!DECISION_TOKEN) await refreshDecisionToken();
      var url='/api/decisions/'+id+'/answer', opts={method:'POST',headers:{'Content-Type':'application/json','X-Panel-Token':DECISION_TOKEN},body:JSON.stringify({choice:choice,text:'',also_session:false})};
      var r=await fetch(url,opts), j=await r.json().catch(function(){return {};});
      if(r.status===403&&j.error==='bad token') { await refreshDecisionToken(); opts.headers['X-Panel-Token']=DECISION_TOKEN; r=await fetch(url,opts); j=await r.json().catch(function(){return {};}); }
      if(!r.ok) throw new Error(j.message||'回覆失敗');
      DECISIONS=DECISIONS.map(function(d){return d.id===id?Object.assign({},d,j.decision||{status:'answered'}):d;});
      delete DISMISSED[id]; saveJson(DISMISSED_KEY,DISMISSED); CURRENT_DECISION=''; DECISION_ERROR=''; chooseSpeaker(false);
    } catch(e) { DECISION_ERROR=e.message||'回覆失敗'; renderBubble(); }
    finally { DECISION_BUSY=false; }
  }
  function chrome() {
    var header = document.getElementById('fleet-controls');
    if (!header) return;
    header.innerHTML = '<span id="fleet-summary">Loading workers…</span>'
      + '<button type="button" id="bubble-pause" aria-pressed="'+PAUSED+'">'+(PAUSED?'恢復播報':'暫停')+'</button>'
      + '<button type="button" id="bubble-quiet" aria-pressed="'+QUIET+'">'+(QUIET?'安靜中':'安靜')+'</button>'
      + '<label class="cadence-label">播報 <select id="bubble-cadence" aria-label="進度播報頻率">'
      + '<option value="15000">15 秒</option><option value="30000">30 秒</option><option value="60000">1 分鐘</option></select></label>';
    var select = document.getElementById('bubble-cadence'); select.value = String(CADENCE);
  }
  async function load() {
    if (stopped || loading) return;
    loading = true;
    requestController = typeof global.AbortController === 'function' ? new global.AbortController() : null;
    var signal = requestController && requestController.signal;
    try {
      if (!CFG) {
        CFG = await (await fetch('/pets.json', {signal:signal})).json();
        try {
          var worldResponse = await fetch('/api/world', {signal:signal});
          if (worldResponse.ok && global.World) {
            var catalog = await worldResponse.json();
            var worldPick = CFG.worldPick || {actor:'pocket-chibi',props:'pocket',scene:'pocket',relations:'pocket'};
            var built = global.World.buildWorld(catalog.catalog || catalog, worldPick);
            if (built.scene && built.props && built.relations) {
              built.scene = Object.assign({}, built.scene, {
                id:'desktop', bounds:{x:[5,95],y:[8,92]},
                population:['working','waiting','stopped','delivered','closed','unknown'],
                roam:[{x:9,y:79},{x:25,y:89},{x:42,y:75},{x:59,y:87},{x:77,y:74},{x:91,y:86}]
              });
              DESKTOP_WORLD = built;
            }
          }
        } catch (worldError) { /* the desktop stage fallback keeps status pets visible */ }
      }
      var response = await fetch('/api/state', {signal:signal});
      if (stopped) return;
      if (!response.ok) throw new Error('worker status unavailable');
      var snapshot = await response.json();
      window.__petsSnapshot = snapshot;
      ITEMS = normalizeState(snapshot);
      pruneSeen();
      try {
        var decisionResponse=await fetch('/api/decisions',{signal:signal});
        var decisionPayload=await decisionResponse.json().catch(function(){return {};});
        if(decisionResponse.ok) DECISIONS=Array.isArray(decisionPayload.decisions)?decisionPayload.decisions.filter(function(d){return d&&d.status==='open'&&/^[0-9a-f]{12}$/.test(d.id);}):[];
        var dismissedChanged=false;
        Object.keys(DISMISSED).forEach(function(id){var d=DECISIONS.find(function(row){return row.id===id;});if(!d||DISMISSED[id].fingerprint!==decisionFingerprint(d)){delete DISMISSED[id];dismissedChanged=true;}});
        if(dismissedChanged) saveJson(DISMISSED_KEY,DISMISSED);
      } catch(decisionError) { /* 保留上一份決策狀態，短暫 API 中斷不能讓待回覆氣泡消失。 */ }
      try {
        var orchResponse=await fetch('/api/orch/primary',{signal:signal});
        if(orchResponse.ok) ORCH_DATA=await orchResponse.json();
      } catch(orchError) { /* 保留上次 orchestrator 狀態；角色寵物仍顯示為未知。 */ }
      if (stopped) return;
      render();
      var currentDecisionOpen=DECISIONS.some(function(d){return d.id===CURRENT_DECISION&&d.status==='open';});
      var pendingDecision=DECISIONS.some(function(d){return d.status==='open'&&(!DISMISSED[d.id]||DISMISSED[d.id].fingerprint!==decisionFingerprint(d));});
      if (!currentDecisionOpen && (pendingDecision || !ITEMS.some(function (item) { return item.ref === CURRENT; }))) chooseSpeaker(false);
      else renderBubble();
    } catch (e) {
      if (stopped || (e && e.name === 'AbortError')) return;
      ITEMS = [];
      render();
      var host = document.getElementById('bubble');
      if (host) host.innerHTML = '<div class="bubble quiet-empty"><strong>讀不到 worker 狀態</strong><small>確認 Chill Work 面板仍在執行。</small></div>';
      reportRects();
    } finally {
      loading = false;
      requestController = null;
    }
  }
  function init() {
    if (initialized) return;
    initialized = true; stopped = false;
    var host = document.getElementById('pets');
    if (!host) return;
    PAUSED = !!PREFS.paused; QUIET = !!PREFS.quiet; CADENCE = Number(PREFS.cadence) || (CFG && CFG.bubbleCadenceMs) || 30000;
    chrome(); wire(host);
    load().then(function () {
      if (stopped) return;
      timer = setInterval(load, (CFG && CFG.pollMs) || 10000);
      clearInterval(speakerTimer);
      speakerTimer = setInterval(function () { if (!PAUSED) chooseSpeaker(false); }, CADENCE);
    });
    global.addEventListener('resize', onResize);
    global.addEventListener('pagehide', shutdown);
  }
  function onResize() { positionPets(); reportRects(); }
  function shutdown() {
    stopped = true;
    clearInterval(timer); clearInterval(speakerTimer);
    if (requestController) requestController.abort();
    if (layoutFrame) global.cancelAnimationFrame(layoutFrame);
    layoutFrame = 0;
    global.removeEventListener('resize', onResize);
    global.removeEventListener('pagehide', shutdown);
    initialized = false;
  }
  global.ChillPets = {init:init, selectPets:selectPets, lookFor:lookFor, linkFor:linkFor, motionFor:motionFor};
  var me = global.document && global.document.currentScript;
  if (me && me.dataset && me.dataset.autostart) init();
})(window);
