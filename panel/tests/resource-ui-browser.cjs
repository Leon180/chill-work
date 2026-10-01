/* 每支 session 的資源與 token 用量（GET /api/resources 的前端）瀏覽器測試。
 *
 * 跑法：node tests/resource-ui-browser.cjs
 *
 * 後端是 2026-09-15 那輪做完的（panel_resources.py／panel_proctree.py／panel_tokens.py，
 * commit d7a537a 已在 main），這一支只測前端：`#resource-status` 那顆抽屜打開之後
 * 畫出來的東西。契約來自 RESOURCE-TELEMETRY.md §6。
 *
 * 自己起一份面板（系統給的空 port）並確認回應的真的是它（waitUp）。隔離：
 *   - /api/state 與 /api/resources 都用**可變的**假資料回應——不依賴、也不動任何真的 session
 *   - PANEL_TERMINAL=0（不開 PTY）、便條／追蹤／jobs／projects 全指到暫存目錄
 *   - 一個 POST 都不發
 *
 * 這一支要守住的四件事（前三件是這輪的驗收條件）：
 *   1. `available:false` 的 session **不得出現 `0`**——「不知道」與「零」是兩件事（README 原則②）
 *   2. 遠端層（`sessions_available:false`）要把 `sessions_reason` 講出來，不是空白也不是 0
 *   3. 畫面與 DOM 不得出現 PID／完整 UUID／cwd／socket 路徑／transcript 路徑／指令參數
 *      （後端已有 leaks() 把關，這是前端這道）——fixture **故意多塞**那些欄位進來，
 *      所以這條測的是「前端只畫白名單欄位」，不是「後端沒送」
 *   4. 抽屜關著不輪詢；`sampled_at` 沒變不重畫（§6 建議，5 秒一次）
 *
 * 輸出一條一行 `PASS <名稱>`／`FAIL <名稱>`。截圖寫到 docs/shots/resource-ui-*.png。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const shots = path.join(ROOT, 'docs', 'shots');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'resource-ui-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\necho "[]"\n', {mode: 0o755});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

/* ── 板上的貓（/api/state）──────────────────────────────────
   只要 render() 跑得完就夠；這一支不測舞台。capacity 那三格是既有功能，
   下面 C 組要斷言它**沒有被資源那塊擠掉**。 */
const NONE = {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0};
const cat = (id, name) => ({id, name, group: 'working', pose: 'typing', says: [], tokens: 1200,
  note: '', detail: '', stale_h: 2, risk: null, proc: [], respawnable: false, waking: null,
  inbox: NONE, alive: {transcript_known: true, transcript_idle_s: 5, likely_stopped: false, why: 'fixture'}});
const state = {at: 'UI test fixture',
  capacity: {busy: 3, load: 0.33, awaiting: 1, max_awaiting: 4, ok: true, reason: '還可以再派 1 支'},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  /* ⚠️ 名字刻意**不含** `行程`／`結束`／`transcript` 這些字。
     2026-09-17 第一輪突變測試（tests/resource_ui_mutants.py）抓到：
     原本 bbbb0002 叫「行程已經結束的那支」，於是「U1 講出 reason」那條
     **靠板上的名字就過了**——把 reason 整條換成 `0%／0 MB` 的突變它照樣綠。
     斷言要驗的是後端送來的 reason，名字不能幫它作答。 */
  cats: [cat('aaaa0001', '吃資源的那支'), cat('bbbb0002', '已收工的那支'),
         cat('cccc0003', '少了紀錄的那支'), cat('eeee0005', 'XSS 欄位')]};

/* ── /api/resources ────────────────────────────────────────
   §6 的形狀。每個 session 物件**故意多帶** pid／cwd／transcript／socket／argv／uuid
   ——真的端點不會送這些（後端 leaks() 把關），這裡塞進來是為了證明前端只畫白名單欄位。 */
const LEAK = {pid: 55731, cwd: '/Users/me/cat-cafe-panel/.claude/worktrees/panel-resource-ui',
  uuid: '3f2a91c4-7d66-4b0e-9d1a-2c8e5f40ab77', socket: '/private/tmp/panel-term-55731.sock',
  transcript: '/Users/me/.claude/projects/-Users-lileon-cat-cafe-panel/3f2a91c4.jsonl',
  argv: ['claude', '--resume', '3f2a91c4-7d66-4b0e-9d1a-2c8e5f40ab77', '--print']};
const XSS = '<img src=x onerror="window.__pwned=1">';
const tokens = (extra) => Object.assign({available: true, input: 12345, output: 6789,
  cache_read: 1234567, cache_creation: 23456, total: 1277157,
  last_turn_at: '2026-09-15T13:30:00+08:00', skipped_lines: 0, source: 'transcript'}, extra);
/* panel_resources.py 的 WARN_RSS／WARN_CPU **原字串**（2026-09-17 從那支檔對過）。
   §6 只寫「固定兩條（CPU／RSS 口徑）」，照描述猜的字串會對不上。 */
const WARNINGS = ['rss_bytes is approximate and double-counts shared pages',
  "cpu_percent is ps's point-in-time estimate (macOS: decaying average), not a rate over the poll interval"];

function sample(at){
  return {
    sampled_at: at,
    system: {available: true, load1: 3.3, cores: 10, load_ratio: 0.33, busy_count: 3,
             budget: '3 worker x GOMAXPROCS 2 = 6 cores'},
    sessions_available: true,
    sessions: [
      // 吃最多 CPU 的那支，但故意擺在名單中間——排序是前端的事
      Object.assign({id: 'cccc0003', available: true, cpu_percent: 0.4, rss_bytes: 98566144,
        process_count: 2, top_process: 'claude', confidence: 'registry-root', sample_age_ms: 180,
        tokens: {available: false, reason: 'transcript not found'}}, LEAK),
      Object.assign({id: 'aaaa0001', available: true, cpu_percent: 137.5, rss_bytes: 2473295872,
        process_count: 9, top_process: 'go test', confidence: 'registry-root', sample_age_ms: 180,
        tokens: tokens()}, LEAK),
      // 資源不可用、token 仍可用（§6：兩個 available 各自獨立）
      Object.assign({id: 'bbbb0002', available: false, reason: 'session process is not running',
        tokens: tokens({total: 4200, input: 200, output: 0, cache_read: 4000, cache_creation: 0})}, LEAK),
      // 不在板上（orchestrator 自己／已結案但行程還在）
      Object.assign({id: 'dddd0004', available: true, cpu_percent: 2, rss_bytes: 524288000,
        process_count: 3, top_process: 'MCP', confidence: 'foreground-resume', sample_age_ms: 180,
        tokens: tokens({total: 900000})}, LEAK),
      // 不可信字串：reason 是封閉集合，但前端不能假設它乾淨
      Object.assign({id: 'eeee0005', available: false, reason: XSS,
        tokens: {available: false, reason: XSS}}, LEAK),
      /* id 不是 8 碼（契約說是 8 碼）。前端在邊界驗一次：不畫，但要說少畫了幾支。
         這一筆同時是「完整 UUID 不得出現在畫面上」的正面測法——
         id 欄位本身就是 UUID，濾掉才看不到。 */
      Object.assign({id: '3f2a91c4-7d66-4b0e-9d1a-2c8e5f40ab77', available: true, cpu_percent: 9,
        rss_bytes: 104857600, process_count: 1, top_process: 'claude',
        confidence: 'registry-root', sample_age_ms: 180, tokens: tokens()}, LEAK),
    ],
    warnings: WARNINGS,
  };
}
/* 遠端層（ADR-0013）：只有 system，sessions 一定是空的，原因在 sessions_reason。 */
const remoteSample = {
  sampled_at: '2026-09-17T10:00:00+08:00',
  system: {available: true, load1: 3.3, cores: 10, load_ratio: 0.33, busy_count: 3,
           budget: '3 worker x GOMAXPROCS 2 = 6 cores'},
  sessions_available: false, sessions_reason: 'session details are local-only', sessions: [],
  warnings: WARNINGS,
};

let RES = sample('2026-09-17T10:00:00+08:00');

const results = [];
function check(name, ok, detail){
  results.push({name, ok: !!ok});
  console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok || detail == null ? '' : '  ← ' + JSON.stringify(detail)));
}
async function eventually(page, fn, arg, ms){
  try { await page.waitForFunction(fn, arg, {timeout: ms || 9000}); return true; } catch (e) { return false; }
}

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {PANEL_PORT: PORT, PANEL_HEADLESS: '1', PANEL_TERMINAL: '0',
    PANEL_NOTES_PATH: notesPath, PANEL_TRACKING_DIR: path.join(tmp, 'tracking'), PANEL_CLAUDE_BIN: fakeClaude,
    PANEL_JOBS_DIR: path.join(tmp, 'jobs'), PANEL_PROJECTS_DIR: path.join(tmp, 'projects'),
    PANEL_ORCH_REGISTRY: path.join(tmp, 'dispatch-orchestrators'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh')});
  const child = spawn('python3', [path.join(ROOT, 'panel.py')], {env, stdio: ['ignore', 'pipe', 'pipe']});
  let log = '';
  child.stdout.on('data', d => { log += d; });
  child.stderr.on('data', d => { log += d; });
  return {child, log: () => log};
}
async function waitUp(server){
  for (let i = 0; i < 60; i++){
    if (server.child.exitCode !== null) throw new Error('面板起不來（多半是 port 被佔）：\n' + server.log());
    try {
      const r = await fetch(origin + '/api/notes');
      if (r.ok && (await r.json()).path === notesPath) return;
    } catch (e) { /* 還沒起來 */ }
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('15 秒內沒等到「我們自己的」面板：\n' + server.log());
}

/* 一支 session 那一列**看得見的文字**。
   （屬性裡的洩漏另外驗：L 組直接掃整塊 #resource-status 的 innerHTML。） */
const rowText = (page, id) => page.evaluate(i => {
  const el = document.querySelector('[data-res-id="' + i + '"]');
  return el && el.textContent.replace(/\s+/g, ' ').trim();
}, id);
/* token 那一格自己（`tokens.available` 與資源的 available 各自獨立，要分開斷言）。 */
const tokenCell = (page, id) => page.evaluate(i => {
  const el = document.querySelector('[data-res-id="' + i + '"] .res-tok');
  return el && el.textContent.replace(/\s+/g, ' ').trim();
}, id);
const open = async (page) => {
  await page.click('#resource-status > summary');
  await page.waitForTimeout(150);
};

async function routes(page, counter, resData){
  page.on('dialog', d => d.dismiss());
  await page.route('**/api/state', r => r.fulfill({json: state}));
  await page.route('**/api/resources', r => { counter.n++; r.fulfill({json: resData()}); });
}

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  fs.mkdirSync(shots, {recursive: true});
  const server = startServer();
  let browser = null;
  try {
    await waitUp(server);
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [], counter = {n: 0};
    page.on('pageerror', e => errors.push(e.message));
    await routes(page, counter, () => RES);
    await page.goto(origin + '/');
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 4);

    // ── P 抽屜關著不輪詢（§6）──
    await page.waitForTimeout(1200);
    check('P0 抽屜關著時不打 /api/resources', counter.n === 0, counter);
    /* 上面那條只證明「沒有人在這個時候叫它」。這一條證明的是**它自己會拒絕**——
       2026-09-17 的突變測試（tests/resource_ui_mutants.py）拆掉 resTick() 裡的
       `!box.open` 之後，上面那條照樣綠：因為輪詢是 toggle 才裝的，關著時本來就沒人叫。
       §6 的規矩是「抽屜關著可以不輪詢」，那就要有一條直接驗這個不變量的， */
    await page.evaluate(() => resTick());
    await page.waitForTimeout(250);
    check('P0 直接呼叫 resTick() 在關著時也不取樣', counter.n === 0, counter);
    await open(page);
    const first = await eventually(page, () => window.__resRenders >= 1);
    check('P1 打開後取樣並畫出來', first && counter.n >= 1, counter);

    // ── C 既有的容量三格沒有被擠掉（/api/state 的 capacity，不是資源）──
    const capacity = await page.evaluate(() => ({
      load: document.getElementById('cap-load').textContent,
      state: document.getElementById('resource-state').textContent,
      busy: document.getElementById('resource-busy').textContent,
      await_: document.getElementById('resource-await').textContent,
      reason: document.getElementById('resource-reason').textContent}));
    check('C1 容量狀態三格仍由 capacity 填（容量可用／3／1 / 4）',
      capacity.state === '容量可用' && capacity.busy === '3' && capacity.await_ === '1 / 4', capacity);
    check('C1 容量原因仍是 capacity.reason', capacity.reason === '還可以再派 1 支', capacity);
    check('C1 摘要的系統負載仍是 load_ratio', capacity.load === '0.33×', capacity);

    // ── A 可用的 session：一眼看出誰在吃資源 ──
    const order = await page.evaluate(() =>
      [...document.querySelectorAll('[data-res-id]')].map(n => n.dataset.resId));
    check('A1 依 CPU 由多到少排序，吃最多的在最前面', order[0] === 'aaaa0001', order);
    check('A1 五支都畫出來（含不在板上的 dddd0004）', order.length === 5, order);
    const top = await rowText(page, 'aaaa0001');
    check('A2 CPU 畫出來（137.5%）', /137\.5\s*%/.test(top), top);
    check('A2 記憶體轉成人看得懂的（2.3 GB）', /2\.3 GB/.test(top), top);
    check('A2 行程數與 top_process 都在（9／go test）', /9/.test(top) && /go test/.test(top), top);
    check('A2 token 總量畫出來（1.28M）', /1\.28M/.test(top), top);
    check('A2 rss 的原始位元組數不直接露出來', !/2473295872/.test(top), top);
    const board = await rowText(page, 'dddd0004');
    check('A3 不在板上的 session 標示出來', /不在板上/.test(board), board);
    const sum = await page.evaluate(() => {
      const el = document.querySelector('.res-sum');
      return el && el.textContent.replace(/\s+/g, ' ').trim();
    });
    // 合計只加還在跑的三支（137.5+2+0.4=139.9%、2.3G+500M+94M、9+3+2=14 支行程）
    check('A4 最上面一行是「在跑幾支／合計多少」', /在跑 3 支/.test(sum) && /139\.9%/.test(sum) && /14 支行程/.test(sum), sum);
    check('A4 合計不含資源讀不到的那兩支', !/在跑 5 支/.test(sum), sum);

    // ── U `available:false` 不得出現 0（這一輪的第一條驗收）──
    const dead = await rowText(page, 'bbbb0002');
    check('U1 資源不可用那支完全沒有 0 這個數字', dead !== null && !/0/.test(dead.replace(/bbbb0002/g, '')), dead);
    check('U1 講出 reason（行程已結束）而不是空白', /行程/.test(dead) && /結束|沒在跑/.test(dead), dead);
    check('U1 沒有 %、沒有 MB／GB、沒有「支」', !/%|MB|GB| 支/.test(dead), dead);
    check('U2 資源不可用但 token 仍可用（4.2k）', /4\.2k/.test(dead) && (await tokenCell(page, 'bbbb0002')) === 'token 4.2k', dead);
    const noTok = await rowText(page, 'cccc0003');
    check('U3 token 不可用時畫原因不畫 0', (await tokenCell(page, 'cccc0003')) === 'token 找不到 transcript',
      await tokenCell(page, 'cccc0003'));
    check('U3 同一支的資源仍照常畫（0.4%／94 MB）', /0\.4\s*%/.test(noTok) && /94(\.\d)? MB/.test(noTok), noTok);

    // ── W warnings 是口徑說明，不是錯誤 ──
    const warn = await page.evaluate(() => {
      const el = document.getElementById('resource-warnings');
      return el && {text: el.textContent, title: el.getAttribute('title') || ''};
    });
    check('W1 warnings 放得下（註腳或 tooltip），且兩條都在',
      warn && /共用頁|共享頁|重複/.test(warn.text + warn.title) && /瞬時|點估計|估計/.test(warn.text + warn.title), warn);
    check('W1 不畫成錯誤（沒有「失敗」「錯誤」字樣）', warn && !/失敗|錯誤/.test(warn.text + warn.title), warn);

    // ── L 不外洩（後端已有 leaks()，這是前端這一道）──
    const leak = await page.evaluate(() => {
      const el = document.getElementById('resource-status');
      return {html: el.innerHTML, text: el.textContent};
    });
    const probes = [['PID', /55731/], ['完整 UUID', /3f2a91c4-7d66-4b0e-9d1a-2c8e5f40ab77/],
      ['cwd', /worktrees\/panel-resource-ui|\/Users\/lileon/], ['socket 路徑', /\.sock/],
      ['transcript 路徑', /\.jsonl/], ['指令參數', /--resume|--print/]];
    for (const [label, re] of probes)
      check('L1 DOM 裡沒有' + label, !re.test(leak.html), (leak.html.match(re) || [''])[0]);
    check('L1 id 只到 8 碼（板上那一種）', /aaaa0001/.test(leak.text), '');
    check('L2 id 不是 8 碼的不畫，但說少畫了幾支（不靜靜吞掉）',
      /有 1 筆的 id 不是 8 碼/.test(leak.text), leak.text.slice(-200));

    // ── X 不可信字串當文字（reason 是封閉集合，但前端不假設它乾淨）──
    const xss = await page.evaluate(() => ({pwned: window.__pwned,
      imgs: document.querySelectorAll('#resource-status img').length}));
    check('X1 reason 塞 HTML 不會變成元素', xss.pwned === undefined && xss.imgs === 0, xss);
    check('X1 塞 HTML 的那支照樣看得到原字串', /img src=x/.test(await rowText(page, 'eeee0005')));
    /* 截的是**那顆 popover**，不是 `#resource-status`。抽屜的內容是絕對定位、
       跑在 details 的框外面，截 details 只會得到一張「系統負載 0.33×」的摘要——
       2026-09-17 第一版就是那樣，兩張圖都只有 4 KB 的標題列，等於沒有截。 */
    await page.locator('#resource-status .status-popover').screenshot({path: path.join(shots, 'resource-ui-sessions.png')})
      .catch(() => page.screenshot({path: path.join(shots, 'resource-ui-sessions.png')}));

    // ── P（續）sampled_at 沒變不重畫；關起來就停 ──
    const before = counter.n, renders = await page.evaluate(() => window.__resRenders);
    await page.waitForTimeout(6000);
    const after = await page.evaluate(() => window.__resRenders);
    check('P2 抽屜開著會續輪詢（5 秒一次）', counter.n > before, {before, now: counter.n});
    check('P2 sampled_at 沒變就不重畫', after === renders, {renders, after});
    RES = sample('2026-09-17T10:00:05+08:00');
    const redrew = await eventually(page, r => window.__resRenders > r, renders, 8000);
    check('P3 sampled_at 變了就重畫', redrew, {renders});
    await page.click('#resource-status > summary');
    await page.waitForTimeout(300);
    const closed = counter.n, ticks = await page.evaluate(() => window.__resTicks);
    await page.waitForTimeout(6500);
    check('P4 關起來之後不再輪詢', counter.n === closed, {closed, now: counter.n});
    /* 並且**連 timer 都收掉**。§6 要省的是那一次 ps，不是一次 fetch——
       只驗「沒有 fetch」的話，「忘了 clearInterval」會被 resTick 的守門遮住：
       畫面完全正常，timer 卻永遠在跳（2026-09-17 的突變測試就是這樣漏掉的）。 */
    check('P4 關起來之後 resTick 連叫都不再被叫（interval 收掉了）',
      (await page.evaluate(() => window.__resTicks)) === ticks,
      {ticks, now: await page.evaluate(() => window.__resTicks)});

    /* ── F 只剩歷史用量的那一群收起來 ──
       真實取樣（2026-09-17）是 174 支裡只有 12 支還在跑。162 支全部攤開會把
       「誰在吃資源」埋掉，所以超過 3 支就收進一顆 <details>——但**仍然畫進 DOM**。 */
    const many = sample('2026-09-17T10:30:00+08:00');
    for (let i = 0; i < 5; i++)
      many.sessions.push({id: 'f' + i + 'aaaaaa', available: false,
        reason: 'session process is not running', tokens: {available: false, reason: 'transcript not found'}});
    const fold = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const fErrors = [], fCounter = {n: 0};
    fold.on('pageerror', e => fErrors.push(e.message));
    await routes(fold, fCounter, () => many);
    await fold.goto(origin + '/');
    await fold.waitForFunction(() => window.__last);
    await open(fold);
    await eventually(fold, () => window.__resRenders >= 1);
    const foldInfo = await fold.evaluate(() => {
      const d = document.querySelector('.res-fold');
      return {has: !!d, open: !!(d && d.open), summary: d && d.querySelector('summary').textContent,
              inside: d ? d.querySelectorAll('[data-res-id]').length : 0,
              total: document.querySelectorAll('[data-res-id]').length};
    });
    check('F1 超過 3 支資源讀不到就收起來，且預設收著', foldInfo.has && !foldInfo.open, foldInfo);
    check('F1 收起來的那顆寫出有幾支（7 支）', /另有 7 支/.test(foldInfo.summary || ''), foldInfo);
    check('F1 收起來的列仍在 DOM（不是被丟掉）', foldInfo.inside === 7 && foldInfo.total === 10, foldInfo);
    check('F2 還在跑的三支沒有被收起來',
      (await fold.evaluate(() => [...document.querySelectorAll('.res-list > [data-res-id]')].map(n => n.dataset.resId))).length === 3);
    /* F3：人點開它之後**重畫不能把它關回去**。
       真實取樣的 sampled_at 每 4 秒就換一份，所以這不是邊角情況——不記狀態的話
       人每次點開、幾秒後都會自己關上。 */
    const fBefore = await fold.evaluate(() => window.__resRenders);
    await fold.click('.res-fold > summary');
    await fold.waitForTimeout(150);
    check('F3 點開之後不會多打一次 /api/resources（toggle 不冒泡到抽屜）',
      (await fold.evaluate(() => window.__resRenders)) === fBefore, {fBefore});
    many.sampled_at = '2026-09-17T10:30:05+08:00';
    const redrawn = await eventually(fold, r => window.__resRenders > r, fBefore, 9000);
    check('F3 重畫之後那顆仍然開著',
      redrawn && await fold.evaluate(() => !!document.querySelector('.res-fold').open), {redrawn});
    await fold.close();

    /* ── R 遠端層（ADR-0013）：sessions 空的，要把 sessions_reason 講出來 ──
       不改 LAYER——這個退化是**後端回應**帶來的（panel_resources.py 看對方 IP），
       所以餵非 loopback 的那份回應本身才是真的測法。 */
    const remote = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const rErrors = [], rCounter = {n: 0};
    remote.on('pageerror', e => rErrors.push(e.message));
    await routes(remote, rCounter, () => remoteSample);
    await remote.goto(origin + '/');
    await remote.waitForFunction(() => window.__last && window.__last.cats.length === 4);
    await open(remote);
    await eventually(remote, () => window.__resRenders >= 1);
    const rText = await remote.evaluate(() => {
      const el = document.getElementById('resource-session-list');
      return el && el.textContent.replace(/\s+/g, ' ').trim();
    });
    check('R1 遠端層不是空白', !!rText && rText.length > 0, rText);
    check('R1 把 sessions_reason 講出來（只在本機看得到）',
      /只在本機|local-only/.test(rText) && !/^\s*$/.test(rText), rText);
    check('R1 遠端層不畫成 0／沒有資料', !/\b0\b/.test(rText) && !/沒有資料/.test(rText), rText);
    check('R1 遠端層一列 session 都沒有',
      (await remote.evaluate(() => document.querySelectorAll('[data-res-id]').length)) === 0);
    check('R2 遠端層仍畫得出系統負載',
      (await remote.evaluate(() => document.getElementById('cap-load').textContent)) === '0.33×');
    await remote.locator('#resource-status .status-popover').screenshot({path: path.join(shots, 'resource-ui-remote.png')})
      .catch(() => remote.screenshot({path: path.join(shots, 'resource-ui-remote.png')}));

    check('E 沒有 JS 錯誤', errors.length === 0 && rErrors.length === 0, errors.concat(rErrors));
  } catch (e) {
    check('例外 ' + (e.message || e).split('\n')[0], false);
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
  const bad = results.filter(r => !r.ok);
  console.log((bad.length ? 'FAILED ' : 'ALL PASS ') + (results.length - bad.length) + '/' + results.length);
  assert.ok(results.length > 0);
  process.exitCode = bad.length ? 1 : 0;
})().catch(e => { console.error(e); process.exitCode = 1; });
