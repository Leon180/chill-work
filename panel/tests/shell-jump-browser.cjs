/* 右欄 shell 分頁＋任務／動態↔分頁雙向跳轉＋分頁第一次打開就自動連線（2026-09-15）的瀏覽器測試。
 *
 * 兩個引擎：python3 tests/run-browser-engines.py -k shell-jump
 * 直接跑（Chromium，截圖寫到 docs/shots/shell-jump-*.png）：node tests/shell-jump-browser.cjs
 *
 * 伺服器端同 tests/right-term-browser.cjs：`python3 tests/term_test.py --serve`（真的 panel.Handler、真的 term.py、
 * 假的 claude、假的登入 shell）。「開了哪些行程、誰收到哪些鍵、判定被問了誰」一律從伺服器端（/__live）讀。
 * 「此刻行程在跑」由 /__perm 設定（真的是 panel_term_auto，單元測試在 tests/test_panel_shell_jump.py）。
 * /api/state、/api/orch/primary、/api/tracking 在瀏覽器端換成固定的假資料。
 *
 * 每一組「應該擋下／不動」都配一個「應該會過／會動」的對照組。 */
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const shots = path.join(ROOT, 'docs', 'shots');
// 全部要在 fixture 的 BOARD 裡（term_test.py），否則 term.py 開不了
const ORCH = 'abcdef02', WA = 'feedbeef', WB = 'abcdef01', W3 = 'cafebabe', W4 = 'facefeed';

const cat = (id, name, extra) => Object.assign({id, name, group: 'working', pose: 'typing', tokens: 1,
  says: [], note: '', detail: '', stale_h: 1, risk: null, proc: [], respawnable: false, waking: null}, extra);
const snapshot = {at: 'shell-jump fixture', capacity: {busy: 1, load: 0.1, awaiting: 2, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [cat(WA, '權限 A', {group: 'waiting', pose: 'sign', pending_tool: 'Bash: ls'}),
         cat(WB, '權限 B', {group: 'waiting', pose: 'sign', pending_tool: 'Edit: x'}),
         cat(W3, '有分頁的 worker', {detail: '很長的內容\n'.repeat(80)}),
         cat(W4, '沒有分頁的 worker', {detail: '很長的內容\n'.repeat(80)})]};
// GET /api/orch/primary（2026-09-16 起只回常駐那一支，見 ORCH-ENTRY.md）
const orchFixture = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '',
  primary: ORCH, label: 'orch', state: 'working', why: '',
  inbox: {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0}};
const ev = (key, cats) => ({key, kind: 'comment', head: '新留言', label: '#1', title: 't', text: '動態 ' + key, author: 'max',
  link: '', cats, via: ['session'], source: 'github', at: 1789108200, read: false, self: false});
const tracking = {enabled: true, interval_s: 600, deep_every_s: 1800, deep_every_rounds: 3, next_at: '',
  selfcheck: {running: false, results: []}, last_round: {}, sources: {}, alerts: [],
  bindings: {at: '', notes: [], cats: {}, targets: []}, unread: 2, unread_by_cat: {},
  watch: {orgs: [], pin_cap: 50, pins_error: '', pins: [], threads: []},
  events: [ev('ev-w3', [W3]), ev('ev-wb', [WB])]};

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
  const perm = async (sid, v) => (await fetch(SIM + '/__perm?sid=' + sid + '&v=' + v)).json();
  const spawnedOf = (l, id) => l.spawned_sids.filter(s => s === id).length;
  let step = '';                                  // 例外時知道卡在哪一步
  let browser = null;
  try {
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    fs.mkdirSync(shots, {recursive: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 720}});
    const errors = [];
    page.on('pageerror', e => errors.push('pageerror: ' + e.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });
    await page.route('**/api/state*', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(snapshot)}));
    await page.route('**/api/orch/primary', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(orchFixture)}));
    await page.route('**/api/tracking', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(tracking)}));
    await page.goto(PANEL + '/', {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#rt-frames iframe[data-rt-kind="orch"]', {timeout: 15000});
    await page.waitForSelector('#blocked-list [data-term-id]', {timeout: 15000});
    const frameOf = id => page.frames().find(f => f.url().startsWith(TERM + '/term?id=' + id));
    const srcOf = id => page.$eval('#rt-frames iframe[data-rt-id="' + id + '"]', n => n.getAttribute('src'));
    // openDetail 是頁面上的全域函式：包一層計數（「沒有迴圈」＝一次點擊恰好開一次詳情）
    await page.evaluate(() => {
      const orig = window.openDetail;
      window.__od = [];
      window.openDetail = function (k) { window.__od.push(k.id); return orig.apply(this, arguments); };
    });
    const st = () => page.evaluate(() => {
      const f = document.activeElement, s = RIGHT.state(), d = document.getElementById('detail');
      const feed = document.getElementById('tracking-dialog');
      const rtBox = document.getElementById('right-term').getBoundingClientRect();
      const stageBox = document.querySelector('.focus-view').getBoundingClientRect();
      const active = document.querySelector('#rt-frames iframe:not([hidden])');
      const aBox = active ? active.getBoundingClientRect() : null;
      return {tabs: s.tabs.map(t => t.id), used: Object.fromEntries(s.tabs.map(t => [t.id, t.usedAt])), active: s.active,
        od: window.__od.slice(), detailOn: d.classList.contains('on'), name: document.getElementById('d-name').textContent,
        rterm: document.body.dataset.rterm, notice: s.notice,
        noticeText: document.getElementById('rt-notice').textContent,
        /* 動態 overlay 與工作區幾何：用來證明開啟前後舞台與終端沒有被重新排版。 */
        feedOpen: !!(feed && feed.open), feedBox: feed && feed.open ? feed.getBoundingClientRect().toJSON() : null,
        rtBox: rtBox.toJSON(), stageBox: stageBox.toJSON(), activeFrame: aBox ? aBox.toJSON() : null, vw: window.innerWidth,
        focusTag: f ? f.tagName : '', focusCls: f ? f.className : '', focusRt: f && f.dataset ? f.dataset.rtId || '' : ''};
    });
    const reset = () => page.evaluate(() => { window.__od = []; });
    const pickTab = id => page.click('#rt-tabs [data-rt-tab="' + id + '"] .rt-pick');
    const closeTab = async id => { await page.click('#rt-tabs [data-rt-tab="' + id + '"] .rt-x'); await sleep(300); };

    // ── 前置：W3 有分頁（行程沒在跑：網址請求了、伺服器沒准），右欄目前看 orchestrator ──
    step = '前置';
    await page.evaluate(id => openTerm(id), W3);
    await page.waitForSelector('#rt-frames iframe[data-rt-id="' + W3 + '"]');
    await pickTab(ORCH);
    await reset();
    const j0 = await st();
    check('J0 前置：W3 有分頁、右欄在看 orchestrator、詳情沒開', j0.tabs.includes(W3) && j0.active === ORCH && !j0.detailOn, j0);

    // ── J1 任務 → 分頁：任務列表那一列 ──
    step = 'J1';
    await page.evaluate(() => setView('list'));
    await sleep(200);
    const used0 = j0.used[W3];
    await page.click('#work-table-body [data-work-id="' + W3 + '"]');
    await sleep(300);
    const j1 = await st();
    check('J1 點任務列表那一列（有分頁）→ 右欄切到 W3、詳情照舊打開', j1.active === W3 && j1.detailOn && j1.name === '有分頁的 worker', j1);
    check('J1 鍵盤焦點留在詳情抽屜（不是終端 iframe）', j1.focusCls === 'd-close' && j1.focusTag !== 'IFRAME', j1);
    check('J1 沒有迴圈：詳情恰好開一次', j1.od.join() === W3, j1.od);
    check('J1 這次切換算「用到」W3（usedAt 更新）', j1.used[W3] > used0, {before: used0, after: j1.used[W3]});
    await page.screenshot({path: path.join(shots, 'shell-jump-task-to-tab.png')});

    // ── J2 沒有分頁：右欄完全不動（收合著也不展開） ──
    step = 'J2';
    await page.evaluate(() => setRightOpen(false));
    await reset();
    const b2 = await st();
    await page.click('#work-table-body [data-work-id="' + W4 + '"]');
    await sleep(300);
    const j2 = await st();
    check('J2 點沒有分頁的那一列 → 詳情換成 W4，右欄分頁與目前那格都不變、不開新分頁',
      j2.name === '沒有分頁的 worker' && j2.tabs.join() === b2.tabs.join() && j2.active === b2.active && !j2.tabs.includes(W4), {b2, j2});
    check('J2 右欄收合著 → 仍然收合（沒分頁不動）', j2.rterm === 'closed' && j2.od.join() === W4, j2);
    await page.click('#work-table-body [data-work-id="' + W3 + '"]');
    await sleep(300);
    const j2b = await st();
    check('J2 對照組：同樣收合著，點有分頁的 W3 → 右欄展開、切到 W3、焦點仍在抽屜',
      j2b.rterm === 'open' && j2b.active === W3 && j2b.focusCls === 'd-close', j2b);

    // ── J3 待處理橫條（非權限的 chip）與舞台上的貓 ──
    step = 'J3';
    await page.evaluate(() => { closeDetail(); setView('focus'); });   // 開著的詳情會蓋住 #work-status 的 chip
    await pickTab(ORCH);
    await page.evaluate(() => { document.getElementById('work-status').open = true; });
    await page.waitForSelector('#active-list [data-queue-id="' + W3 + '"]');
    await reset();
    await page.click('#active-list [data-queue-id="' + W3 + '"]');
    await sleep(300);
    const j3 = await st();
    check('J3 點待處理橫條的 chip（有分頁）→ 右欄切到 W3、焦點在抽屜、詳情一次',
      j3.active === W3 && j3.focusCls === 'd-close' && j3.od.join() === W3, j3);
    await page.evaluate(() => { document.getElementById('work-status').open = false; closeDetail(); });
    await pickTab(ORCH);
    await reset();
    const catClicked = await page.evaluate(id => {
      const el = document.querySelector('#cats [data-id="' + id + '"]');
      if (!el) return false;
      el.click();
      return true;
    }, W3);
    await sleep(300);
    const j3b = await st();
    check('J3 點舞台上的貓（有分頁）→ 右欄切到 W3、焦點在抽屜、詳情一次',
      catClicked && j3b.active === W3 && j3b.focusCls === 'd-close' && j3b.od.join() === W3, {catClicked, j3b});

    // ── J4 分頁 → 任務：worker 分頁 ──
    step = 'J4';
    await page.evaluate(() => { closeDetail(); setView('list'); });
    await sleep(200);
    await page.click('#work-table-body [data-work-id="' + W4 + '"]');
    await pickTab(ORCH);
    await page.evaluate(() => { document.getElementById('detail').scrollTop = 0; });
    await reset();
    const b4 = await st();
    await pickTab(W3);
    await sleep(500);
    const j4 = await st();
    const scroll4 = await page.evaluate(() => {
      const d = document.getElementById('detail'), t = document.getElementById('d-tracking');
      return {scrollTop: d.scrollTop, scrollable: d.scrollHeight > d.clientHeight + 10,
        offset: Math.round(t.getBoundingClientRect().top - d.getBoundingClientRect().top)};
    });
    check('J4 前置：詳情開著的是別隻（W4）', b4.detailOn && b4.name === '沒有分頁的 worker', b4);
    check('J4 點 worker 分頁 → 詳情換成那一支（W3）', j4.detailOn && j4.name === '有分頁的 worker' && j4.active === W3, j4);
    check('J4 捲到「任務動態」區塊', scroll4.scrollable && scroll4.scrollTop > 0 && Math.abs(scroll4.offset) <= 40, scroll4);
    check('J4 鍵盤焦點留在終端（W3 的 iframe）', j4.focusTag === 'IFRAME' && j4.focusRt === W3, j4);
    check('J4 沒有迴圈：詳情恰好開一次、右欄仍在 W3', j4.od.join() === W3 && j4.active === W3, j4);
    await page.screenshot({path: path.join(shots, 'shell-jump-tab-to-task.png')});
    await page.evaluate(() => setView('focus'));   // 列表檢視會把待處理橫條藏起來；下面要點權限 chip
    await sleep(200);

    /* ── J5 orchestrator 分頁：左邊完全不動 ──
       2026-09-16 之前這裡會展開右欄頂部的 orchestrator 狀態區（`#rt-orch`），
       那塊已移除，所以現在 orchestrator 分頁跟 shell 分頁一樣：右欄切過去，左邊一個字都不改。 */
    step = 'J5';
    await reset();
    await pickTab(ORCH);
    await sleep(300);
    const j5 = await st();
    check('J5 點 orchestrator 分頁 → 不開、不換左邊詳情（那塊狀態區已移除，沒有東西要展開）',
      j5.active === ORCH && j5.od.length === 0 && j5.name === '有分頁的 worker', j5);

    // ── J6 shell：按「＋」直接連線、左邊不動、中斷後不自動、上限、關掉連子孫一起收 ──
    step = 'J6';
    await reset();
    const b6 = await st();
    await page.click('#rt-tabs .rt-add-shell');
    await page.waitForSelector('#rt-frames iframe[data-rt-kind="shell"]');
    const shellSrc = await page.$eval('#rt-frames iframe[data-rt-kind="shell"]', n => n.getAttribute('src'));
    const lanes = await page.evaluate(() => [...document.querySelectorAll('#rt-tabs .rt-lane')].map(l => l.getAttribute('aria-label')));
    check('J6 ＋ Terminal → SHELL 分組多一格，網址恰為 /term?shell=1&autoconnect=1',
      shellSrc === TERM + '/term?shell=1&autoconnect=1' && lanes.join() === 'ORCHESTRATOR,WORKER SESSIONS,SHELL', {shellSrc, lanes});
    const shellUp = await until(async () => (await live()).live_kinds.includes('shell'), 10000);
    const shellFrame = await until(async () => {
      const f = page.frames().find(x => x.url() === TERM + '/term?shell=1&autoconnect=1');
      return f && (await f.$('#connect')) ? f : null;
    });
    const shellStatus = await until(async () => { const s = await shellFrame.textContent('#status'); return /已自動連線/.test(s) ? s : null; });
    check('J6 按「＋」就直接連線（不用按「連線」）：伺服器端開出 shell、顯示「已自動連線到 Terminal」、「中斷」可按',
      shellUp && shellStatus === '已自動連線到 Terminal' && !(await shellFrame.$eval('#close', n => n.disabled)),
      {shellUp, shellStatus, live: await live()});
    const j6 = await st();
    check('J6 開 shell 分頁 → 左邊不動（詳情不換、不開）',
      j6.od.length === 0 && j6.name === b6.name && j6.detailOn === b6.detailOn && j6.active === 'shell-1', j6);
    await pickTab(ORCH);
    await reset();
    await pickTab('shell-1');
    await sleep(300);
    const j6b = await st();
    check('J6 點 shell 分頁 → 左邊不動', j6b.od.length === 0 && j6b.name === b6.name && j6b.active === 'shell-1', j6b);
    await until(async () => (await shellFrame.evaluate(() => (document.querySelector('.xterm-rows') || {}).textContent || '')).includes('STUB SHELL'));
    await page.keyboard.type('e');
    check('J6 打字進 shell 的 PTY', await until(async () => ((await live()).inputs.shell || '').includes('65')), await live());
    await page.screenshot({path: path.join(shots, 'shell-jump-shell.png')});
    const shellPid = ((await live()).shells.find(s => s.alive[0]) || {}).pid;
    await shellFrame.click('#close');
    const downed = await until(async () => /已斷開/.test(await shellFrame.textContent('#status')), 8000);
    await sleep(2500);
    const l6c = await live();
    check('J6 按「中斷」之後同一格不自動再連（伺服器端沒有 shell、顯示已斷開）',
      downed && !l6c.live_kinds.includes('shell') && l6c.shells.every(s => !s.alive[0]), {downed, l6c});
    await page.click('#rt-tabs .rt-add-shell');
    await page.waitForSelector('#rt-tabs [data-rt-tab="shell-2"]');
    check('J6 對照組：再按一次「＋」是新的一次，直接連線', await until(async () => (await live()).live_kinds.includes('shell'), 10000), await live());
    await page.click('#rt-tabs .rt-add-shell');
    await sleep(300);
    const j6c = await st();
    check('J6 開滿 2 個 → 第三次顯示「已開滿 2 個 Terminal」、shell 仍是 2 個、worker 分頁一格都沒少',
      j6c.notice === 'info' && j6c.noticeText.includes('已開滿 2 個 Terminal')
      && j6c.tabs.filter(t => t.startsWith('shell-')).length === 2 && j6c.tabs.includes(W3), j6c);
    await page.screenshot({path: path.join(shots, 'shell-jump-shell-full.png')});
    const running2 = (await live()).shells.find(s => s.alive[0] && s.pid !== shellPid);
    await closeTab('shell-2');
    const shellGone = await until(async () => {
      const s = (await live()).shells.find(x => running2 && x.pid === running2.pid);
      return s && s.alive.every(a => !a);
    }, 12000);
    check('J6 ✕ 關掉 shell 分頁 → shell 與它的孫行程（含另一個群組的）伺服器端全部結束', !!running2 && shellGone,
      {running2, live: await live()});
    await closeTab('shell-1');

    // ── J7 分頁第一次打開就自動連線（伺服器判定行程在跑） ──
    step = 'J7a 在跑的 session 從任務列表開';
    await perm(W4, 1);
    await page.evaluate(() => { closeDetail(); setView('list'); });
    await sleep(200);
    await page.click('#work-table-body [data-work-id="' + W4 + '"]');
    await page.waitForSelector('#detail.on #d-term');
    await page.click('#d-term');                                   // 詳情抽屜「在面板中開啟終端」
    await page.waitForSelector('#rt-frames iframe[data-rt-id="' + W4 + '"]');
    const w4Src = await srcOf(W4);
    const w4Up = await until(async () => (await live()).live_sids.includes(W4), 12000);
    const w4Frame = await until(async () => frameOf(W4));
    const w4Status = await until(async () => { const s = await w4Frame.textContent('#status'); return /已自動連線/.test(s) ? s : null; });
    check('J7 行程在跑的 session 從任務列表開（不是權限 chip、不在等權限）→ 第一次打開就自動連線',
      w4Src === TERM + '/term?id=' + W4 + '&autoconnect=1' && w4Up, {w4Src, live: await live()});
    check('J7 iframe 內顯示「已自動連線到 <id>」，而且「中斷」可以按',
      w4Status === '已自動連線到 ' + W4 && !(await w4Frame.$eval('#close', n => n.disabled)), w4Status);
    await page.screenshot({path: path.join(shots, 'shell-jump-autoconnect.png')});

    step = 'J7b 行程結束後同一格';
    const w4n = spawnedOf(await live(), W4);
    await fetch(SIM + '/__kill?sid=' + W4);
    const w4Down = await until(async () => /已斷開/.test(await w4Frame.textContent('#status')), 10000);
    await sleep(3000);
    const l7b = await live();
    check('J7 行程結束（斷線）之後同一格不自動再連（伺服器端沒有再開、顯示已斷開）',
      w4Down && spawnedOf(l7b, W4) === w4n && !l7b.live_sids.includes(W4), {w4Down, w4n, l7b});
    const w4El = await page.$('#rt-frames iframe[data-rt-id="' + W4 + '"]');
    await page.evaluate(id => openTerm(id), W4);
    await sleep(2500);
    const l7c = await live();
    check('J7 分頁還開著時再從入口點同一支 → 只切過去，不換頁、不自動連',
      (await w4El.evaluate(n => n.isConnected)) && spawnedOf(l7c, W4) === w4n, {w4n, now: spawnedOf(l7c, W4)});
    await closeTab(W4);
    await page.evaluate(id => openTerm(id), W4);
    check('J7 對照組：關掉分頁再從入口打開＝新的一次 → 又自動連上',
      await until(async () => { const l = await live(); return spawnedOf(l, W4) > w4n && l.live_sids.includes(W4); }, 12000), await live());
    await closeTab(W4);

    step = 'J7d 停下的 session 從權限 chip 開';
    await page.evaluate(() => { closeDetail(); setView('focus'); });
    await sleep(200);
    for (const [v, why] of [['0', '已停下／結束'], ['unknown', '資料不足']]) {
      await perm(WB, v);
      await page.click('#blocked-list [data-term-id="' + WB + '"]');
      await page.waitForSelector('#rt-frames iframe[data-rt-id="' + WB + '"]');
      const src = await srcOf(WB);
      await sleep(2500);
      const l = await live();
      const s = await (await until(async () => frameOf(WB))).textContent('#status');
      check('J7 ' + why + '的 session 從權限 chip 開 → 網址照樣請求，伺服器沒准：沒開行程（不喚醒）、顯示「連線」按鈕',
        src.endsWith('&autoconnect=1') && !l.spawned_sids.includes(WB) && s === '未連線', {src, s, spawned: l.spawned_sids});
      await closeTab(WB);
    }
    await perm(WA, 1);
    await page.click('#blocked-list [data-term-id="' + WA + '"]');
    await page.waitForSelector('#rt-frames iframe[data-rt-id="' + WA + '"]');
    check('J7 對照組：在跑（且在等權限）的從權限 chip 開 → 自動連上',
      await until(async () => (await live()).live_sids.includes(WA), 12000), await live());

    // ── J9 動態 → 終端分頁（B'）：任務動態清單的「🐾 貓名」 ──
    step = 'J9 動態 🐾';
    await pickTab(ORCH);
    await page.evaluate(() => { closeDetail(); });
    await reset();
    await page.evaluate(() => Tracking.open());
    await page.waitForSelector('#tracking-dialog [data-trk-open-cat="' + W3 + '"]', {timeout: 8000});
    await page.click('#tracking-dialog [data-trk-open-cat="' + W3 + '"]');
    await sleep(400);
    const j9 = await st();
    /* 2026-09-16：動態面板不再自己關掉——Leon 要「動態在右、相關任務在左，兩邊一起看」。 */
    check('J9 點動態的「🐾 貓名」（有分頁）→ 詳情打開、動態留著、右欄切到那個分頁、焦點留在抽屜',
      j9.feedOpen && j9.detailOn && j9.name === '有分頁的 worker' && j9.active === W3 && j9.focusTag !== 'IFRAME', j9);
    check('J9 詳情在左、動態 overlay 浮在最右上層並覆蓋終端區域',
      j9.feedBox && j9.feedBox.left > 0 && j9.feedBox.left < j9.rtBox.right
      && Math.abs(j9.feedBox.right - j9.vw) <= 2
      && Math.abs(j9.feedBox.top - j9.rtBox.top) <= 2 && Math.abs(j9.feedBox.bottom - j9.rtBox.bottom) <= 2,
      {feedBox: j9.feedBox, rtBox: j9.rtBox, vw: j9.vw});
    check('J9 關掉動態不會把詳情一起關掉',
      await page.evaluate(() => { Tracking.close();
        return !document.getElementById('tracking-dialog').open && document.getElementById('detail').classList.contains('on'); }), '');
    check('J9 沒有迴圈：詳情恰好開一次', j9.od.join() === W3, j9.od);
    await page.evaluate(() => { closeDetail(); setRightOpen(false); });
    await reset();
    const b9 = await st();
    await page.evaluate(() => Tracking.open());
    await page.waitForSelector('#tracking-dialog [data-trk-open-cat="' + WB + '"]', {timeout: 8000});
    await page.click('#tracking-dialog [data-trk-open-cat="' + WB + '"]');
    await sleep(400);
    const j9b = await st();
    check('J9 點沒有分頁的那一隻的 🐾 → 詳情打開，右欄不變（收合著、分頁與目前那格不動、不開新分頁）',
      j9b.detailOn && j9b.name === '權限 B' && j9b.rterm === 'closed' && j9b.tabs.join() === b9.tabs.join()
      && j9b.active === b9.active && !j9b.tabs.includes(WB) && j9b.od.join() === WB, {b9, j9b});
    await page.evaluate(() => setRightOpen(true));

    /* ── J10 overlay 開著時不重新排版、也不斷線；關掉後 terminal 立即可操作。 */
    step = 'J10 動態 overlay 不改版面或終端連線';
    await page.evaluate(() => Tracking.close());
    await sleep(250);
    await pickTab(WA);
    await sleep(400);
    const b10 = await st();
    await page.evaluate(() => Tracking.open());
    await page.waitForSelector('#tracking-dialog[open]');
    await sleep(250);
    const j10 = await st();
    check('J10 前置：WA 的終端還連著、動態面板開著', j10.feedOpen && (await live()).live_sids.includes(WA),
      {feedOpen: j10.feedOpen, live: await live()});
    check('J10 動態浮在終端上層，但底下 iframe 尺寸與位置保持不變',
      !!j10.activeFrame && j10.activeFrame.width > 0 && j10.activeFrame.height > 0
      && j10.feedBox.left < j10.activeFrame.right
      && Math.abs(j10.activeFrame.left - b10.activeFrame.left) <= 1
      && Math.abs(j10.activeFrame.width - b10.activeFrame.width) <= 1,
      {before:b10.activeFrame, activeFrame:j10.activeFrame, feedBox:j10.feedBox});
    check('J10 開動態不改 Focus Space 或右欄的位置與寬度',
      Math.abs(j10.rtBox.left - b10.rtBox.left) <= 1 && Math.abs(j10.rtBox.width - b10.rtBox.width) <= 1
      && Math.abs(j10.stageBox.left - b10.stageBox.left) <= 1 && Math.abs(j10.stageBox.width - b10.stageBox.width) <= 1,
      {open:{rt:j10.rtBox,stage:j10.stageBox}, closed:{rt:b10.rtBox,stage:b10.stageBox}});
    await page.screenshot({path: path.join(shots, 'shell-jump-feed-right.png')});
    const j10b = await page.evaluate(() => { closeDetail();
      return {feedOpen: document.getElementById('tracking-dialog').open,
              detailOn: document.getElementById('detail').classList.contains('on')}; });
    check('J10 關掉詳情不會把動態一起關掉', j10b.feedOpen && !j10b.detailOn, j10b);
    await page.evaluate(() => Tracking.close());
    await page.waitForFunction(() => !document.querySelector('#tracking-dialog[open]'));
    await pickTab(WA);
    await page.keyboard.type('z');
    check('J10 關掉動態後仍打得進原本連線中的終端 PTY',
      await until(async () => (((await live()).inputs || {})[WA] || '').includes('7a')), await live());
    const j10c = await st();
    check('J10 動態關掉之後右欄回到原寬（localStorage 記的寬度沒有被動態那一格改掉）',
      !j10c.feedOpen && Math.abs(j10c.rtBox.width - b10.rtBox.width) <= 1,
      {after: j10c.rtBox.width, before: b10.rtBox.width});

    check('J 面板頁全程沒有 JS 錯誤', errors.length === 0, errors);
    await page.close();

    // ── J8 遠端層：沒有 shell 入口、沒有任何請求打到終端 origin ──
    step = 'J8';
    const remote = await browser.newPage({viewport: {width: 1440, height: 900}});
    const termReqs = [];
    remote.on('request', r => { if (r.url().startsWith(TERM)) termReqs.push(r.url()); });
    await remote.route('**/api/state*', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(snapshot)}));
    await remote.route('**/api/orch/primary', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(orchFixture)}));
    let rewritten = false;
    await remote.route(PANEL + '/', async route => {
      const res = await route.fetch();
      const original = await res.text();
      const body = original.replace('const LAYER_RAW = "local";', 'const LAYER_RAW = "remote";')
        .replace(/const TERM_PORT = "\d+";/, 'const TERM_PORT = "";');
      rewritten = body !== original && body.includes('const TERM_PORT = "";');
      route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body});
    });
    await remote.goto(PANEL + '/', {waitUntil: 'domcontentloaded'});
    await remote.waitForSelector('#rt-perms .rt-perm', {timeout: 15000});
    await sleep(800);
    const r8 = await remote.evaluate(() => ({add: document.querySelectorAll('.rt-add-shell').length,
      iframes: document.querySelectorAll('iframe').length}));
    check('J8 模擬遠端層：頁面確實改寫到了', rewritten, '');
    check('J8 遠端層沒有「＋ Terminal」、沒有 iframe、沒有請求打到終端 origin',
      r8.add === 0 && r8.iframes === 0 && termReqs.length === 0, {r8, termReqs});
    await remote.close();
  } catch (e) {
    check('例外（步驟：' + step + '）：' + (e && e.message).split('\n')[0], false, String(e && e.message).slice(0, 900));
  } finally {
    if (browser) await browser.close();
    check('Z 收工時伺服器端沒有留下任何終端，所有假 shell 與孫行程都結束',
      await until(async () => { const l = await live(); return l.live === 0 && l.shells.every(s => s.alive.every(a => !a)); }, 20000),
      await live().catch(() => null));
    fx.stdin.end();
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  process.exit(ok === results.length ? 0 : 1);
})().catch(e => { console.error(e); process.exit(1); });
