/* 未結案清單（A-2）的瀏覽器測試。後端見 open_items.py、GET /api/open-items；前端 js/open-items.js。
 *
 * 跑法：node tests/open-items-browser.cjs
 *       python3 tests/run-browser-engines.py -k open-items   # Chromium＋WebKit
 *
 * 自己起一份面板（空 port、PANEL_TERMINAL=0、所有路徑指到暫存目錄）。/api/state 與 /api/open-items 用假資料，
 * 其中刻意放惡意字串與非 http(s) 連結，驗前端自己的那一道。
 * 每一條「被擋」都有負對照。輸出 `PASS <名稱>`／`FAIL <名稱>`。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'open-items-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const NONE = {known: true, pending: 0, oldest_at: null, oldest_age_s: null, from_panel: 0, from_orchestrator: 0};
const WORKER = 'abcd1234';
const cat = (id, name) => ({id, name, group: 'delivered', pose: 'sleep', says: [], tokens: 1, note: '', detail: '',
  stale_h: 3, risk: null, proc: [], respawnable: false, waking: null, inbox: NONE,
  alive: {transcript_known: true, transcript_idle_s: 5, likely_stopped: false, why: 'fixture'}});
const state = {at: 'UI test fixture', capacity: {busy: 0, load: 0.1, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '', cats: [cat(WORKER, '交件的那支')]};
const item = (o) => Object.assign({kind: 'session', ref: '', title: '', owner: 'you', next: '', since: 1, age_s: 60,
  severity: 'none', url: '', action: {}}, o);
const openItems = {at: 1, counts: {you: 3, ci: 1, worker: 1, external: 0}, gaps: ['PR review 狀態未接'],
  items: [
    item({kind: 'decision', ref: '0597f8f533ae', title: 'dev flag 怎麼開' + XSS, owner: 'you', next: '回覆決策',
      age_s: 22 * 86400, severity: 'red', action: {kind: 'decision', id: '0597f8f533ae'}, has_report: true}),
    item({kind: 'session', ref: WORKER, title: WORKER, owner: 'you', next: '驗收交件' + XSS, age_s: 3 * 3600,
      severity: 'orange', action: {kind: 'session', id: WORKER}}),
    item({kind: 'backlog', ref: 'hidden-delivered×32', title: '32 支交件超過 48h 未結案', owner: 'you',
      next: '跑結案盤點', age_s: 690 * 3600, severity: 'red', action: {kind: 'close-sweep'}}),
    item({kind: 'deploy', ref: 'dev:run 1', title: '部署 dev 失敗', owner: 'ci', next: '修好後重跑', severity: 'red',
      action: {kind: 'link', url: 'https://github.com/o/r/actions/runs/1'}}),
    item({kind: 'pr', ref: '#9', title: '#9 惡意連結', owner: 'worker', next: '修', severity: 'yellow',
      action: {kind: 'link', url: 'javascript:window.__pwned=2'}}),
  ]};

const results = [];
function check(name, ok, detail){
  results.push({name, ok: !!ok});
  console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok || detail == null ? '' : '  ← ' + JSON.stringify(detail)));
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
    PANEL_NOTES_PATH: notesPath, PANEL_DECISIONS_PATH: path.join(tmp, 'd.json'), PANEL_TRACKING_DIR: path.join(tmp, 'tracking'),
    PANEL_ORCH_REGISTRY: path.join(tmp, 'reg'), PANEL_JOBS_DIR: path.join(tmp, 'jobs'), PANEL_VERIFY_DIR: path.join(tmp, 'verify'),
    PANEL_PROJECTS_DIR: path.join(tmp, 'projects'), PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh'),
    ORCH_MAIL_DIR: path.join(tmp, 'orch-mail'), EVENT_BUS_DB: path.join(tmp, 'event-bus.sqlite3')});   // 寫入都在暫存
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
  throw new Error('15 秒內沒等到我們自己的面板：\n' + server.log());
}

async function run(browser){
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/state', r => r.fulfill({json: state}));
  await page.route('**/api/open-items', r => r.fulfill({json: openItems}));
  await page.goto(origin + '/');
  await page.waitForSelector('#oi-view tr.oi-row', {timeout: 9000});

  check('預設首頁是「未結案」', await page.evaluate(() => document.body.dataset.view) === 'open');
  check('nav 計數＝卡在你的件數', (await page.textContent('#nav-open')).trim() === '3');
  const sections = await page.$$eval('#oi-view tr.oi-sec td', tds => tds.map(t => t.textContent));
  check('分組順序：卡在你 → CI／部署 → worker', sections.length === 3 && sections[0].startsWith('卡在你')
    && sections[1].startsWith('CI') && sections[2].startsWith('worker'), sections);
  check('紅色列有 red class（停滯時間變色）', await page.$$eval('#oi-view tr.oi-row.red', rs => rs.length) === 3);
  check('停滯時間：22 天、3 時', (await page.textContent('#oi-view')).includes('22 天')
    && (await page.textContent('#oi-view')).includes('3 時'));
  check('「還沒接上」的缺口有寫出來', (await page.textContent('#oi-view')).includes('PR review 狀態未接'));

  // XSS：惡意字串當文字畫出來、沒執行；javascript: 連結不出現（負對照：https 連結有出現）
  check('惡意字串沒有執行', await page.evaluate(() => window.__pwned) === undefined);
  check('惡意字串以文字呈現', (await page.textContent('#oi-view')).includes('<img src=x'));
  const hrefs = await page.$$eval('#oi-view a', as => as.map(a => a.getAttribute('href')));
  check('javascript: 連結沒有變成 <a>', !hrefs.some(h => /^javascript:/i.test(h || '')), hrefs);
  check('負對照：https 連結有變成 <a data-external>', hrefs.includes('https://github.com/o/r/actions/runs/1')
    && await page.$('#oi-view a[data-external]') !== null, hrefs);

  // 只看卡在你
  await page.check('#oi-only');
  check('只看卡在你：只剩 3 列', await page.$$eval('#oi-view tr.oi-row', rs => rs.length) === 3);
  await page.uncheck('#oi-only');
  check('取消後回到 5 列（負對照）', await page.$$eval('#oi-view tr.oi-row', rs => rs.length) === 5);
  await page.check('#oi-report');
  check('只看有報告的決策：只剩 1 列、標「有報告」', await page.$$eval('#oi-view tr.oi-row', rs => rs.length) === 1
    && (await page.textContent('#oi-view tr.oi-row')).includes('有報告'));
  await page.uncheck('#oi-report');
  check('取消後回到 5 列（負對照）', await page.$$eval('#oi-view tr.oi-row', rs => rs.length) === 5);

  // 動作都是面板既有的：開抽屜、跳到決策、結案盤點
  await page.click('[data-oi-session="' + WORKER + '"]');
  check('「開啟」session → 詳情抽屜打開', await page.waitForSelector('#detail.on', {timeout: 5000}).then(() => true, () => false));
  await page.evaluate(() => { if (typeof closeDetail === 'function') closeDetail(); });
  await page.click('[data-oi-decision="0597f8f533ae"]');
  check('「回覆」decision → 切到決策檢視', await page.evaluate(() => document.body.dataset.view) === 'decisions');
  await page.click('[data-view-select="open"]');
  check('nav 切回「未結案」', await page.evaluate(() => document.body.dataset.view) === 'open');

  // 深連結 #session= 時不搶首頁（原本的行為：開工作空間＋抽屜）
  const deep = await browser.newPage({viewport: {width: 1440, height: 1000}});
  await deep.route('**/api/state', r => r.fulfill({json: state}));
  await deep.route('**/api/open-items', r => r.fulfill({json: openItems}));
  await deep.goto(origin + '/#session=' + WORKER);
  await deep.waitForSelector('#detail.on', {timeout: 9000}).catch(() => null);
  check('深連結 #session= 仍然落在原本的檢視', await deep.evaluate(() => document.body.dataset.view) !== 'open');
  await deep.close();

  // ?view= 指定檢視；不認得的值退回首頁（負對照）
  for (const [q, want] of [['?view=focus', 'focus'], ['?view=decisions', 'decisions'], ['?view=evil', 'open']]) {
    const p = await browser.newPage({viewport: {width: 1440, height: 1000}});
    await p.route('**/api/state', r => r.fulfill({json: state}));
    await p.route('**/api/open-items', r => r.fulfill({json: openItems}));
    await p.goto(origin + '/' + q);
    await p.waitForFunction(w => document.body.dataset.view === w, want, {timeout: 5000}).catch(() => null);
    check('?view 指定檢視：' + q + ' → ' + want, await p.evaluate(() => document.body.dataset.view) === want);
    await p.close();
  }

  await replyRow(browser, errors);
  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();
}

/* 「別人留言等你回」（事件匯流投影）：列出、開原單、按「已處理」→ 真的後端在暫存匯流寫一則 panel ack */
async function replyRow(browser, errors){
  const ENT = 'clickup:task/86zzdemo1';
  const reply = {at: 1, counts: {you: 1, ci: 0, worker: 0, external: 0, reports_pending: 0}, gaps: [], items: [
    {kind: 'reply', ref: 'CU-86zzdemo1', title: '新留言（Linus Yu）：第 4 點要確認' + XSS, owner: 'you', next: '回覆 Linus Yu（共 2 則）',
     since: 1, age_s: 3600, severity: 'orange', url: 'https://app.clickup.com/t/86zzdemo1',
     action: {kind: 'reply', url: 'https://app.clickup.com/t/86zzdemo1', entity: ENT, seq: 7}},
    {kind: 'reply', ref: 'CU-bad', title: '壞的 entity', owner: 'you', next: 'x', since: 1, age_s: 1, severity: 'none', url: '',
     action: {kind: 'reply', url: 'javascript:alert(1)', entity: '../etc', seq: 1}}]};
  const p = await browser.newPage({viewport: {width: 1440, height: 1000}});
  p.on('pageerror', e => errors.push(e.message));
  await p.route('**/api/state', r => r.fulfill({json: {at: 'x', capacity: {}, groups: {counts: {}, hidden: [], missing: []}, liveness_error: '', cats: []}}));
  let served = 0;
  await p.route('**/api/open-items', r => { served++; return r.fulfill({json: reply}); });
  await p.goto(origin + '/?view=open');
  await p.waitForSelector('[data-oi-ack]', {timeout: 9000}).catch(() => null);
  check('等你回：列出「回覆 Linus Yu」、開原單是外部連結', (await p.textContent('#oi-view')).includes('回覆 Linus Yu')
    && await p.$('a[data-external][href="https://app.clickup.com/t/86zzdemo1"]') !== null);
  check('負對照：entity／url 不合格的那列沒有按鈕、沒有 javascript: 連結',
    await p.$$eval('[data-oi-ack]', b => b.length) === 1 && await p.$('a[href^="javascript"]') === null);
  const before = served;
  await p.click('[data-oi-ack="' + ENT + '"]');
  await p.waitForTimeout(400);
  const tail = execFileSync('python3', [path.join(ROOT, '..', 'orchestrator', 'event_bus.py'), 'tail'],
    {env: Object.assign({}, process.env, {EVENT_BUS_DB: path.join(tmp, 'event-bus.sqlite3')}), encoding: 'utf8'});
  const acks = tail.trim().split('\n').filter(Boolean).map(l => JSON.parse(l));
  check('已處理 → 暫存匯流多一則 panel ack（entity、dedup 帶 seq）', acks.length === 1 && acks[0].kind === 'ack'
    && acks[0].entity === ENT && acks[0].dedup_key === 'panel:ack:' + ENT + ':7', acks);
  check('按完重新讀清單', served > before);
  await p.close();
}

(async () => {
  if (!PORT) PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser;
  try {
    await waitUp(server);
    // 寫法照其他測試：run-browser-engines.py 會把這一行改成 WebKit 版（拿掉 Chrome 路徑參數）。
    // 註解裡不能寫那個參數名：改寫器把任何殘留的同名字串都當成沒拿乾淨，整支拒絕執行。
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    await run(browser);
  } catch (e) {
    check('測試本身跑完', false, String(e && e.stack || e));
  } finally {
    if (browser) await browser.close();
    server.child.kill();
    fs.rmSync(tmp, {recursive: true, force: true});
  }
  const failed = results.filter(r => !r.ok).length;
  console.log('\n' + (results.length - failed) + '/' + results.length + ' 通過');
  process.exit(failed ? 1 : 0);
})();
