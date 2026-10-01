/* 「結案盤點」的瀏覽器測試（後端見 panel_close_sweep.py／panel_close_sweep_close.py）。
 *
 * 跑法：node tests/close-sweep-browser.cjs
 *       python3 tests/run-browser-engines.py -k close-sweep   # Chromium＋WebKit
 *
 * 自己起一份面板（系統給的空 port），並確認回應的真的是它（waitUp）。隔離：
 *   - /api/state、/api/orch/primary、/api/close-sweep 用假資料回應——不跑 git／gh、不讀真的 session
 *   - /api/close-sweep/close 攔下來記錄——**一筆都不寫進真的結案帳本**
 *   - PANEL_JOBS_DIR／PANEL_PROJECTS_DIR／PANEL_ORCH_REGISTRY／便條／追蹤 指到暫存目錄；PANEL_TERMINAL=0
 *
 * 輸出一條一行 `PASS <名稱>`／`FAIL <名稱>`。截圖寫到暫存目錄（不弄髒版控）。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'close-sweep-browser-'));
const shots = path.join(tmp, 'shots');
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, 'dddd0004  # orchestrator\n');
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\necho "[]"\n', {mode: 0o755});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const NONE = {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0};
const state = {at: 'UI test fixture', capacity: {busy: 1, load: 0.1, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [{id: 'aaaa0001', name: '交件的那支', group: 'delivered', pose: 'deliver', says: [], tokens: 1, note: '', detail: '',
          stale_h: 2, risk: null, proc: [], respawnable: false, waking: null, inbox: NONE,
          alive: {transcript_known: true, transcript_idle_s: 9999, likely_stopped: false, why: 'fixture'}}]};
// GET /api/orch/primary：這一支不需要 orchestrator，回「沒有可常駐的」
const orchData = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '',
  primary: null, label: '', state: '', why: '登記檔裡沒有可以常駐的 orchestrator',
  inbox: {known: false}};
const reason = (rule, label, ok, evidence) => ({rule, label, ok, evidence});
const sweepData = {at: '12:00:00', elapsed_s: 3.2, excluded: {closed: 5, orchestrator: 1}, errors: [], items: [
  {id: 'aaaa0001', name: '已合併的那支', state: 'done', verdict: 'suggest', summary: '結案盤點：PR #7 已合併；worktree 乾淨',
   reasons: [reason('delivery', '交付', true, '有交付（state=done）'), reason('landed', '落地', true, 'PR #7 已合併'),
             reason('activity', '活體', true, 'transcript 已 5.0 小時沒動')]},
  {id: 'bbbb0002', name: '讀不到的那支 ' + XSS, state: 'done', verdict: 'unknown', summary: '結案盤點：有交付',
   reasons: [reason('delivery', '交付', true, '有交付'), reason('landed', '落地', null, 'git cherry 讀不到：' + XSS)]},
  {id: 'cccc0003', name: '還領先的那支', state: 'done', verdict: 'hold', summary: '結案盤點：有交付',
   reasons: [reason('landed', '落地', false, '面板分支 x 領先 main 2，還沒合進去')]},
]};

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
    PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'), PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh')});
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
    const errors = [], posts = [], nativeDialogs = [];
    let sweepMode = 'ok', release = null;
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => { nativeDialogs.push(d.type()); d.dismiss(); });
    await page.route('**/api/state', r => r.fulfill({json: state}));
    await page.route('**/api/orch/primary', r => r.fulfill({json: orchData}));
    await page.route('**/api/close-sweep', async r => {
      if (sweepMode === 'slow') await new Promise(res => { release = res; });
      if (sweepMode === 'denied') return r.fulfill({status: 403, json: {error: 'local only', message: '只接受本機來源。'}});
      r.fulfill({json: sweepData});
    });
    await page.route('**/api/close-sweep/close', r => {
      const req = r.request();
      const body = JSON.parse(req.postData());
      posts.push({body, token: req.headers()['x-panel-token'] || ''});
      r.fulfill({json: {ok: false, closed: 1, message: '結案 1／2 支', results: [
        {id: body.items[0].id, ok: true, message: '已結案（復原：orch.sh --reopen ' + body.items[0].id + '）'},
        ...body.items.slice(1).map(i => ({id: i.id, ok: false, message: '拒絕：' + XSS}))]}});
    });
    await page.goto(origin + '/');
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 1);

    // ── L 開啟與載入中 ──
    check('L0 topbar 有「結案盤點」按鈕', await page.isVisible('#close-sweep-open'));
    sweepMode = 'slow';
    await page.click('#close-sweep-open');
    const loading = await eventually(page, () => { const d = document.getElementById('close-sweep-dialog');
      return d && d.open && /盤點中/.test(document.getElementById('cs-status').textContent); });
    check('L1 按下去開出頁內清單並顯示「盤點中」', loading);
    check('L1 載入中「結案勾選的」不能按', await page.isDisabled('#cs-go'));
    await page.screenshot({path: path.join(shots, 'close-sweep-loading.png')});
    sweepMode = 'ok'; release();
    check('L2 資料回來後畫出 3 列', await eventually(page, () => document.querySelectorAll('#cs-list .cs-row').length === 3));

    // ── R 列與依據 ──
    const rows = await page.evaluate(() => [...document.querySelectorAll('#cs-list .cs-row')].map(r => ({
      id: r.dataset.id, checked: r.querySelector('.cs-pick').checked,
      icons: [...r.querySelectorAll('.cs-reason')].map(li => li.textContent.slice(0, 1) + ':' + li.dataset.ok),
      why: r.querySelector('.cs-why').value})));
    const byId = Object.fromEntries(rows.map(r => [r.id, r]));
    check('R1 分組順序：建議結 → 無法判定 → 不建議', rows.map(r => r.id).join() === 'aaaa0001,bbbb0002,cccc0003', rows);
    check('R2 建議結的預設勾選，其他不勾', byId.aaaa0001.checked && !byId.bbbb0002.checked && !byId.cccc0003.checked, rows);
    check('R3 依據圖示 ✅/❔/⛔ 對應 ok true/null/false',
      byId.aaaa0001.icons.every(x => x === '✅:true') && byId.bbbb0002.icons.includes('❔:null') && byId.cccc0003.icons.includes('⛔:false'), rows);
    check('R4 理由自動帶入依據摘要', byId.aaaa0001.why === '結案盤點：PR #7 已合併；worktree 乾淨', byId.aaaa0001.why);
    check('R5 統計列寫出略過已結案與 orchestrator', /略過已結案 5、orchestrator 1/.test(await page.textContent('#cs-status')));
    const xss = await page.evaluate(() => ({pwned: window.__pwned, imgs: document.querySelectorAll('#close-sweep-dialog img').length}));
    check('X1 名稱／依據裡的 HTML 不會變成元素', xss.pwned === undefined && xss.imgs === 0, xss);
    await page.screenshot({path: path.join(shots, 'close-sweep-list.png')});

    // ── C 確認框：頁內、取消不送 ──
    check('C0 已勾 1 支', /已勾 1 支/.test(await page.textContent('#cs-summary')));
    await page.click('#cs-go');
    check('C1 跳出的是頁內確認框（#panel-confirm）', await eventually(page, () => { const d = document.getElementById('panel-confirm'); return d && d.open; }));
    check('C1 確認框列出要結的 id', /aaaa0001/.test(await page.textContent('#pc-body')));
    await page.click('#pc-cancel');
    await page.waitForTimeout(300);
    check('C2 取消不送 POST', posts.length === 0, posts);

    // ── S 編輯理由、多勾一支 hold、送出 ──
    await page.fill('#cs-list .cs-row[data-id="aaaa0001"] .cs-why', '人工改過的理由');
    await page.check('#cs-list .cs-row[data-id="cccc0003"] .cs-pick');
    await page.click('#cs-go');
    await eventually(page, () => document.getElementById('panel-confirm').open);
    check('S1 勾到非建議結的會在確認框警告', /1 支不是「建議結案」/.test(await page.textContent('#pc-body')));
    await page.screenshot({path: path.join(shots, 'close-sweep-confirm.png')});
    await page.click('#pc-go');
    check('S2 送出一次 POST', await eventually(page, () => /已結案/.test(document.querySelector('#cs-list .cs-row[data-id="aaaa0001"] .cs-result').textContent)) && posts.length === 1, posts);
    const sent = posts[0] && posts[0].body;
    check('S3 body 只有 items[{id, reason}]、帶編輯後的理由、只含勾選的',
      sent && Object.keys(sent).join() === 'items' && JSON.stringify(sent.items) ===
        JSON.stringify([{id: 'aaaa0001', reason: '人工改過的理由'}, {id: 'cccc0003', reason: '結案盤點：有交付'}]), sent);
    check('S3 帶 X-Panel-Token', posts[0] && posts[0].token.length > 0);
    const after = await page.evaluate(() => ({
      okText: document.querySelector('#cs-list .cs-row[data-id="aaaa0001"] .cs-result').textContent,
      okDisabled: document.querySelector('#cs-list .cs-row[data-id="aaaa0001"] .cs-pick').disabled,
      badText: document.querySelector('#cs-list .cs-row[data-id="cccc0003"] .cs-result').textContent,
      badClass: document.querySelector('#cs-list .cs-row[data-id="cccc0003"] .cs-result').className,
      imgs: document.querySelectorAll('#close-sweep-dialog img').length}));
    check('S4 成功列顯示復原指令並鎖住', /orch\.sh --reopen aaaa0001/.test(after.okText) && after.okDisabled, after);
    check('S4 被拒列顯示伺服器原話（當文字）', /⛔ 拒絕：<img/.test(after.badText) && /bad/.test(after.badClass) && after.imgs === 0, after);
    await page.screenshot({path: path.join(shots, 'close-sweep-result.png')});

    // ── E 失敗路徑 ──
    sweepMode = 'denied';
    await page.click('#cs-refresh');
    check('E1 盤點被拒時顯示 HTTP 狀態與原因', await eventually(page, () => /盤點失敗（HTTP 403）：只接受本機來源/.test(document.getElementById('cs-errors').textContent)));
    check('E1 沒有列可勾時「結案勾選的」不能按', await page.isDisabled('#cs-go'));
    await page.click('#cs-close');
    check('E2 關閉後對話框收起', !(await page.evaluate(() => document.getElementById('close-sweep-dialog').open)));

    check('N1 全程沒有瀏覽器原生 confirm/alert', nativeDialogs.length === 0, nativeDialogs);
    check('N2 沒有頁面例外', errors.length === 0, errors);
  } catch (e) {
    console.log('FAIL 例外：' + (e && e.stack || e));
    results.push({name: 'exception', ok: false});
  } finally {
    if (browser) await browser.close();
    server.child.kill();
    const failed = results.filter(r => !r.ok).length;
    console.log(`${results.length - failed}/${results.length} passed（截圖：${shots}）`);
    process.exit(failed ? 1 : 0);
  }
})();
