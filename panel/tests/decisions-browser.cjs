/* 決策收件匣的瀏覽器測試（後端見 panel_decisions.py；決定見 docs/adr/0021）。
 *
 * 跑法：node tests/decisions-browser.cjs
 *       python3 tests/run-browser-engines.py -k decisions   # Chromium＋WebKit
 *
 * 自己起一份面板（系統給的空 port），並確認回應的真的是它（waitUp）。隔離：
 *   - 決策檔、jobs、登記檔、便條、追蹤全部指到暫存目錄；PANEL_TERMINAL=0
 *   - PATH 前面放一支假的 `claude`：`claude agents` 回「dddd0004 在工作」，所以現任 orchestrator 是它
 *   - /api/state、/api/orch/primary 用假資料；GET /api/decisions 與兩條 POST **不攔**——
 *     第一頁要測的就是真的接線：按「送出」之後，暫存 jobs 裡的 orchestrator inbox 真的多一個檔
 *   - 第二頁把 /api/decisions 換成偽造的惡意資料（伺服器那一關本來就擋掉的形狀），驗前端自己那一道
 *
 * 輸出一條一行 `PASS <名稱>`／`FAIL <名稱>`。每一條「被擋」都有負對照（同一個東西在沒擋的情況下真的會生效）。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'decisions-browser-'));
const shots = path.join(tmp, 'shots');
const notesPath = path.join(tmp, 'panel-notes.json');
const decisionsPath = path.join(tmp, 'panel-decisions.json');
const jobs = path.join(tmp, 'jobs');
const ORCH = 'dddd0004', WORKER = 'abcd1234';
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, ORCH + '  # orchestrator\n');
for (const sid of [ORCH, WORKER]) fs.mkdirSync(path.join(jobs, sid), {recursive: true});
const bin = path.join(tmp, 'bin');
fs.mkdirSync(bin);
fs.writeFileSync(path.join(bin, 'claude'),
  '#!/bin/bash\necho \'[{"id":"' + ORCH + '","kind":"background","state":"working"}]\'\n', {mode: 0o755});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const NONE = {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0};
const cat = (id, name) => ({id, name, group: 'working', pose: 'typing', says: [], tokens: 1, note: '', detail: '',
  stale_h: 0, risk: null, proc: [], respawnable: false, waking: null, inbox: NONE,
  alive: {transcript_known: true, transcript_idle_s: 5, likely_stopped: false, why: 'fixture'}});
const state = {at: 'UI test fixture', capacity: {busy: 1, load: 0.1, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [cat(WORKER, '同步回 develop 的那支')]};
const orchData = {path: '~/tmp/dispatch-orchestrators', error: '', agents_error: '', primary: null, current: ORCH,
  presence: 'alive', label: '', state: '', why: '', inbox: {known: false}};

function cli(args){
  return execFileSync('python3', [path.join(ROOT, 'panel_decisions.py'), ...args],
    {env: Object.assign({}, process.env, {PANEL_DECISIONS_PATH: decisionsPath, CLAUDE_JOB_DIR: ''}), encoding: 'utf8'}).trim();
}
// 三則：一般（帶 XSS 的各個欄位）、緊急（沒有選項）、orchestrator 自己的（沒有 session）
const idA = cli(['add', '--session', WORKER, '--title', '要不要同步 #7486？' + XSS, '--question',
  '## 背景' + XSS + '\n- main 有、develop 沒有 **重點**\n- [惡意](javascript:alert(1)) [正常](https://github.com/x/y/pull/7486)\n'
  + '<script>window.__pwned=2</script>\n```\ngit log ' + XSS + '\n```\n最後一行',
  '--option', 'yes=開同步 PR' + XSS, '--option', 'no=不用', '--recommend', 'yes', '--ref', '#7486' + XSS,
  '--context-link', 'https://github.com/x/y/pull/7486', '--context-link', '~/lab/notes.md']);
const idB = cli(['add', '--session', WORKER, '--title', '緊急：要不要停掉部署', '--question', '請直接寫你的決定', '--urgent']);
const idC = cli(['add', '--title', 'orchestrator 自己的問題', '--question', '要不要今天收工？', '--option', 'y=要', '--recommend', 'y']);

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
    PATH: bin + ':' + process.env.PATH,
    PANEL_NOTES_PATH: notesPath, PANEL_DECISIONS_PATH: decisionsPath, PANEL_TRACKING_DIR: path.join(tmp, 'tracking'),
    PANEL_CLAUDE_BIN: path.join(bin, 'claude'), PANEL_ORCH_REGISTRY: registry, PANEL_JOBS_DIR: jobs,
    PANEL_PROJECTS_DIR: path.join(tmp, 'projects'), PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh'), ORCH_MAIL_DIR: path.join(tmp, 'orch-mail')});   // 決策的 .md 連結會被放進指標倉：放暫存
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
const inbox = sid => { const d = path.join(jobs, sid, 'inbox'); return fs.existsSync(d) ? fs.readdirSync(d).sort() : []; };
const read = (sid, name) => fs.readFileSync(path.join(jobs, sid, 'inbox', name), 'utf8');

async function realBackend(browser){
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [], posts = [], nativeDialogs = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('dialog', d => { nativeDialogs.push(d.type()); d.dismiss(); });
  page.on('request', r => { if (r.method() === 'POST' && /\/api\/decisions\//.test(r.url()))
    posts.push({url: r.url(), body: JSON.parse(r.postData() || '{}'), token: r.headers()['x-panel-token'] || ''}); });
  await page.route('**/api/state', r => r.fulfill({json: state}));
  await page.route('**/api/orch/primary', r => r.fulfill({json: orchData}));
  await page.goto(origin + '/');
  await eventually(page, () => window.PanelDecisions && PanelDecisions.count() === 3);

  // ── N 入口 ──
  check('N1 頂列「決策」徽章＝未回覆 3、有緊急時變紅', await page.evaluate(() => {
    const el = document.getElementById('nav-decisions');
    return el.textContent === '3' && el.classList.contains('urgent'); }));
  check('N2 待處理橫條有「🗳 決策 3」與 chip', await page.evaluate(() =>
    document.getElementById('decision-count').textContent === '3'
    && document.querySelectorAll('#decision-list [data-dec-jump]').length === 3));
  check('N3 還沒切過去前，收件匣不佔舞台', await page.isHidden('#dec-view'));
  await page.click('[data-view-select="decisions"]');
  check('N4 切到「決策」：收件匣出現、舞台與任務列表收起、右欄與橫條還在', await page.evaluate(() => {
    const vis = s => { const e = document.querySelector(s); return !!e && getComputedStyle(e).display !== 'none'; };
    return vis('#dec-view') && !vis('.focus-view') && !vis('.list-view') && vis('#queue'); }));

  // ── L 列表 ──
  const order = await page.$$eval('#dec-list [data-dec-open]', els => els.map(e => e.dataset.decOpen));
  check('L1 未回覆在上、緊急排第一', order[0] === idB && order.length === 3, order);
  const itemA = await page.$eval('[data-dec-open="' + idA + '"]', e => e.textContent);
  check('L2 列表項有來源 session 名稱＋id、單號、一行摘要、等待時間',
    /同步回 develop 的那支（abcd1234）/.test(itemA) && /#7486/.test(itemA) && /背景/.test(itemA) && /等 剛剛/.test(itemA), itemA);
  check('L3 orchestrator 自己的問題標成「orchestrator 自己」',
    /orchestrator 自己/.test(await page.$eval('[data-dec-open="' + idC + '"]', e => e.textContent)));
  check('L4 緊急那則有「緊急」標籤', await page.$eval('[data-dec-open="' + idB + '"]', e => e.classList.contains('urgent')
    && /緊急/.test(e.textContent)));

  // ── R 展開 ──
  await page.click('[data-dec-open="' + idA + '"]');
  const read1 = await page.evaluate(() => {
    const r = document.getElementById('dec-read');
    return {h2: r.querySelector('h2').textContent, h3: !!r.querySelector('.dec-q h3'), bold: !!r.querySelector('.dec-q b'),
      pre: (r.querySelector('.dec-q pre') || {}).textContent || '',
      links: [...r.querySelectorAll('.dec-links a')].map(a => [a.getAttribute('href'), a.hasAttribute('data-external')]),
      code: [...r.querySelectorAll('.dec-links code')].map(c => c.textContent),
      qlinks: [...r.querySelectorAll('.dec-q a')].map(a => a.getAttribute('href')),
      opts: [...r.querySelectorAll('[data-dec-choice]')].map(b => [b.dataset.decChoice, !!b.querySelector('.dec-rec')]),
      also: !!document.getElementById('dec-also'), send: document.querySelector('[data-dec-send]').disabled};
  });
  check('R1 標題原樣顯示（含 < > 字元，不變成標籤）', read1.h2 === '要不要同步 #7486？' + XSS, read1.h2);
  check('R2 markdown：## 變標題、** 變粗體、``` 變 <pre>（內容仍是文字）',
    read1.h3 && read1.bold && read1.pre.includes('git log ' + XSS), read1);
  check('R3 問題裡的連結只有 https 那個變成 <a>，javascript: 沒有', JSON.stringify(read1.qlinks) === '["https://github.com/x/y/pull/7486"]', read1.qlinks);
  check('R4 相關連結：https 是 <a data-external>、路徑是 <code>',
    read1.links.length === 1 && read1.links[0][1] && read1.code[0] === '~/lab/notes.md', read1);
  check('R5 兩個選項、建議項有「orchestrator 建議」', JSON.stringify(read1.opts) === '[["yes",true],["no",false]]', read1.opts);
  check('R6 有來源 session 時才有「同時送給來源 session」', read1.also);
  check('R7 什麼都沒選、沒寫時「送出」不能按', read1.send);

  // ── F 表單 ──
  await page.click('[data-dec-choice="no"]');
  check('F1 點選項：aria-pressed、送出可按', await page.evaluate(() =>
    document.querySelector('[data-dec-choice="no"]').getAttribute('aria-pressed') === 'true'
    && !document.querySelector('[data-dec-send]').disabled));
  await page.click('[data-dec-choice="no"]');
  check('F2 再點一次取消選擇，送出又不能按', await page.evaluate(() =>
    document.querySelector('[data-dec-choice="no"]').getAttribute('aria-pressed') === 'false'
    && document.querySelector('[data-dec-send]').disabled));
  await page.fill('#dec-text', 'x'.repeat(4001));
  check('F3 超過 4000 bytes：計數變紅、送出不能按', await page.evaluate(() =>
    document.getElementById('dec-bytes').classList.contains('bad') && document.querySelector('[data-dec-send]').disabled));
  await page.fill('#dec-text', '先不要，等 #7490 ' + XSS);
  await page.click('[data-dec-choice="no"]');
  await page.focus('#dec-text');
  await page.evaluate(() => { PanelDecisions.reload(); PanelDecisions.names(window.__last || {cats: []}); });  // 輪詢＋每 4 秒的 state 重畫
  await page.waitForTimeout(300);
  check('F4 輪詢重畫後，打到一半的字、選擇、游標都還在', await page.evaluate(x =>
    document.getElementById('dec-text').value === x && document.activeElement.id === 'dec-text'
    && document.querySelector('[data-dec-choice="no"]').getAttribute('aria-pressed') === 'true', '先不要，等 #7490 ' + XSS));
  check('F5 「會送給」預設只寫 orchestrator', await page.evaluate(() =>
    /現任 orchestrator/.test(document.getElementById('dec-to').textContent)
    && !/來源 session/.test(document.getElementById('dec-to').textContent)));
  check('F6 送出前兩個 inbox 都是空的（負對照的起點）', inbox(ORCH).length === 0 && inbox(WORKER).length === 0);
  await page.click('[data-dec-send]');
  const answered = await eventually(page, id => { const d = document.querySelector('.dec-answer'); return !!d && /已投遞/.test(d.textContent); }, idA);
  check('F7 送出後畫面變「你的回覆」、顯示已投遞', answered);
  check('F8 POST 只有 choice／text／also_session，帶 token，沒有收件人欄位', posts.length === 1
    && posts[0].url.endsWith('/api/decisions/' + idA + '/answer') && posts[0].token.length > 0
    && JSON.stringify(Object.keys(posts[0].body).sort()) === '["also_session","choice","text"]'
    && posts[0].body.also_session === false, posts);
  const oBox = inbox(ORCH);
  check('F9 真的寫進（暫存的）orchestrator inbox，檔名帶決策 id、內容開頭是 [決策 id] 標題',
    oBox.length === 1 && oBox[0].endsWith('-dec-' + idA + '-int-panel.md')   // 決策回覆＝interrupt（§5.7）
    && read(ORCH, oBox[0]).startsWith('[決策 ' + idA + '] 要不要同步 #7486？'), oBox);
  check('F10 預設不送來源 session', inbox(WORKER).length === 0, inbox(WORKER));
  check('F11 列表這一則移到「已結束」、徽章變 2', await eventually(page, () =>
    document.getElementById('nav-decisions').textContent === '2'));

  // ── S 同時送來源 session（緊急、沒選項那一則：純文字回覆）──
  await page.click('[data-dec-open="' + idB + '"]');
  check('S0 沒有選項的那則只有文字框', await page.evaluate(() => !document.querySelector('[data-dec-choice]')));
  await page.fill('#dec-text', '停');
  await page.check('#dec-also');
  check('S1 勾選後「會送給」加上來源 session', await page.evaluate(() => /來源 session 同步回 develop 的那支/.test(document.getElementById('dec-to').textContent)));
  await page.click('[data-dec-send]');
  await eventually(page, () => !!document.querySelector('.dec-answer'));
  check('S2 orchestrator 與來源 session 各多一個檔', inbox(ORCH).length === 2 && inbox(WORKER).length === 1, [inbox(ORCH), inbox(WORKER)]);
  check('S3 orchestrator 自己的那則沒有「同時送給來源 session」', await (async () => {
    await page.click('[data-dec-open="' + idC + '"]');
    return page.evaluate(() => !document.getElementById('dec-also'));
  })());

  // ── W 撤回（頁內確認框，不是原生 confirm）──
  await page.click('[data-dec-open="' + idB + '"]');
  await page.click('[data-dec-withdraw]');
  check('W1 撤回先跳頁內確認框', await eventually(page, () => document.getElementById('panel-confirm')?.open));
  await page.click('#panel-confirm .pc-go');
  check('W2 撤回後顯示「已撤回」', await eventually(page, () => /已於 .* 撤回/.test(document.getElementById('dec-read').textContent)));
  check('W3 撤回通知送給 orchestrator 與（回覆時送過的）來源 session', inbox(ORCH).length === 3 && inbox(WORKER).length === 2
    && inbox(ORCH).some(n => n.endsWith('-dec-' + idB + '-wd-panel.md')), [inbox(ORCH), inbox(WORKER)]);
  check('W4 取消撤回什麼都不送', await (async () => {
    await page.click('[data-dec-open="' + idC + '"]');
    const before = posts.length;
    await page.click('[data-dec-withdraw]');
    await eventually(page, () => document.getElementById('panel-confirm')?.open);
    await page.keyboard.press('Escape');
    await page.waitForTimeout(300);
    return posts.length === before && inbox(ORCH).length === 3;
  })());

  // ── X 第一頁的 XSS ──
  check('X1 伺服器來的資料裡的 XSS 一個都沒執行', await page.evaluate(() => window.__pwned === undefined));
  check('X2 收件匣裡沒有任何 <img>／<script> 元素', await page.evaluate(() =>
    !document.querySelector('#dec-view img, #dec-view script, #queue img')));
  check('X3 沒有原生對話框、沒有頁面錯誤', nativeDialogs.length === 0 && errors.length === 0, {nativeDialogs, errors});
  await page.screenshot({path: path.join(shots, 'decisions.png')});
  // 負對照：同一個載荷**直接**插進 DOM 真的會執行——證明 X1 的 undefined 是擋住了，不是載荷本來就無效
  await page.evaluate(x => document.body.insertAdjacentHTML('beforeend', x), XSS);
  check('X4 負對照：同一載荷直接 innerHTML 會執行', await eventually(page, () => window.__pwned === 1, null, 3000));
  await page.close();
}

async function forgedData(browser){
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const evil = {id: 'aaaaaaaaaaaa', created_at: '2026-09-22T00:00:00+08:00', session: WORKER, ref: XSS,
    links: ['javascript:window.__pwned=3', 'https://ok.example/' + '"><img src=x onerror=window.__pwned=4>'],
    title: XSS, question: XSS + '\n[x](javascript:window.__pwned=5)', options: [{key: 'k', text: XSS}], recommend: 'k',
    urgency: 'urgent', status: 'open', answer: null, withdrawn_at: '', withdrawn_by: '', withdraw_reason: ''};
  const badId = Object.assign({}, evil, {id: '"><img src=x onerror=window.__pwned=6>'});
  await page.route('**/api/state', r => r.fulfill({json: state}));
  await page.route('**/api/orch/primary', r => r.fulfill({json: orchData}));
  await page.route('**/api/decisions', r => r.fulfill({json: {decisions: [evil, badId], error: XSS, path: '~/x'}}));
  await page.goto(origin + '/');
  await eventually(page, () => window.PanelDecisions && PanelDecisions.count() === 1);
  await page.click('[data-view-select="decisions"]');
  await page.click('[data-dec-open="aaaaaaaaaaaa"]');
  await page.waitForTimeout(500);
  const got = await page.evaluate(() => ({
    pwned: window.__pwned, imgs: document.querySelectorAll('#dec-view img').length,
    anchors: [...document.querySelectorAll('#dec-view a')].map(a => a.getAttribute('href')),
    items: document.querySelectorAll('#dec-list [data-dec-open]').length,
    err: (document.querySelector('#dec-list .dec-msg.bad') || {}).textContent || ''}));
  check('Y1 偽造資料（伺服器那一關本來會擋）也不執行、不長出 <img>', got.pwned === undefined && got.imgs === 0, got);
  check('Y2 javascript: 連結不變成 <a>；https 那個 href 仍是原字串（屬性沒被跳出）',
    got.anchors.length === 1 && got.anchors[0] === 'https://ok.example/"><img src=x onerror=window.__pwned=4>', got.anchors);
  check('Y3 id 不是 12 碼十六進位的那一筆直接不畫', got.items === 1, got.items);
  check('Y4 error 字串原樣當文字顯示', got.err === XSS, got.err);
  check('Y5 沒有頁面錯誤', errors.length === 0, errors);
  await page.close();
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
    await realBackend(browser);
    await forgedData(browser);
  } catch (e) {
    check('沒有例外', false, e.stack || String(e));
  } finally {
    if (browser) await browser.close();
    server.child.kill();
    const failed = results.filter(r => !r.ok).length;
    console.log(`${results.length - failed}/${results.length} passed（截圖：${shots}）`);
    process.exit(failed ? 1 : 0);
  }
})();
