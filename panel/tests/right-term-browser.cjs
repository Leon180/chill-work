/* 右欄常駐終端的瀏覽器測試。
 *
 * 兩個引擎：python3 tests/run-browser-engines.py -k right-term
 * 直接跑（Chromium，截圖寫到 docs/shots/right-term-*.png）：node tests/right-term-browser.cjs
 *
 * 伺服器端是 `python3 tests/term_test.py --serve`：真的 panel.Handler、真的 term.py
 * （面板 port、orchestrator 集合 {abcdef02}、pending 摘要，接法同 panel.py main()）、假的 claude
 * （stub 把收到的鍵寫進 input/<sid>.hex）。**「開了哪些行程」「誰的 PTY 收到哪些鍵」一律從伺服器端
 * （/__live）讀**，不信瀏覽器畫面說了什麼。/api/state、/api/orch/primary 在瀏覽器端換成固定的假資料。
 *
 * 每一組「應該擋下」都配一個「應該會過」的對照組。 */
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const shots = path.join(ROOT, 'docs', 'shots');
const ORCH = 'abcdef02', WA = 'feedbeef', WB = 'abcdef01', W3 = 'cccc0003', W4 = 'cccc0004';
const DEAD = 'abcdef09';                  // 登記檔第一支、語法合法但已結束（09-14 bug 的形狀）
const LONG_TITLE = '一般 worker 這個標題非常非常長所以分頁上會被截斷';
const SERVER_PENDING = 'Bash: echo "<x>" && rm -rf build/';     // tests/term_test.py 的 PENDING

const cat = (id, name, extra) => Object.assign({id, name, group: 'waiting', pose: 'sign', tokens: 1,
  says: [], note: '', detail: '', stale_h: 1, risk: null, proc: [], respawnable: false, waking: null}, extra);
const snapshot = {at: 'right-term fixture', capacity: {busy: 1, load: 0.1, awaiting: 2, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [cat(WA, '權限 A：刪 build', {pending_tool: 'Bash: ls（面板 state 的版本）'}),
         cat(WB, '權限 B：改設定', {pending_tool: 'Edit: config.json'}),
         cat(W3, LONG_TITLE, {group: 'working', pose: 'typing'}),
         cat(W4, '另一支 worker', {group: 'working', pose: 'typing'})]};
/* GET /api/orch/primary 的假回應。2026-09-16 起後端只回「常駐誰」那一支
   （右欄頂部那塊 orchestrator 卡片已移除，見 ORCH-ENTRY.md）。
   挑人仍然在伺服器（panel_orch.pick_primary），前端照著畫——這裡固定成 ORCH。 */
const orchFixture = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '',
  primary: ORCH, label: 'orch v2', state: 'working', why: '',
  inbox: {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0}};

const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(fn, ms = 8000) {
  const end = Date.now() + ms;
  for (;;) {
    let v = null;
    try { v = await fn(); } catch (e) { v = null; }
    if (v || Date.now() > end) return v;
    await sleep(100);
  }
}

async function startFixture() {
  for (let attempt = 0; attempt < 5; attempt++) {
    const base = 20000 + Math.floor(Math.random() * 30000);
    const fx = spawn('python3', [path.join(ROOT, 'tests', 'term_test.py'), '--serve'],
      {env: Object.assign({}, process.env, {TERM_TEST_PORT: String(base)}), stdio: ['pipe', 'pipe', 'pipe']});
    let err = '';
    fx.stderr.on('data', d => { err += d; });
    const m = await new Promise(ok => {
      let buf = '';
      fx.stdout.on('data', d => { buf += d; const mm = buf.match(/READY (\d+) (\d+) (\d+)/); if (mm) ok(mm); });
      fx.on('exit', () => ok(null));
    });
    if (m) return {fx, m};
    console.error('fixture 起不來（port ' + base + '），重試：\n' + err.slice(-400));
  }
  throw new Error('fixture 五次都起不來');
}

(async () => {
  const results = [];
  const check = (name, cond, detail) => {
    results.push([!!cond, name]);
    console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  [' + JSON.stringify(detail) + ']'));
  };
  const {fx, m} = await startFixture();
  const PANEL = 'http://127.0.0.1:' + m[1], TERM = 'http://127.0.0.1:' + m[2], SIM = 'http://127.0.0.1:' + m[3];
  const live = async () => (await fetch(SIM + '/__live')).json();
  const bytes = async id => ((await live()).inputs[id] || '').match(/../g) || [];
  const routes = async (p, orch) => {
    await p.route('**/api/state*', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(snapshot)}));
    await p.route('**/api/orch/primary', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(orch || orchFixture)}));
  };
  const tabIds = p => p.evaluate(() => [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => t.dataset.rtTab));
  const spawnedOf = (l, id) => l.spawned_sids.filter(s => s === id).length;
  const tokenFrames = async p => {
    let n = 0;
    for (const f of p.frames()) {
      try { if (await f.evaluate(() => !!document.querySelector('meta[name="term-token"]'))) n++; } catch (e) { /* 被擋的 frame */ }
    }
    return n;
  };
  let browser = null;
  try {
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    fs.mkdirSync(shots, {recursive: true});

    // ── R1 本機層：orchestrator 常駐第一格、載入時連一次、不搶焦點 ──
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = [];
    page.on('pageerror', e => errors.push('pageerror: ' + e.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });
    await routes(page);
    await page.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    const frameOf = id => page.frames().find(f => f.url().startsWith(TERM + '/term?id=' + id));
    await page.waitForSelector('#rt-frames iframe[data-rt-kind="orch"]', {timeout: 15000});
    const r1 = await page.evaluate(() => ({
      layer: LAYER, src: document.querySelector('#rt-frames iframe').getAttribute('src'),
      tabs: [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => t.dataset.rtTab),
      width: document.getElementById('right-term').getBoundingClientRect().width}));
    check('R1 本機層：右欄第一格是伺服器挑的 orchestrator（不是登記檔第一支已結束的），網址請求自動連線',
      r1.layer === 'local' && r1.tabs.join() === ORCH && r1.src === TERM + '/term?id=' + ORCH + '&autoconnect=1', r1);
    check('R1 1440px：右欄約 420px', Math.abs(r1.width - 420) <= 1, r1.width);
    check('R1 面板載入時 orchestrator 自動連上（伺服器端看到它的 attach）',
      await until(async () => (await live()).live_sids.includes(ORCH), 12000), await live());
    const orchFrame = await until(async () => frameOf(ORCH));
    check('R1 終端頁由伺服器標成 orchestrator，而且已連線',
      await until(async () => !(await orchFrame.$eval('#role', n => n.hidden))
        && /已連線/.test(await orchFrame.textContent('#status'))), '');
    check('R1 自動連線沒有把焦點搶進 iframe',
      (await page.evaluate(() => document.activeElement.tagName)) !== 'IFRAME',
      await page.evaluate(() => document.activeElement.tagName));
    const statusBefore = await page.evaluate(() => ({
      hidden: document.getElementById('status-strip').hidden,
      focusHeight: document.querySelector('.focus-view').getBoundingClientRect().height,
      termHeight: document.getElementById('right-term').getBoundingClientRect().height,
    }));
    await page.click('#status-toggle');
    const statusAfter = await page.evaluate(() => ({
      hidden: document.getElementById('status-strip').hidden,
      compactHidden: document.getElementById('status-compact').hidden,
      compactHeight: document.getElementById('status-compact').getBoundingClientRect().height,
      expanded: document.getElementById('status-toggle').getAttribute('aria-expanded'),
      saved: localStorage.getItem('workroom-status-strip-v1'),
      focusHeight: document.querySelector('.focus-view').getBoundingClientRect().height,
      termHeight: document.getElementById('right-term').getBoundingClientRect().height,
      pageHeight: document.documentElement.scrollHeight,
      viewportHeight: innerHeight,
    }));
    check('R1 狀態列可收合並記住偏好，釋出的高度回到 Focus Space 與 terminal',
      !statusBefore.hidden && statusAfter.hidden && !statusAfter.compactHidden
      && Math.abs(statusAfter.compactHeight - 32) <= 1
      && statusAfter.expanded === 'false' && statusAfter.saved === 'closed'
      && statusAfter.focusHeight > statusBefore.focusHeight + 35 && statusAfter.termHeight > statusBefore.termHeight + 35,
      {statusBefore, statusAfter});
    check('R1 app shell 固定在 viewport，高內容不能把整頁撐出縱向捲軸',
      statusAfter.pageHeight <= statusAfter.viewportHeight + 1, statusAfter);
    await page.click('#status-compact [data-status-open="work-status"]');
    const statusReopen = await page.evaluate(() => ({
      hidden: document.getElementById('status-strip').hidden,
      compactHidden: document.getElementById('status-compact').hidden,
      workOpen: document.getElementById('work-status').open,
      expanded: document.getElementById('status-toggle').getAttribute('aria-expanded'),
    }));
    check('R1 摘要列的工作指標可直接回展開完整狀態與對應詳情',
      !statusReopen.hidden && statusReopen.compactHidden && statusReopen.workOpen
      && statusReopen.expanded === 'true', statusReopen);
    await page.evaluate(() => { document.getElementById('work-status').open = false; });
    await page.screenshot({path: path.join(shots, 'right-term-orch.png')});

    // ── R2 點權限 chip → 右欄切到那一支、orchestrator 仍在 ──
    await page.click('#blocked-list [data-term-id="' + WA + '"]');
    await page.waitForSelector('#rt-frames iframe[data-rt-id="' + WA + '"]:not([hidden])');
    const r2 = await page.evaluate(ids => {
      const f = id => document.querySelector('#rt-frames iframe[data-rt-id="' + id + '"]');
      return {tabs: [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => t.dataset.rtTab),
        pressed: [...document.querySelectorAll('#rt-tabs .rt-pick[aria-pressed="true"]')].map(b => b.closest('.rt-tab').dataset.rtTab),
        orchHidden: f(ids[0]).hidden, orchInert: f(ids[0]).hasAttribute('inert'), workerHidden: f(ids[1]).hidden,
        workerSrc: f(ids[1]).getAttribute('src'), focused: document.activeElement === f(ids[1])};
    }, [ORCH, WA]);
    check('R2 點權限 chip → 右欄切到那一支，orchestrator 那格還在而且排第一',
      r2.tabs.join() === [ORCH, WA].join() && r2.pressed.join() === WA, r2);
    check('R2 切走的 orchestrator iframe 藏起來且 inert', r2.orchHidden && r2.orchInert && !r2.workerHidden, r2);
    // 2026-09-15 起權限 chip 會**請求**自動連線（條件式，伺服器判定；fixture 預設判定為否）。
    // 「非 chip 入口不請求」那一條在 tests/shell-jump-browser.cjs J7 對照組。
    check('R2 權限 chip 開的 worker 網址請求自動連線（只是請求）', r2.workerSrc === TERM + '/term?id=' + WA + '&autoconnect=1', r2.workerSrc);
    check('R2 焦點明確交給新的那個 iframe', r2.focused, r2);
    const workerFrame = await until(async () => { const f = frameOf(WA); return f && (await f.$('#connect')) ? f : null; });
    await sleep(1500);
    const l2 = await live();
    check('R2 orchestrator 的連線沒被切斷', l2.live_sids.includes(ORCH), l2);
    check('R2 worker 沒有自動連線（要人在 iframe 裡按）', !l2.spawned_sids.includes(WA), l2);
    const pending = await workerFrame.textContent('#pending');
    check('R2 iframe 裡的「它在等的工具呼叫」是伺服器自己讀的那一份，不是面板傳進去的',
      pending === SERVER_PENDING, pending);
    check('R2 對照組：面板自己框的終端頁拿得到（有帶 token 的 frame）', (await tokenFrames(page)) >= 2, '');

    // ── R3 iframe 內的「連線」要停留 1 秒 ──
    await workerFrame.click('#connect');
    await sleep(1500);
    const s3 = await workerFrame.textContent('#status');
    check('R3 一進去就按「連線」（沒停留）→ 不連線，並講出原因',
      !(await live()).spawned_sids.includes(WA) && /防誤點/.test(s3), s3);
    await page.mouse.move(5, 5);
    await workerFrame.hover('#connect');
    await sleep(1200);
    await workerFrame.click('#connect');
    check('R3 對照組：游標停 1 秒再按 → 連上', await until(async () => (await live()).live_sids.includes(WA)), await live());
    await until(async () => /已連線/.test(await workerFrame.textContent('#status')));
    await page.screenshot({path: path.join(shots, 'right-term-worker.png')});

    // ── R4 隱藏的 iframe 不吃鍵盤 ──
    const focusProbe = async () => ({
      top: await page.evaluate(() => [document.activeElement.tagName, document.activeElement.dataset.rtId || '', document.hasFocus()]),
      frame: await workerFrame.evaluate(() => [document.activeElement.tagName, document.activeElement.className, document.hasFocus()])});
    // 等 stub 的橫幅出現再打字：橫幅在 setraw 之後才印（term_test.py STUB），早於它送到的鍵會被 TCSAFLUSH 丟掉
    await until(async () => (await workerFrame.evaluate(() =>
      (document.querySelector('.xterm-rows') || {}).textContent || '')).includes('STUB ATTACH ' + WA));
    const beforeW = await focusProbe();
    await page.keyboard.type('W');                                     // 57
    const gotW = await until(async () => (await bytes(WA)).includes('57'));
    check('R4 對照組：連線後打字進 worker 的 PTY', gotW,
      {live: await live(), focusBeforeTyping: beforeW, focusAfter: await focusProbe()});
    await page.click('#rt-tabs [data-rt-tab="' + ORCH + '"] .rt-pick');
    await page.keyboard.type('Q');                                     // 51
    check('R4 點連線對象列切到 orchestrator → 鍵進 orchestrator 的 PTY',
      await until(async () => (await bytes(ORCH)).includes('51')), await live());
    await sleep(600);
    check('R4 藏起來的 worker iframe 沒吃到那個鍵', !(await bytes(WA)).includes('51'), await live());
    await page.evaluate(id => openTerm(id), WA);                        // 不經過面板上的點擊
    await page.keyboard.type('Z');                                     // 5a
    check('R4 程式切換（沒有點面板）也交接焦點：鍵進 worker', await until(async () => (await bytes(WA)).includes('5a')), await live());
    await sleep(600);
    check('R4 藏起來的 orchestrator iframe 沒吃到那個鍵', !(await bytes(ORCH)).includes('5a'), await live());
    await page.evaluate(() => setRightOpen(false));                    // 焦點在 worker 終端裡時收合右欄
    await page.keyboard.type('K');                                     // 4b
    await sleep(1000);
    const k4 = await live();
    check('R4d 右欄收合後打字：兩條 PTY 都沒收到', !(await bytes(WA)).includes('4b') && !(await bytes(ORCH)).includes('4b'), k4.inputs);
    await page.evaluate(() => setRightOpen(true));

    // ── R5 分頁（像 VSCode）：上限從伺服器來、第四支淘汰最久沒用的 worker、orchestrator 永遠在 ──
    const lim = await page.evaluate(() => ({termMax: TERM_MAX, maxWorkers: RIGHT.state().maxWorkers}));
    const l5a = await live();
    check('R5 前端的 worker 分頁上限＝伺服器的同時終端上限 − 1（同一個來源；預設 4 → 3）',
      lim.termMax === l5a.max_terms && lim.maxWorkers === l5a.max_terms - 1 && lim.maxWorkers === 3,
      {lim, max_terms: l5a.max_terms});
    await page.click('#blocked-list [data-term-id="' + WB + '"]');
    const wbFrame = await until(async () => { const f = frameOf(WB); return f && (await f.$('#connect')) ? f : null; });
    await page.mouse.move(5, 5);
    await wbFrame.hover('#connect');
    await sleep(1200);
    await wbFrame.click('#connect');
    check('R5 對照組：第二支 worker 連上', await until(async () => (await live()).live_sids.includes(WB)), await live());
    await page.evaluate(id => openTerm(id), W3);
    const t5a = await tabIds(page);
    check('R5 開到第三支 worker 都不淘汰（orchestrator＋3）', t5a.join() === [ORCH, WA, WB, W3].join(), t5a);
    // 2026-09-15 起淘汰只挑「不在等權限」的（TAB-EVICT.md；那條規則在 E 那一組測）。這一組測的是
    // 「最久沒用 vs 最早開」＋「被淘汰的連線伺服器端也收掉」，所以先讓 WA、WB 不在等權限，測完改回來。
    const setWaiting = async on => {
      snapshot.cats = snapshot.cats.map(c => [WA, WB].includes(c.id)
        ? Object.assign({}, c, on ? {group: 'waiting', pose: 'sign'} : {group: 'working', pose: 'typing'}) : c);
      return until(() => page.evaluate(a => RIGHT.state().tabs.filter(t => a.ids.includes(t.id))
        .every(t => !!t.waiting === a.on), {ids: [WA, WB], on}), 10000);
    };
    check('R5 前置：WA、WB 的分頁跟著 state 變成不在等權限', await setWaiting(false), await page.evaluate(() => RIGHT.state().tabs));
    await page.click('#rt-tabs [data-rt-tab="' + WA + '"] .rt-pick');   // 用到「最早開的」WA
    await sleep(30);
    await page.evaluate(id => openTerm(id), W4);
    await page.waitForSelector('#rt-frames iframe[data-rt-id="' + W4 + '"]');
    const r5 = await page.evaluate(() => ({
      tabs: [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => t.dataset.rtTab),
      frames: [...document.querySelectorAll('#rt-frames iframe')].map(f => f.dataset.rtId)}));
    check('R5 第四支 worker → 淘汰最久沒用的（WB），不是最早開的（WA）；orchestrator 還在',
      r5.tabs.join() === [ORCH, WA, W3, W4].join() && r5.frames.sort().join() === [ORCH, WA, W3, W4].sort().join(), r5);
    check('R5 被淘汰的 worker 伺服器端也收掉了（iframe 拿掉 → pagehide → close）',
      await until(async () => !(await live()).live_sids.includes(WB), 8000), await live());
    const l5 = await live();
    check('R5 最早開、剛用過的 WA 與 orchestrator 的連線都還在', l5.live_sids.includes(WA) && l5.live_sids.includes(ORCH), l5);
    check('R5 新開的那兩支沒有自動連線', !l5.spawned_sids.includes(W3) && !l5.spawned_sids.includes(W4), l5);
    check('R5 收尾：WA 改回等權限（下面的分頁標籤要看到 ⚠）', await setWaiting(true), await page.evaluate(() => RIGHT.state().tabs));
    const r5b = await page.evaluate(() => [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => ({
      id: t.dataset.rtTab, mark: t.querySelector('.rt-mark').textContent, sid: t.querySelector('.rt-sid').textContent,
      title: t.querySelector('.rt-title').textContent, x: !!t.querySelector('.rt-x'),
      top: Math.round(t.getBoundingClientRect().top)})));
    const byTab = Object.fromEntries(r5b.map(t => [t.id, t]));
    check('R5 分頁標籤：短 id＋標題（長的截斷）＋等權限的 ⚠；worker 有 ✕、orchestrator 沒有',
      byTab[ORCH].mark === '●' && !byTab[ORCH].x && byTab[WA].mark === '⚠' && byTab[WA].sid === WA
      && byTab[WA].title === '權限 A：刪 build' && byTab[W3].mark === '' && byTab[W3].title.endsWith('…')
      && byTab[W3].title.length < LONG_TITLE.length && [WA, W3, W4].every(id => byTab[id].x), r5b);
    const row5 = await page.evaluate(() => {
      const r = document.querySelector('.rt-worker-lane .rt-lane-tabs');
      return {ox: getComputedStyle(r).overflowX, sw: r.scrollWidth, cw: r.clientWidth,
        orchLane: !!document.querySelector('.rt-orch-lane [data-rt-tab]'),
        workerLane: !!document.querySelector('.rt-worker-lane [data-rt-tab]')}; });
    check('R5 orchestrator 與 worker 分列；worker 放不下時在自己的列橫捲、不換行',
      row5.orchLane && row5.workerLane && row5.ox === 'auto' && row5.sw > row5.cw
      && new Set([WA, W3, W4].map(id => byTab[id].top)).size === 1 && byTab[ORCH].top !== byTab[WA].top,
      {row5, tops: r5b.map(t => [t.id, t.top])});
    await page.screenshot({path: path.join(shots, 'right-term-2-tabs.png')});

    // ── RC 自動重連：只給 orchestrator；伺服器重啟會重載拿新 token；session 已結束就停 ──
    const orchStatus = async () => { const f = frameOf(ORCH); try { return f ? await f.textContent('#status') : ''; } catch (e) { return ''; } };
    const rc0 = await live();
    await fetch(SIM + '/__kill?sid=' + ORCH);
    await fetch(SIM + '/__kill?sid=' + WA);
    let sawRetry = '';
    const back = await until(async () => {
      const s = await orchStatus();
      if (/重連中/.test(s)) sawRetry = s;
      const l = await live();
      return spawnedOf(l, ORCH) > spawnedOf(rc0, ORCH) && l.live_sids.includes(ORCH) && /已連線/.test(s);
    }, 20000);
    check('RC1 orchestrator 的 attach 行程結束 → 顯示「重連中」後自動重連（伺服器端又開了一支、而且連著）',
      back && !!sawRetry, {sawRetry, live: await live(), status: await orchStatus()});
    await sleep(3000);
    const rc1 = await live();
    const waStatus = await frameOf(WA).textContent('#status');
    check('RC1 對照組：worker 的 attach 行程結束 → 不自動重連（伺服器端沒有再開、那格顯示已斷開）',
      spawnedOf(rc1, WA) === spawnedOf(rc0, WA) && !rc1.live_sids.includes(WA) && /已斷開/.test(waStatus)
      && !/重連中/.test(waStatus), {rc1, waStatus});

    const tok0 = rc1.token;
    const errorsBeforeRestart = errors.length;       // 之後的 403（舊 token）／410（session 已結束）是這一組刻意造成的
    await fetch(SIM + '/__restart');
    const back2 = await until(async () => {
      const l = await live(), f = frameOf(ORCH);
      if (!f || l.token === tok0) return false;
      const st = await f.textContent('#status').catch(() => '');
      const t = await f.$eval('meta[name="term-token"]', n => n.content).catch(() => '');
      return l.live_sids.includes(ORCH) && /已連線/.test(st) && t.startsWith(l.token);
    }, 25000);
    check('RC2 終端伺服器重啟（token 換新、行程全收）→ orchestrator 那格重新載入拿新 token、自動連回',
      back2, {live: await live(), status: await orchStatus()});

    await fetch(SIM + '/__end?sid=' + ORCH);
    const stoppedRetry = await until(async () => /不再重連/.test(await orchStatus()), 20000);
    const rc3 = await live();
    await sleep(4000);
    const rc3b = await live();
    const endStatus = await orchStatus();
    check('RC3 session 已結束 → 停止重連並顯示原因（伺服器 410 的原話）',
      stoppedRetry && /不存在/.test(endStatus) && !/重連中/.test(endStatus), endStatus);
    check('RC3 停止之後伺服器端沒有再開 orchestrator 的行程',
      spawnedOf(rc3b, ORCH) === spawnedOf(rc3, ORCH) && !rc3b.live_sids.includes(ORCH), {rc3, rc3b});
    await page.click('#rt-tabs [data-rt-tab="' + ORCH + '"] .rt-pick');
    await sleep(300);
    await page.screenshot({path: path.join(shots, 'right-term-2-ended.png')});
    await fetch(SIM + '/__unend');
    const unexpected = errors.filter((e, i) => i < errorsBeforeRestart
      || !/^console: Failed to load resource: the server responded with a status of (403|410)/.test(e));
    check('R5 面板頁全程沒有 JS 錯誤（RC2／RC3 刻意造成的 403／410 資源錯誤除外）', unexpected.length === 0, errors);
    await page.close();

    // ── RB 登記的 orchestrator 都已結束：右欄不 attach 死掉的 id，而且講原因 ──
    const deadOrch = Object.assign({}, orchFixture, {primary: null, label: '', state: '',
      why: '登記的 orchestrator 都已結束'});
    const rbBefore = await live();
    const rb = await browser.newPage({viewport: {width: 1440, height: 900}});
    await routes(rb, deadOrch);
    await rb.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    const rbText = await until(async () => {
      const t = await rb.textContent('#rt-empty');
      return /都已結束/.test(t) ? t : null;
    }, 15000);
    await sleep(1500);
    // 理由畫在 #rt-empty（2026-09-16 之前另有 #orch-summary 也講一次，那塊已移除）
    const rbState = await rb.evaluate(() => ({iframes: document.querySelectorAll('#rt-frames iframe').length,
      emptyShown: !document.getElementById('rt-empty').hidden,
      empty: document.getElementById('rt-empty').textContent}));
    const rbAfter = await live();
    check('RB 登記的 orchestrator 都已結束 → 右欄沒有 iframe、伺服器端沒有開任何行程，並顯示原因',
      !!rbText && rbState.iframes === 0 && rbState.emptyShown && /都已結束/.test(rbState.empty)
      && rbAfter.spawned === rbBefore.spawned, {rbText, rbState, rbBefore: rbBefore.spawned, rbAfter: rbAfter.spawned});
    await rb.close();

    // ── E 分頁滿了時的淘汰（2026-09-15，TAB-EVICT.md）：不動等權限的、全部都在等時問人、可以復原 ──
    // 沒有 orchestrator（primary null）：分頁全是 worker、上限 3，也不會跟別頁搶 orchestrator 的連線
    const EW = ['feedbeef', '0badc0de', 'deadbeef', 'facefeed'], EX = 'cafebabe', XSS_TITLE = '<b>粗</b>';
    const evSnap = Object.assign({}, snapshot, {cats: EW.map((id, i) => cat(id, '等權限 ' + (i + 1)))
      .concat([cat(EX, XSS_TITLE, {group: 'working', pose: 'typing'})])});
    const ev = await browser.newPage({viewport: {width: 1440, height: 900}});
    const evErrors = [];
    ev.on('pageerror', e => evErrors.push('pageerror: ' + e.message));
    ev.on('console', msg => { if (msg.type() === 'error') evErrors.push('console: ' + msg.text()); });
    await ev.route('**/api/state*', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(evSnap)}));
    await ev.route('**/api/orch', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(deadOrch)}));
    await ev.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await ev.waitForSelector('#blocked-list [data-term-id]', {timeout: 15000});
    const chipId = await ev.$eval('#blocked-list [data-term-id]', n => n.dataset.termId);
    const [A, B, C] = EW.filter(id => id !== chipId);     // chipId 留給「全部都在等」那一組從 chip 開
    const evState = () => ev.evaluate(() => {
      const n = document.getElementById('rt-notice'), f = document.activeElement, s = RIGHT.state();
      return {tabs: s.tabs.map(t => t.id), active: s.active, notice: s.notice, shown: !n.hidden,
        role: n.getAttribute('role'), text: n.textContent, title: (n.querySelector('.rt-title') || {}).textContent || '',
        elements: n.querySelectorAll('b').length,
        frames: [...document.querySelectorAll('#rt-frames iframe')].map(x => x.dataset.rtId),
        focusFrame: f && f.tagName === 'IFRAME' ? f.dataset.rtId : '', focusCls: f ? f.className : '',
        focusTerm: f && f.dataset ? f.dataset.termId || '' : ''};
    });
    const openE = async id => { await ev.evaluate(i => openTerm(i), id); await sleep(20); };
    await openE(A); await openE(EX); await openE(B);
    const e0 = await evState();
    check('E0 對照組：開到 3 支都不淘汰、沒有提示', e0.tabs.join() === [A, EX, B].join() && !e0.shown, e0);
    await openE(C);
    const e1 = await evState();
    check('E1 分頁已滿、開第 4 支 → 關掉的是不在等權限的 ' + EX + '（不是最久沒用、在等權限的 ' + A + '），分頁列下方出現提示',
      e1.tabs.join() === [A, B, C].join() && e1.frames.sort().join() === [A, B, C].sort().join() && e1.shown
      && e1.notice === 'evicted' && e1.text.includes('已關閉最久沒用的分頁') && e1.text.includes(EX) && /復原/.test(e1.text), e1);
    check('E1 提示內容只經 textContent：標題裡的 <b> 原樣顯示、沒有長出元素；role=status',
      e1.title === XSS_TITLE && e1.elements === 0 && e1.role === 'status', e1);
    const pos = await ev.evaluate(() => { const r = id => document.getElementById(id).getBoundingClientRect();
      return {tabsBottom: r('rt-tabs').bottom, top: r('rt-notice').top, framesTop: r('rt-frames').top}; });
    check('E1 提示在分頁列正下方、終端上方', Math.abs(pos.top - pos.tabsBottom) <= 2 && pos.framesTop >= pos.top, pos);
    await ev.screenshot({path: path.join(shots, 'tab-evict-notice.png')});

    const exSpawned0 = spawnedOf(await live(), EX);
    await ev.focus('#rt-notice .rt-undo');
    await ev.keyboard.press('Enter');
    await sleep(150);
    const e2 = await evState();
    check('E2 鍵盤按「復原」→ ' + EX + ' 回到原位置、剛開的 ' + C + ' 關掉、焦點到 ' + EX + ' 的 iframe、提示收起',
      e2.tabs.join() === [A, EX, B].join() && e2.frames.sort().join() === [A, EX, B].sort().join() && e2.active === EX
      && e2.focusFrame === EX && !e2.shown, e2);
    const exSrc = await ev.evaluate(id => { const f = document.querySelector('#rt-frames iframe[data-rt-id="' + id + '"]');
      return f ? f.getAttribute('src') : null; }, EX);
    await sleep(1500);
    const l2e = await live();
    check('E2 復原的那格不自動連線（網址不帶 autoconnect、伺服器端沒開行程）',
      exSrc === TERM + '/term?id=' + EX && spawnedOf(l2e, EX) === exSpawned0, {exSrc, spawned: l2e.spawned_sids});

    await openE(C);
    const t3 = Date.now();
    const e3a = await evState();
    await sleep(Math.max(0, 7000 - (Date.now() - t3)));
    const e3b = await evState();
    await sleep(Math.max(0, 9000 - (Date.now() - t3)));
    const e3c = await evState();
    check('E3 提示約 8 秒後自動消失（7 秒時還在）',
      e3a.shown && e3a.tabs.join() === [A, B, C].join() && e3b.shown && !e3c.shown, {e3a, e3b, e3c});

    const ask = async how => {
      const sel = '#blocked-list [data-term-id="' + chipId + '"]';
      if (how === 'mouse') await ev.click(sel);
      else { await ev.focus(sel); await ev.keyboard.press('Enter'); }
      await until(() => ev.evaluate(() => RIGHT.state().notice === 'confirm'), 3000);
      return evState();
    };
    const e4 = await ask('key');
    check('E4 3 支都等權限 → 出現確認、不淘汰也不開、焦點在「關掉並開啟」',
      e4.notice === 'confirm' && e4.shown && e4.tabs.join() === [A, B, C].join() && !e4.frames.includes(chipId)
      && e4.text.includes('3 個分頁都在等權限') && e4.text.includes(A) && e4.text.includes(chipId) && e4.focusCls === 'rt-go', e4);
    await ev.screenshot({path: path.join(shots, 'tab-evict-confirm.png')});
    await sleep(8600);
    const e4b = await evState();
    check('E4 確認提示不自動消失（8.6 秒後還在、分頁沒變）',
      e4b.shown && e4b.notice === 'confirm' && e4b.tabs.join() === [A, B, C].join(), e4b);
    await ev.keyboard.press('Escape');
    await sleep(150);
    const e4c = await evState();
    check('E4 Esc 取消 → 分頁不變、提示收起、焦點回到 chip',
      !e4c.shown && e4c.tabs.join() === [A, B, C].join() && e4c.focusTerm === chipId, e4c);
    const e4d = await ask('mouse');
    await ev.click('#rt-notice .rt-cancel');
    await sleep(150);
    const e4e = await evState();
    check('E4 滑鼠點「取消」→ 分頁不變、提示收起、焦點回到 chip',
      e4d.notice === 'confirm' && !e4e.shown && e4e.tabs.join() === [A, B, C].join() && e4e.focusTerm === chipId, {e4d, e4e});

    await ask('key');
    await ev.keyboard.press('Enter');
    await sleep(150);
    const e5 = await evState();
    check('E5 鍵盤 Enter 確認 → 關掉最久沒用的 ' + A + '、開 ' + chipId + '、焦點到新分頁的 iframe、提示換成「已關閉」＋復原',
      e5.tabs.join() === [B, C, chipId].join() && e5.active === chipId && e5.focusFrame === chipId
      && e5.notice === 'evicted' && e5.text.includes(A), e5);
    check('E 沒有 JS 錯誤', evErrors.length === 0, evErrors);
    await ev.close();

    // ── D 貓詳情移到左邊：只蓋舞台，右欄終端與待處理橫條仍可見可點；Esc 關、焦點歸還 ──
    const dp = await browser.newPage({viewport: {width: 1440, height: 900}});
    const dErrors = [];
    dp.on('pageerror', e => dErrors.push(e.message));
    await routes(dp);
    await dp.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await dp.waitForSelector('#rt-frames iframe');
    await dp.click('#work-status > summary');
    await dp.waitForSelector('#active-list [data-queue-id="' + W3 + '"]');
    await dp.focus('#active-list [data-queue-id="' + W3 + '"]');
    await dp.keyboard.press('Enter');
    await dp.evaluate(() => { document.getElementById('work-status').open = false; });
    await dp.waitForSelector('#detail.on');
    await sleep(400);                                                  // transform 的 .18s 轉場
    const d1 = await dp.evaluate(() => {
      const r = s => document.querySelector(s).getBoundingClientRect().toJSON();
      const hit = el => { const b = el.getBoundingClientRect();
        const h = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); return !!h && el.contains(h); };
      return {detail: r('#detail'), rt: r('#right-term'), queue: r('#queue'), stage: r('.focus-view'),
        tabHit: hit(document.querySelector('#rt-tabs .rt-pick')),
        frameHit: hit(document.querySelector('#rt-frames iframe:not([hidden])')),
        chipHit: hit(document.querySelector('#blocked-list [data-term-id]')),
        focus: document.activeElement.className};
    });
    check('D1 貓詳情從左邊出來、只蓋舞台那一格（不超過右欄左緣、不蓋到橫條）',
      Math.abs(d1.detail.left - d1.stage.left) <= 1 && d1.detail.right <= d1.rt.left + 1
      && d1.detail.top >= d1.queue.bottom - 1 && d1.detail.width > 300, d1);
    check('D1 詳情開著時右欄終端（分頁、iframe）與待處理橫條仍在最上層、點得到', d1.tabHit && d1.frameHit && d1.chipHit, d1);
    check('D1 打開時焦點移到詳情的「關閉」', d1.focus === 'd-close', d1.focus);
    await dp.screenshot({path: path.join(shots, 'right-term-2-detail-left.png')});
    await dp.keyboard.press('Escape');
    await sleep(300);
    const d2 = await dp.evaluate(() => ({on: document.getElementById('detail').classList.contains('on'),
      focus: document.activeElement.dataset.queueId || document.activeElement.tagName}));
    check('D2 Esc 關閉，焦點回到仍可見的「工作狀態」入口', !d2.on && d2.focus === 'SUMMARY', d2);
    await dp.click('#work-status > summary');
    await dp.click('#active-list [data-queue-id="' + W3 + '"]');
    await dp.evaluate(() => { document.getElementById('work-status').open = false; });
    await dp.waitForSelector('#detail.on');
    await dp.click('#blocked-list [data-term-id="' + WA + '"]');
    check('D3 詳情開著時點橫條的權限 chip → 右欄照樣切到那一支（詳情不擋）',
      await until(() => dp.evaluate(id => RIGHT.state().active === id && document.getElementById('detail').classList.contains('on'), WA)),
      await dp.evaluate(() => RIGHT.state()));
    await dp.evaluate(() => setView('list'));
    await sleep(400);
    await dp.click('#work-table-body [data-work-id="' + W4 + '"]', {timeout: 5000}).catch(e => dErrors.push('click: ' + e.message.split('\n')[0]));
    await sleep(300);
    const d5 = await dp.evaluate(() => {
      const r = s => document.querySelector(s).getBoundingClientRect().toJSON();
      return {on: document.getElementById('detail').classList.contains('on'), name: document.getElementById('d-name').textContent,
        detail: r('#detail'), rt: r('#right-term'), title: r('#work-table-body .table-title')};
    });
    check('D5 列表檢視：詳情同樣從左側開，列表替標題欄留位，仍可點別列且不蓋右欄',
      d5.on && d5.name === '另一支 worker' && d5.detail.right <= d5.title.left + 1
      && d5.detail.right <= d5.rt.left + 1, d5);
    check('D 沒有 JS 錯誤', dErrors.length === 0, dErrors);
    await dp.close();

    // ── S 舞台／右欄之間可拖曳的分隔線（js/splitter.js）──
    await until(async () => !(await live()).live_sids.includes(ORCH), 20000);   // 上一頁的 orchestrator 連線收掉，免得 409
    const sp = await browser.newPage({viewport: {width: 1440, height: 900}});
    const sErrors = [];
    sp.on('pageerror', e => sErrors.push(e.message));
    await routes(sp);
    await sp.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await sp.waitForSelector('#rt-frames iframe[data-rt-kind="orch"]');
    const rtW = () => sp.$eval('#right-term', n => Math.round(n.getBoundingClientRect().width));
    const layoutW = () => sp.$eval('.work-layout', n => Math.round(n.getBoundingClientRect().width));
    const desktopLayoutW = await layoutW();
    const desktopMax = desktopLayoutW - 480;
    const s0 = await sp.$eval('#rt-split', n => ({role: n.getAttribute('role'), orient: n.getAttribute('aria-orientation'),
      tab: n.tabIndex, now: +n.getAttribute('aria-valuenow'), min: +n.getAttribute('aria-valuemin'), max: +n.getAttribute('aria-valuemax')}));
    check('S0 分隔線：role=separator、垂直、可 Tab 聚焦、aria-valuenow/min/max（workspace 扣除 480px 舞台）',
      s0.role === 'separator' && s0.orient === 'vertical' && s0.tab === 0 && s0.now === 420 && s0.min === 320
      && s0.max === desktopMax && (await rtW()) === 420, {s0, desktopLayoutW, desktopMax});
    await until(async () => { const f = sp.frames().find(x => x.url().startsWith(TERM + '/term?id=' + ORCH));
      return f && /已連線/.test(await f.textContent('#status').catch(() => '')); }, 15000);
    const colsOf = async () => ((await live()).cols || {})[ORCH];
    const cols0 = await until(colsOf, 5000);
    const sepAt = async () => { const b = await sp.$eval('#rt-split', n => n.getBoundingClientRect().toJSON());
      return [b.left + b.width / 2, b.top + 400]; };
    const drag = async (toX, during) => {
      const [x, y] = await sepAt();
      await sp.mouse.move(x, y);
      await sp.mouse.down();
      await sp.mouse.move(toX, y, {steps: 20});
      const seen = during ? await during() : null;
      await sp.mouse.up();
      await sleep(100);
      return seen;
    };
    const iframePE = () => sp.$eval('#rt-frames iframe:not([hidden])', n => getComputedStyle(n).pointerEvents);
    const peDuring = await drag(1440 - 600, iframePE);
    const w1 = await rtW();
    check('S1 拖曳分隔線改右欄寬（拖到 600px），舞台吃剩下的', Math.abs(w1 - 600) <= 2
      && Math.abs((await sp.$eval('.focus-view', n => n.getBoundingClientRect().width)) - (desktopLayoutW - w1)) <= 2, w1);
    check('S1 拖曳期間 iframe 的 pointer-events 是 none、放開後恢復', peDuring === 'none' && (await iframePE()) !== 'none',
      {peDuring, after: await iframePE()});
    await sp.focus('#rt-split');                    // 讓分隔線的聚焦樣式出現在截圖上
    await sp.screenshot({path: path.join(shots, 'right-term-2-splitter.png')});
    await drag(1440 - 380);                         // 往右拖：一路經過終端 iframe 上方
    const w2 = await rtW();
    check('S2 往右拖、滑鼠經過終端 iframe 上方仍然拖得動（600 → 380）', Math.abs(w2 - 380) <= 2, w2);
    await drag(1436);
    const wMin = await rtW();
    check('S3 拖到最右 → 夾在右欄最小寬 320', wMin === 320, wMin);
    await drag(60);
    const wMax = await rtW();
    check('S3 拖到最左 → 夾在最大寬（workspace − 舞台最小 480）', wMax === desktopMax,
      {wMax, desktopLayoutW, desktopMax});
    const cols1 = await until(async () => { const c = await colsOf(); return c && cols0 && c > cols0 ? c : null; }, 8000);
    check('S4 放開後終端收到新尺寸（伺服器端 PTY 的 cols 跟著右欄變寬）', !!cols1, {cols0, now: await colsOf()});
    await sp.focus('#rt-split');
    const keys = [];
    for (const k of ['Home', 'ArrowLeft', 'Shift+ArrowLeft', 'ArrowRight', 'End', 'Enter']) {
      await sp.keyboard.press(k);
      keys.push(await rtW());
    }
    check('S5 鍵盤：Home→320、←+16、Shift+←+64、→−16、End→workspace 上限、Enter→預設 420',
      keys.join() === [320, 336, 400, 384, desktopMax, 420].join(), {keys, desktopMax});
    await sp.keyboard.press('End');
    await sp.dblclick('#rt-split');
    await sleep(100);
    const wDbl = await rtW();
    check('S5 雙擊回預設寬 420', wDbl === 420, wDbl);
    await sp.focus('#rt-split');
    for (const k of ['Home', 'Shift+ArrowLeft', 'Shift+ArrowLeft', 'Shift+ArrowLeft']) await sp.keyboard.press(k);
    await sp.reload({waitUntil: 'domcontentloaded'});
    await sp.waitForSelector('#rt-split[aria-valuenow]');
    const wReload = await rtW();
    check('S6 重新整理後寬度保留（512）', wReload === 512, wReload);
    await sp.setViewportSize({width: 900, height: 800});
    await sleep(300);
    const wNarrow = await rtW();
    const narrowMax = await sp.$eval('#rt-split', n => +n.getAttribute('aria-valuemax'));
    await sp.setViewportSize({width: 1440, height: 900});
    await sleep(300);
    const wWide = await rtW();
    check('S6 視窗縮到 900 → 重新夾到 workspace 上限；放回 1440 → 回到記住的 512',
      wNarrow === narrowMax && wWide === 512, {wNarrow, narrowMax, wWide});
    check('S 沒有 JS 錯誤', sErrors.length === 0, sErrors);
    await sp.close();

    const lsp = await browser.newPage({viewport: {width: 1440, height: 900}});
    const lsErrors = [];
    lsp.on('pageerror', e => lsErrors.push(e.message));
    await lsp.addInitScript(() => {
      for (const k of ['getItem', 'setItem', 'removeItem']) {
        Storage.prototype[k] = function () { throw new Error('SecurityError: storage blocked (test)'); };
      }
    });
    await routes(lsp);
    await lsp.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await lsp.waitForSelector('#blocked-list [data-term-id]', {timeout: 15000});
    const lsW0 = await lsp.$eval('#right-term', n => Math.round(n.getBoundingClientRect().width));
    await lsp.focus('#rt-split');
    await lsp.keyboard.press('ArrowLeft');
    const lsW1 = await lsp.$eval('#right-term', n => Math.round(n.getBoundingClientRect().width));
    const lsThrows = await lsp.evaluate(() => { try { localStorage.getItem('x'); return false; } catch (e) { return true; } });
    check('S7 localStorage 丟例外 → 仍顯示預設寬 420、分隔線照常可用、沒有 JS 錯誤',
      lsThrows && lsW0 === 420 && lsW1 === 436 && lsErrors.length === 0, {lsThrows, lsW0, lsW1, lsErrors});
    await lsp.close();

    // ── R6 別的 origin 框不起來 ──
    const evil = await browser.newPage();
    await evil.goto(SIM + '/evil.html?' + TERM);
    await evil.waitForFunction(() => document.title === 'DONE', null, {timeout: 20000});
    const pr = (await live()).page_rejected;
    check('R6 同機別的 port 的頁面框終端 → 伺服器不吐頁（403）',
      pr.some(x => x.dest === 'iframe' && !String(x.referer || '').startsWith(PANEL + '/')), pr);
    check('R6 那一頁的 frame 裡沒有任何帶 token 的終端頁', (await tokenFrames(evil)) === 0, '');
    await evil.close();

    const nest = await browser.newPage({viewport: {width: 1440, height: 900}});
    const nestFailed = [];
    nest.on('requestfailed', r => nestFailed.push([r.url(), r.failure() && r.failure().errorText]));
    await routes(nest);
    // 巢狀頁由真的 SIM 伺服器吐（見 term_test.py NEST_PAGE 的註解：route 吐的頁在 Chromium 會先被 LNA 擋掉）
    await nest.goto(SIM + '/nest.html?' + PANEL);
    // ⚠️ 2026-09-16 改寫：面板自己有 `frame-ancestors 'self'` 了（panel.py 的 `_csp`，
    // 補掉 TERMINAL.md R16）。防線因此往上移一層——外站連**面板**都框不起來，
    // 瀏覽器在載入面板時就回 ERR_BLOCKED_BY_RESPONSE。
    // 舊版這裡的對照組是「被框起來的面板照常載入」，那個前提已經不成立；
    // 改成「面板被擋」＋「頂層開得起來」當對照，斷言的強度只增不減。
    const panelInNest = await until(async () => {
      const f = nest.frames().find(x => x.url().startsWith(PANEL + '/'));
      return f && (await f.$('#rt-frames iframe')) ? f : null;
    }, 8000);
    await sleep(1500);
    // ⚠️ 錯誤字串**兩個引擎不一樣**：Chromium 是 `net::ERR_BLOCKED_BY_RESPONSE`，
    // WebKit 只說 `cancelled`。所以判準是「面板那個請求失敗了」＋「框裡沒有面板」，
    // 不比對引擎自己的措辭（第一版寫死 Chromium 的字串，WebKit 就紅了）。
    const panelBlocked = nestFailed.some(([url]) => url.startsWith(PANEL + '/'));
    check('R6 別的網站把整個面板框起來 → 面板自己就被瀏覽器擋（frame-ancestors self）',
      panelBlocked && !panelInNest, {panelBlocked, nestFailed});
    check('R6 因此那一頁裡不可能有任何帶 token 的終端頁',
      (await tokenFrames(nest)) === 0, {nestFailed});
    await nest.close();

    // 對照組：同一份面板在**頂層**照常載入、右欄也真的去要了終端。
    // 少了這條，「面板根本壞掉」也會讓上面兩條變綠。
    const topPage = await browser.newPage({viewport: {width: 1440, height: 900}});
    await routes(topPage);
    await topPage.goto(PANEL + '/?view=focus');
    await until(async () => await topPage.$('#rt-frames iframe'), 15000);
    const topSrc = await topPage.$eval('#rt-frames iframe', n => n.getAttribute('src'));
    check('R6 對照：同一份面板在頂層載入時，右欄真的去要了終端（證明上面不是空測）',
      topSrc.startsWith(TERM + '/term?id='), {topSrc});
    await topPage.close();

    // ── R7 遠端層：不畫終端，只剩狀態＋說話＋唯讀權限清單 ──
    const remote = await browser.newPage({viewport: {width: 1440, height: 900}});
    const rErrors = [], termReqs = [];
    remote.on('pageerror', e => rErrors.push(e.message));
    remote.on('request', r => { if (r.url().startsWith(TERM)) termReqs.push(r.url()); });
    await routes(remote);
    let rewritten = false;
    await remote.route(PANEL + '/?view=focus', async route => {
      const res = await route.fetch();
      const original = await res.text();
      const body = original.replace('const LAYER_RAW = "local";', 'const LAYER_RAW = "remote";')
        .replace(/const TERM_PORT = "\d+";/, 'const TERM_PORT = "";');
      rewritten = body.includes('const LAYER_RAW = "remote";') && body.includes('const TERM_PORT = "";') && body !== original;
      route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body});
    });
    await remote.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await remote.waitForFunction(() => document.querySelectorAll('#rt-perms .rt-perm').length === 2, null, {timeout: 15000});
    // 沒有終端時「跟 orchestrator 說話」畫在 #rt-orch-say（2026-09-16 起，之前是 #rt-orch 裡的卡片）
    await remote.waitForSelector('#rt-orch-say textarea');
    const r7 = await remote.evaluate(() => ({
      iframes: document.querySelectorAll('iframe').length, frames: !!document.getElementById('rt-frames'),
      tabs: !!document.getElementById('rt-tabs'), orchSay: !!document.querySelector('#rt-orch-say textarea'),
      remoteShown: getComputedStyle(document.getElementById('rt-remote')).display !== 'none',
      perms: document.getElementById('rt-perms').innerText, why: document.getElementById('rt-remote-why').textContent,
      buttons: [...document.querySelectorAll('#rt-orch-say button')].map(b => b.textContent),
      termChips: document.querySelectorAll('[data-term-id]').length,
      detailChips: document.querySelectorAll('#blocked-list [data-queue-id]').length}));
    check('R7 模擬遠端層：頁面確實改寫到了（不然這一組是空測）', rewritten, '');
    check('R7 遠端層不畫終端：沒有任何 iframe、沒有 iframe 容器、沒有連線對象列',
      r7.iframes === 0 && !r7.frames && !r7.tabs, r7);
    check('R7 遠端層右欄：跟 orchestrator 說話＋唯讀權限清單＋「到電腦上核可」',
      r7.remoteShown && r7.orchSay && r7.buttons.includes('送進它的 inbox') && !r7.buttons.some(t => /終端/.test(t))
      && /Bash: ls/.test(r7.perms) && /到電腦上核可/.test(r7.perms) && /遠端層/.test(r7.why), r7);
    check('R7 遠端層：權限 chip 打開詳情，不是切終端', r7.termChips === 0 && r7.detailChips === 2, r7);
    await sleep(800);
    check('R7 遠端層：一個請求都沒有打到終端 origin', termReqs.length === 0, termReqs);
    check('R7 沒有 JS 錯誤', rErrors.length === 0, rErrors);
    await remote.screenshot({path: path.join(shots, 'right-term-remote.png')});
    await remote.close();

    // ── R8 ≤760px ──
    const mob = await browser.newPage({viewport: {width: 390, height: 844}});
    await routes(mob);
    await mob.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await mob.waitForSelector('#blocked-list [data-term-id]', {timeout: 15000});
    await mob.waitForSelector('#rt-frames iframe');
    const mobFrame = await until(async () => {
      const f = mob.frames().find(x => x.url().startsWith(TERM + '/term?id=' + ORCH));
      return f && (await f.textContent('#sid')) === ORCH ? f : null;
    }, 10000);
    const r8 = await mob.evaluate(() => {
      const r = s => document.querySelector(s).getBoundingClientRect();
      const q = document.getElementById('queue');
      return {split: getComputedStyle(document.getElementById('rt-split')).display,
        doc: document.documentElement.scrollWidth, bar: r('#queue'), stage: r('.focus-view'), rt: r('#right-term'),
        frame: r('#rt-frames iframe'), overflowX: getComputedStyle(q).overflowX, scroll: [q.scrollWidth, q.clientWidth]};
    });
    check('R8 ≤760px（本機層）：舞台下面的終端真的畫出來了（iframe 載入、至少 300px 高）',
      !!mobFrame && r8.frame.height >= 300 && r8.frame.width >= 300, r8.frame);
    check('R8 ≤760px：整頁沒有橫向捲軸', r8.doc <= 390, r8.doc);
    check('R8 ≤760px：待處理橫條在舞台上方、自己橫捲（內容比寬度長）',
      r8.bar.bottom <= r8.stage.top + 1 && r8.overflowX === 'auto' && r8.scroll[0] > r8.scroll[1], r8);
    check('R8 ≤760px：右欄排在舞台下面', r8.rt.top >= r8.stage.bottom - 1, r8);
    check('S8 ≤760px 直排：沒有分隔線', r8.split === 'none', r8.split);
    await mob.screenshot({path: path.join(shots, 'right-term-mobile.png'), fullPage: true});
    // fullPage 截圖在 Chromium 不畫視窗外的跨 origin iframe（整頁圖上終端那一塊是空白）。
    // 捲到右欄再照一張視窗內的，才看得出終端真的畫在舞台下面。
    await mob.$eval('#right-term', n => n.scrollIntoView({block: 'start'}));
    await sleep(500);
    await mob.screenshot({path: path.join(shots, 'right-term-mobile-term.png')});
    await mob.click('#work-status > summary');
    await mob.$eval('#active-list [data-queue-id="' + W3 + '"]', n => n.scrollIntoView({block: 'center'}));
    await mob.click('#active-list [data-queue-id="' + W3 + '"]');
    await mob.waitForSelector('#detail.on');
    await sleep(400);
    const d8 = await mob.evaluate(() => document.getElementById('detail').getBoundingClientRect().toJSON());
    check('D4 ≤760px：貓詳情全螢幕（對照組 D1 在 1440px 只蓋舞台）',
      Math.abs(d8.left) <= 1 && Math.abs(d8.top) <= 1 && d8.width >= 389 && d8.height >= 843, d8);
    await mob.close();

    // ── RA 外觀跨 origin（ADR-0019）：字級與配色送進終端頁 ──
    /* 終端頁在**另一個 origin**，所以它拿不到 <html data-color-scheme>，也套不到面板的 zoom。
       面板用 postMessage 送過去，js/term.js 兩道檢查（來源、白名單）都過了才收。
       每一條「應該被擋」都配一個「應該會過」的對照組——否則「白名單有效」跟
       「訊息根本沒送到」在綠燈下長得一模一樣。 */
    const look = await browser.newPage({viewport: {width: 1440, height: 900}});
    await routes(look);
    await look.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await look.waitForSelector('#rt-frames iframe[data-rt-kind="orch"]');
    const lookFrame = await until(async () =>
      look.frames().find(f => f.url().startsWith(TERM + '/term?id=' + ORCH)));
    // 終端頁載完（xterm 的 <script> 跑過）才有 --ui-zoom 可讀
    await until(async () => lookFrame.evaluate(() => !!document.getElementById('connect')));
    const termLook = () => lookFrame.evaluate(() => ({
      zoom: document.documentElement.style.getPropertyValue('--ui-zoom'),
      scheme: document.documentElement.dataset.colorScheme || '',
      headerBg: getComputedStyle(document.querySelector('header')).backgroundColor,
    }));

    /* 對照組。面板在右欄建好之後會**主動送一次目前的外觀**（panel.html：RIGHT 建好就
       setFontScale/setColorScheme），所以這一格一載進來就已經是 100%／淺色——
       不是「還沒收到任何訊息」。分清楚這兩件事很重要：下面那幾條「應該被忽略」
       如果訊息根本沒送到，也會長得一樣綠。 */
    /* **要等，不能只讀一次。** 這個訊息是非同步的（面板在 iframe 的 load 事件補送），
       直接讀會偶爾讀到還沒收到的狀態——2026-09-16 第一次跑突變測試時，
       對照組就是這樣假紅的，而假紅的對照組會讓整批突變根本沒跑到。 */
    const before = await until(async () => {
      const v = await termLook();
      return (v.zoom === '1' && v.scheme === 'light') ? v : null;
    }, 6000);
    check('RA 對照組：一載進來就收到面板目前的外觀（100% / 淺色）',
      !!before, before || await termLook());

    await look.click('#appearance-menu > summary');
    await look.click('[data-font-scale="1.3"]');
    await look.click('#scheme-dark');
    const after = await until(async () => {
      const v = await termLook();
      return (v.zoom === '1.3' && v.scheme === 'dark') ? v : null;
    }, 5000);
    check('RA 面板切 130% ＋ 深色 → 終端頁跟著（跨 origin postMessage）', !!after, after || await termLook());

    // xterm 自己的字級＝round(13 × 倍率)。**不是**靠 zoom 放大 canvas（那會糊）。
    /* **一定要量 .xterm-rows**。`querySelector('.xterm-rows, .xterm')` 會回文件順序的第一個，
       也就是外層的 .xterm——它的字級是頁面繼承來的 14px，不管 xterm 設了什麼都不會變，
       於是這一條永遠紅（實測踩過）。 */
    const fontSize = await until(async () => lookFrame.evaluate(() => {
      const el = document.querySelector('#term .xterm-rows');
      const v = el ? parseFloat(getComputedStyle(el).fontSize) : null;
      return v === 17 ? v : null;
    }), 5000);
    check('RA xterm 字級 = round(13 × 1.3) = 17px', fontSize === 17, fontSize);

    /* 白名單：非法倍率整個訊息丟掉。從父頁直接送（繞過 js/prefs.js 的那一道），
       測的才是 js/term.js 自己那一道。 */
    await look.evaluate(t => {
      const f = document.querySelector('#rt-frames iframe[data-rt-kind="orch"]');
      for (const bad of [9, 0, -1, 1.2, 1e9, '1.3', null]) {
        f.contentWindow.postMessage({type: 'panel-font-scale', scale: bad}, t);
      }
      f.contentWindow.postMessage({type: 'panel-color-scheme', scheme: 'neon'}, t);
      f.contentWindow.postMessage({type: 'panel-color-scheme', scheme: 'Dark'}, t);
    }, TERM);
    await sleep(400);
    const afterBad = await termLook();
    check('RA 非白名單的倍率／配色一律忽略（維持 1.3 / dark，不是照套也不是夾值）',
      afterBad.zoom === '1.3' && afterBad.scheme === 'dark', afterBad);

    /* 來源檢查：**從 iframe 自己**發同一個訊息。這樣 e.origin 是終端 origin（不是面板），
       e.source 是它自己（不是 window.parent）——兩個條件都不符，必須被丟掉。
       拆掉 js/term.js 的來源檢查，這一條就會變紅（tests/right_term_mutants.py）。 */
    await lookFrame.evaluate(() => {
      window.postMessage({type: 'panel-font-scale', scale: 0.9}, '*');
      window.postMessage({type: 'panel-color-scheme', scheme: 'light'}, '*');
    });
    await sleep(400);
    const afterSpoof = await termLook();
    check('RA 來源不符的訊息被忽略（不是父視窗、origin 也不是面板）',
      afterSpoof.zoom === '1.3' && afterSpoof.scheme === 'dark', afterSpoof);

    // 新開的那一格也要拿到目前的外觀（load 事件補送）
    await look.click('#blocked-list [data-term-id="' + WA + '"]');
    const newFrame = await until(async () =>
      look.frames().find(f => f.url().startsWith(TERM + '/term?id=' + WA)));
    const newLook = await until(async () => {
      const v = await newFrame.evaluate(() => ({
        zoom: document.documentElement.style.getPropertyValue('--ui-zoom'),
        scheme: document.documentElement.dataset.colorScheme || ''}));
      return (v.zoom === '1.3' && v.scheme === 'dark') ? v : null;
    }, 6000);
    check('RA 之後才開的那一格也拿到目前的外觀（iframe load 時補送）', !!newLook, newLook);
    await look.screenshot({path: path.join(shots, 'right-term-dark-130.png')});
    await look.close();

    // ── R9 ≤1280px ──
    const mid = await browser.newPage({viewport: {width: 1280, height: 800}});
    await routes(mid);
    await mid.goto(PANEL + '/?view=focus', {waitUntil: 'domcontentloaded'});
    await mid.waitForSelector('#rt-frames iframe');
    const w9 = await mid.$eval('#right-term', n => n.getBoundingClientRect().width);
    check('R9 ≤1280px：右欄收窄到 360px（對照組 R1 在 1440px 是 420px）', Math.abs(w9 - 360) <= 1, w9);
    await mid.close();
  } catch (e) {
    check('例外：' + (e && e.message), false, String(e && e.stack).slice(0, 600));
  } finally {
    if (browser) await browser.close();
    check('Z 收工時伺服器端沒有留下任何終端（寬限期內收掉）',
      await until(async () => (await live()).live === 0, 15000), await live().catch(() => null));
    fx.stdin.end();
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  process.exit(ok === results.length ? 0 : 1);
})().catch(e => { console.error(e); process.exit(1); });
