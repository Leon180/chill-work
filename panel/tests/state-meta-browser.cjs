/* 任務列表與待處理 chip 上那一句「在等什麼」（panel.html stateMeta）。
 *
 * 跑法：node tests/state-meta-browser.cjs
 *
 * 注意力研究 R4／綜合 X4：`detail` 是每支 worker 自己寫的一句摘要（「awaiting schema choice (A vs B)」），
 * 足以決定「這件事現在要不要處理」。但列表那一欄原本是 `says → note → detail`，而 waiting 與 delivered
 * 的 `note` 一律是**固定文字**（「有問題要問」「交件了，等你看…」），所以 `detail` 永遠被蓋掉，
 * 要知道 N 支在等什麼就得開關抽屜 N 次。2026-09-21 在本機面板實測：4 支 waiting 與 12 支 delivered 全部如此。
 *
 * 規則：`says`（最新的一句話）照舊優先；waiting／delivered 用 `detail` 取代固定文字的 `note`；
 * 其他群（stopped 等）的 `note` 帶有 detail 沒有的資訊，照舊。**不是新欄位**：`detail` 本來就在 /api/state 每一列裡。
 *
 * 隔離：/api/state、/api/orch/primary 用假資料；登記檔、便條、追蹤、jobs 指到暫存；PANEL_TERMINAL=0。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || path.join(os.homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'state-meta-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, 'dddd0004  # orchestrator\n');
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\necho "[]"\n', {mode: 0o755});
let PORT = '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const cat = (id, group, pose, note, detail, says) => ({id, name: 'task ' + id, group, pose, says: says || [],
  tokens: 1, note, detail, stale_h: 2, risk: null, proc: [], respawnable: false, waking: null});
const state = {at: 'UI test fixture', capacity: {busy: 1, load: 0.1, awaiting: 1, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [
    cat('aaaa0001', 'waiting', 'hand', '有問題要問', 'awaiting schema choice (A vs B) ' + XSS),
    cat('bbbb0002', 'delivered', 'deliver', '交件了，等你看。看完按「標記結案」牠就會走到已結案場景', 'report at X.md; 22/22 pass'),
    cat('cccc0003', 'stopped', 'sleep', '被 --wake 停下；desktop agent view 看不到', 'stopped'),
    cat('dddd0005', 'waiting', 'hand', '有問題要問', '', []),
    cat('eeee0006', 'waiting', 'hand', '有問題要問', 'old detail', ['剛剛說的一句話']),
    // 泡泡：內容沒變就不該被重建（panel-verify-gaps 找到的：每一輪輪詢都「啵」一下）
    cat('abcd0010', 'working', 'typing', '', '', ['固定不變的一句話']),
    // X5：交了 NEXT_ACTION.json 的，證據欄講出 check 的判定（只標不執行）
    Object.assign(cat('ffff0007', 'delivered', 'deliver', '交件了', 'ready one'),
      {next_action: {verdict: 'ready', actions: ['panel_merge_restart'], failed: [], unknown: []}}),
    Object.assign(cat('ffff0008', 'delivered', 'deliver', '交件了', 'blocked one'),
      {next_action: {verdict: 'blocked', actions: ['push'], failed: ['A1.verify', 'A1.clean_worktree'], unknown: []}}),
    Object.assign(cat('ffff0009', 'delivered', 'deliver', '交件了', 'unknown one'),
      {next_action: {verdict: 'unknown', actions: ['open_pr'], failed: [], unknown: ['A0.repo']}}),
    Object.assign(cat('ffff000a', 'delivered', 'deliver', '交件了', 'checking one'),
      {next_action: {verdict: 'checking'}}),
  ]};
const orchData = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '', primary: null,
  current: null, presence: '', label: '', state: '', why: '登記檔裡沒有可以常駐的 orchestrator', inbox: {known: false}};

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {
    PANEL_PORT: PORT, PANEL_HEADLESS: '1', PANEL_TERMINAL: '0', PANEL_ORCH_REGISTRY: registry,
    PANEL_NOTES_PATH: notesPath, PANEL_CLAUDE_BIN: fakeClaude, PANEL_TRACKING_DIR: path.join(tmp, 'tracking'),
    PANEL_JOBS_DIR: path.join(tmp, 'jobs'), PANEL_PROJECTS_DIR: path.join(tmp, 'projects'),
    PATH: tmp + path.delimiter + process.env.PATH});
  const child = spawn('python3', [path.join(ROOT, 'panel.py')], {env, stdio: ['ignore', 'pipe', 'pipe']});
  let log = '';
  child.stdout.on('data', d => { log += d; });
  child.stderr.on('data', d => { log += d; });
  return {child, log: () => log};
}
async function waitUp(server){
  for (let i = 0; i < 60; i++){
    if (server.child.exitCode !== null) throw new Error('面板起不來：\n' + server.log());
    try {
      const r = await fetch(origin + '/api/notes');
      if (r.ok && (await r.json()).path === notesPath) return;
    } catch (e) { /* 還沒起來 */ }
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('15 秒內沒等到「我們自己的」面板：\n' + server.log());
}

(async () => {
  PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  const results = [];
  const check = (name, cond, detail) => {
    results.push([!!cond, name, detail]);
    console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  [' + JSON.stringify(detail) + ']'));
  };
  try {
    await waitUp(server);
    browser = await chromium.launch({
      executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/api/state*', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(state)}));
    await page.route('**/api/orch/primary', r => r.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(orchData)}));
    await page.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.querySelectorAll('#work-table-body tr[data-row-id]').length >= 10, null, {timeout: 10000});
    const got = await page.evaluate(() => {
      const cell = id => { const tr = document.querySelector('#work-table-body tr[data-row-id="' + id + '"]');
        return tr ? tr.children[2].textContent : null; };
      const chip = id => { const b = document.querySelector('[data-queue-id="' + id + '"],[data-term-id="' + id + '"]');
        return b ? b.title : null; };
      return {a: cell('aaaa0001'), b: cell('bbbb0002'), c: cell('cccc0003'), d: cell('dddd0005'), e: cell('eeee0006'),
              chipA: chip('aaaa0001'), html: document.getElementById('work-table-body').innerHTML};
    });
    check('S1 waiting：列表那一欄是 worker 的 detail，不是固定的「有問題要問」',
          /awaiting schema choice \(A vs B\)/.test(got.a || '') && !/有問題要問/.test(got.a || ''), got);
    check('S1 waiting：待處理 chip 的 title 也是 detail', /awaiting schema choice/.test(got.chipA || ''), got.chipA);
    check('S2 delivered：列表那一欄是 detail，不是「交件了，等你看…」',
          /22\/22 pass/.test(got.b || '') && !/標記結案/.test(got.b || ''), got);
    check('S3 對照組：stopped 的 note 帶有 detail 沒有的資訊，照舊用 note', /被 --wake 停下/.test(got.c || ''), got);
    check('S4 detail 是空的就退回 note（不畫空白）', /有問題要問/.test(got.d || ''), got);
    check('S5 最新的一句話（says）照舊優先', /剛剛說的一句話/.test(got.e || ''), got);
    check('S6 detail 當文字畫：沒有真的 <img>，沒有執行',
          !/<img/i.test(got.html) && (await page.evaluate(() => window.__pwned)) === undefined, got.html.slice(0, 200));
    const ev = await page.evaluate(() => Object.fromEntries(['ffff0007', 'ffff0008', 'ffff0009', 'ffff000a', 'bbbb0002']
      .map(id => { const tr = document.querySelector('#work-table-body tr[data-row-id="' + id + '"]');
        const cell = tr ? tr.children[4].querySelector('.evidence') : null;
        return [id, cell ? {text: cell.textContent, risk: cell.classList.contains('risk')} : null]; })));
    check('N1 ready：證據欄講「下一步已驗」與動作名，不是警報樣式',
          /下一步已驗/.test(ev.ffff0007.text) && /panel_merge_restart/.test(ev.ffff0007.text) && !ev.ffff0007.risk, ev);
    check('N2 blocked：講出卡在哪幾條規則', /卡在/.test(ev.ffff0008.text) && /A1\.verify/.test(ev.ffff0008.text)
          && /A1\.clean_worktree/.test(ev.ffff0008.text), ev);
    check('N3 unknown 與 blocked 分開講（驗不動不是卡住）', /驗不動/.test(ev.ffff0009.text)
          && /A0\.repo/.test(ev.ffff0009.text) && !/卡在/.test(ev.ffff0009.text), ev);
    check('N4 還在驗（checking）與沒有 NEXT_ACTION 的：照舊顯示「尚待驗收」',
          ev.ffff000a.text === '尚待驗收' && ev.bbbb0002.text === '尚待驗收', ev);
    /* B：同一份資料重畫兩次（就是每一輪輪詢做的事），泡泡節點要是**同一個**、pop 動畫不重跑。
       對照組：內容真的變了就要換新的泡泡。 */
    await page.evaluate(() => { document.querySelector('[data-view-select="focus"]').click(); });
    // 泡泡平常是收著的（#cafe .bubble{display:none}），滑鼠停在貓上才看得到——閃動也只在那時候看得到
    await page.hover('#cats [data-id="abcd0010"]');
    const bub = await page.evaluate(async () => {
      const q = () => document.querySelector('#cats [data-id="abcd0010"] .bubble');
      for (let i = 0; i < 50 && !q(); i++) await new Promise(r => setTimeout(r, 100));
      const first = q();
      if (!first) return {found: false};
      first.__probe = 1;
      let pops = 0;
      document.addEventListener('animationstart', e => { if (e.target.classList.contains('bubble')) pops++; });
      await new Promise(r => setTimeout(r, 600));        // 停滑鼠那一下本來就會彈一次（display none→block），先讓它過去
      const hoverPops = pops;
      pops = 0;
      render(window.__last); render(window.__last);
      await new Promise(r => setTimeout(r, 400));
      const kept = q() && q().__probe === 1;
      const changed = JSON.parse(JSON.stringify(window.__last));
      changed.cats.find(c => c.id === 'abcd0010').says = ['換了一句新的'];
      render(changed);
      const replaced = q() && q().__probe !== 1 && /換了一句新的/.test(q().textContent);
      return {found: true, kept, pops, hoverPops, replaced};
    });
    check('B1 內容沒變：重畫兩次後泡泡還是同一個節點、pop 動畫沒有重跑', bub.found && bub.kept && bub.pops === 0, bub);
    check('B2 對照組：內容變了就換新的泡泡', bub.found && bub.replaced, bub);
    check('Z 沒有任何 JS 例外', errors.length === 0, errors);
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  assert.equal(ok, results.length, '有項目沒過');
})().catch(e => { console.error(e); process.exit(1); });
