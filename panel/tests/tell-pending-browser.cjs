/* 「跟牠說話」的 pending 顯示與「看起來停了→叫醒並送出」的瀏覽器測試（後端見 panel_inbox.py）。
 *
 * 跑法：node tests/tell-pending-browser.cjs
 *
 * 自己起一份面板（系統給的空 port），並確認回應的真的是它（waitUp）。隔離：
 *   - /api/state、/api/orch 用可變的假資料回應——不依賴、也不動任何真的 session
 *   - /api/tell、/api/wake、/api/reply、/api/orch/tell 全部攔下來記錄——一個字都不寫進真的 inbox、不跑 dispatch.sh
 *   - PANEL_JOBS_DIR／PANEL_PROJECTS_DIR／PANEL_ORCH_REGISTRY／便條／追蹤 指到暫存目錄；PANEL_TERMINAL=0（不開 PTY）
 *
 * 輸出一條一行 `PASS <名稱>`／`FAIL <名稱>`，tests/tell_pending_mutants.py 照名稱前綴比對。
 * 截圖寫到 docs/shots/tell-pending-*.png。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const shots = path.join(ROOT, 'docs', 'shots');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tell-pending-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, 'dddd0004  # orchestrator\n');
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\necho "[]"\n', {mode: 0o755});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const NONE = {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0};
const box = (n, age) => ({known: true, pending: n, oldest_at: '2026-09-15T06:58:00+00:00', oldest_age_s: age,
  from_panel: n, from_orchestrator: 0});
const alive = (stopped, idle) => ({transcript_known: idle != null, transcript_idle_s: idle, likely_stopped: stopped, why: 'fixture'});
const cat = (id, name, group, pose, extra) => Object.assign(
  {id, name, group, pose, says: [], tokens: 1200, note: '', detail: '', stale_h: 2, risk: null,
   proc: [], respawnable: false, waking: null, inbox: NONE, alive: alive(false, 5)}, extra);
const state = {at: 'UI test fixture', capacity: {busy: 3, load: 0.4, awaiting: 1, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [
    cat('aaaa0001', '忙著的那支', 'working', 'typing'),
    cat('bbbb0002', '看起來停了 ' + XSS, 'working', 'typing', {inbox: box(2, 720), alive: alive(true, 900)}),
    cat('cccc0003', '有問題要問', 'waiting', 'hand', {inbox: box(1, 30), alive: alive(false, null)}),
    cat('ffff0006', '資料不足', 'working', 'typing', {inbox: box(1, 60), alive: alive(null, null)}),
    cat('eeee0005', 'XSS 數字欄', 'working', 'typing',
        {inbox: {known: true, pending: XSS, oldest_age_s: XSS}, alive: {likely_stopped: true, transcript_idle_s: XSS}}),
  ]};
/* GET /api/orch/primary 的假回應。2026-09-16 起後端只回「常駐誰」那一支
   （右欄頂部那塊 orchestrator 卡片已移除，見 ORCH-ENTRY.md）。
   這一支面板跑 PANEL_TERMINAL=0，所以右欄畫的是「跟 orchestrator 說話」那個框。 */
const orchData = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '',
  primary: 'dddd0004', label: 'orch', state: 'working', why: '', inbox: box(1, 120)};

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
    PANEL_ORCH_REGISTRY: registry, PANEL_JOBS_DIR: path.join(tmp, 'jobs'), PANEL_PROJECTS_DIR: path.join(tmp, 'projects'),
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

const setInbox = (id, value) => { state.cats.find(k => k.id === id).inbox = value; };
const visible = (page, sel) => page.evaluate(s => { const el = document.querySelector(s); return !!el && !el.hidden && el.getClientRects().length > 0; }, sel);
const openById = async (page, id) => {
  await page.evaluate(i => openDetail(window.__last.cats.find(k => k.id === i)), id);
  await page.waitForTimeout(250);
};

async function routes(page, calls){
  page.on('dialog', d => d.dismiss());
  await page.route('**/api/state', r => r.fulfill({json: state}));
  await page.route('**/api/orch/primary', r => r.fulfill({json: orchData}));
  await page.route('**/api/tell', r => {
    const body = JSON.parse(r.request().postData());
    calls.push(['tell', body]);
    setInbox(body.id, box(1, 5));                    // 模擬後端：寫進 inbox，下一輪看得到
    r.fulfill({json: {ok: true, message: '已投遞。它會在**結束目前這一輪**時收到（Stop hook 的觸發點）。'}});
  });
  await page.route('**/api/wake', r => { calls.push(['wake', JSON.parse(r.request().postData())]); r.fulfill({json: {ok: true, job: 'job-fixture'}}); });
  await page.route('**/api/reply*', r => r.fulfill({json: {state: 'done', rc: 0, secs: 15, text: 'fixture'}}));
  await page.route('**/api/orch/tell', r => {
    calls.push(['orch-tell', JSON.parse(r.request().postData())]);
    orchData.inbox = box(2, 5);                      // 模擬後端：寫進 inbox，下一輪看得到
    r.fulfill({json: {ok: true, message: '已投遞。'}});
  });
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
    const errors = [], calls = [];
    page.on('pageerror', e => errors.push(e.message));
    await routes(page, calls);
    await page.goto(origin + '/');
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 5);

    // ── C1 chip／任務列表的 📨N ──
    const chip = await page.evaluate(() => {
      const m = document.querySelector('[data-queue-id="cccc0003"] .inbox-mark');
      const row = document.querySelector('[data-work-id="bbbb0002"] .inbox-mark');
      return {text: m && m.textContent, title: m && m.title, chipTitle: (document.querySelector('[data-queue-id="cccc0003"]') || {}).title,
              row: row && row.textContent, control: document.querySelectorAll('[data-queue-id="aaaa0001"] .inbox-mark, [data-work-id="aaaa0001"] .inbox-mark').length};
    });
    check('C1 chip 有 📨1 且 title 寫「1 則訊息等牠讀」', chip.text === '📨1' && chip.title === '1 則訊息等牠讀' && /1 則訊息等牠讀/.test(chip.chipTitle), chip);
    check('C1 任務列表那一列有 📨2', chip.row === '📨2', chip);
    check('C1 對照組：沒有 pending 的沒有標記', chip.control === 0, chip);
    await page.locator('#queue').screenshot({path: path.join(shots, 'tell-pending-chip.png')}).catch(() => page.screenshot({path: path.join(shots, 'tell-pending-chip.png')}));

    // ── T 送出後 pending 接手、重畫不消失、歸零後消失 ──
    await openById(page, 'aaaa0001');
    check('T0 對照組：沒有 pending 時不顯示', !(await visible(page, '#d-pending')));
    await page.fill('#d-text', 'hello');
    await page.click('#d-send');
    const shown = await eventually(page, () => { const el = document.getElementById('d-pending'); return !el.hidden && /📨 1 則訊息等牠讀（已等 不到 1 分）/.test(el.textContent); });
    check('T1 送出後顯示「📨 1 則訊息等牠讀」', shown, await page.textContent('#d-pending'));
    check('T1 送出走 /api/tell 並帶輸入框內容', calls.some(c => c[0] === 'tell' && c[1].id === 'aaaa0001' && c[1].text === 'hello'), calls);
    check('T1 「已投遞」由 pending 接手（不重複）', !/已投遞/.test(await page.textContent('#d-progress')), await page.textContent('#d-progress'));
    await page.screenshot({path: path.join(shots, 'tell-pending-detail.png')});
    await page.evaluate(() => render(window.__last));
    await openById(page, 'aaaa0001');
    check('T2 重畫＋重開抽屜後 pending 仍在', await visible(page, '#d-pending'));
    await page.waitForTimeout(4500);
    check('T2 下一輪輪詢後 pending 仍在', await visible(page, '#d-pending'));
    setInbox('aaaa0001', NONE);
    const gone = await eventually(page, () => document.getElementById('d-pending').hidden);
    check('T3 pending 歸零（送達）後自動消失', gone);

    // ── S 看起來停了：本機層給按鈕 ──
    await openById(page, 'bbbb0002');
    check('S1 likely_stopped 顯示「看起來停下了（15 分鐘沒有動靜）」',
      await visible(page, '#d-stuck') && /牠看起來停下了（15 分鐘沒有動靜），訊息可能不會送達/.test(await page.textContent('#d-stuck-text')),
      await page.textContent('#d-stuck-text'));
    check('S1 本機層有「叫醒並送出」', await visible(page, '#d-stuck-wake'));
    check('S1 pending 同時顯示（已等 12 分）', /📨 2 則訊息等牠讀（已等 12 分）/.test(await page.textContent('#d-pending')));
    check('S1 提示舊訊息仍在 inbox', /舊訊息仍在 inbox，會在牠醒來後第一個回合結束時一起送達/.test(await page.textContent('#d-stuck-hint')));
    await page.fill('#d-text', '');
    await page.click('#d-stuck-wake');
    await page.waitForTimeout(200);
    check('S2 輸入框空的不送', !calls.some(c => c[0] === 'wake') && /先在上面的輸入框寫/.test(await page.textContent('#d-progress')));
    await page.fill('#d-text', 'wake up');
    await page.screenshot({path: path.join(shots, 'tell-pending-stuck.png')});
    await page.click('#d-stuck-wake');
    const woke = await eventually(page, () => /已接回/.test(document.getElementById('d-progress').textContent));
    const wake = calls.filter(c => c[0] === 'wake');
    check('S3 叫醒走 /api/wake 並帶輸入框目前的內容', woke && wake.length === 1 && wake[0][1].id === 'bbbb0002' && wake[0][1].text === 'wake up', calls);
    check('S3 叫醒不另外走 /api/tell', calls.filter(c => c[0] === 'tell').length === 1, calls);
    await openById(page, 'aaaa0001');
    check('S4 對照組：likely_stopped false 不顯示', !(await visible(page, '#d-stuck')));
    await openById(page, 'ffff0006');
    check('S4 對照組：likely_stopped null（資料不足）不顯示', !(await visible(page, '#d-stuck')));

    // ── X 不可信資料當文字 ──
    await openById(page, 'eeee0005');
    const xss = await page.evaluate(() => ({pwned: window.__pwned, imgs: document.querySelectorAll('#detail img, .qchip img, .inbox-mark img, #work-table-body img').length}));
    check('X1 XSS：數字欄塞 HTML 不會變成元素', xss.pwned === undefined && xss.imgs === 0, xss);

    /* ── O 沒有終端時的「跟 orchestrator 說話」（PANEL_TERMINAL=0）──
       這裡不是右欄頂部那塊卡片了（2026-09-16 移除）。有終端的時候整塊不畫，
       終端裡直接打字就是了；沒有終端時它是**唯一**寫得進 orchestrator inbox 的通道
       （`/api/tell` 對 orchestrator 的 id 是硬擋的，見 panel.py）。 */
    const orchShown = await eventually(page, () => /📨 1 則訊息等牠讀（已等 2 分）/.test((document.querySelector('#rt-orch-say .orch-inbox') || {}).textContent || ''));
    check('O1 orchestrator 說話框顯示 pending', orchShown);
    const orchButtons = await page.evaluate(() => [...document.querySelectorAll('#rt-orch-say button')].map(b => b.textContent));
    check('O2 orchestrator 沒有叫醒按鈕', orchButtons.length > 0 && !orchButtons.some(t => /叫醒|喚醒|wake/i.test(t)), orchButtons);
    check('O2 常駐那一支的名字與狀態畫得出來',
          /orch.*working/.test(await page.$eval('#rt-orch-say div', n => n.textContent)));
    await page.fill('#rt-orch-say textarea', 'hi orch');
    await page.click('#rt-orch-say button:has-text("送進它的 inbox")');
    const orchAfter = await eventually(page, () => /📨 2 則訊息等牠讀/.test((document.querySelector('#rt-orch-say .orch-inbox') || {}).textContent || ''));
    check('O3 orchestrator 送出後 pending 更新',
          orchAfter && calls.some(c => c[0] === 'orch-tell' && c[1].id === 'dddd0004'), calls);

    // ── R 遠端層：只顯示文字，不給按鈕 ──
    const remote = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const rErrors = [];
    remote.on('pageerror', e => rErrors.push(e.message));
    await routes(remote, calls);
    let rewritten = false;
    await remote.route(origin + '/', async route => {
      const original = await (await route.fetch()).text();
      const body = original.replace('const LAYER_RAW = "local";', 'const LAYER_RAW = "remote";');
      rewritten = body !== original;
      route.fulfill({body, contentType: 'text/html; charset=utf-8'});
    });
    await remote.goto(origin + '/');
    await remote.waitForFunction(() => window.__last && window.__last.cats.length === 5);
    await openById(remote, 'bbbb0002');
    check('R0 遠端層改寫生效', rewritten && await remote.evaluate(() => LAYER) === 'remote');
    check('R1 遠端層仍顯示「看起來停下了」', await visible(remote, '#d-stuck'));
    check('R1 遠端層沒有「叫醒並送出」', !(await visible(remote, '#d-stuck-wake')) && /只能在本機層/.test(await remote.textContent('#d-stuck-hint')));
    await remote.locator('#d-stuck').scrollIntoViewIfNeeded();
    await remote.screenshot({path: path.join(shots, 'tell-pending-remote.png')});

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
