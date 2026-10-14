/* 面板重啟後，舊分頁送出不再被「bad token」擋下（2026-10-14 Leon 在面板回覆決策時遇到）。
 *
 * 跑法：node tests/token-refresh-browser.cjs
 *       python3 tests/run-browser-engines.py -k token-refresh   # Chromium＋WebKit
 *
 * 重現真實情境：開頁面 → **在同一個 port 重啟面板**（TOKEN 換了）→ 在舊分頁回覆決策（草稿已打好）。
 * 期望：前端遇到 403 bad token 自動 GET /api/token 換新、重送一次 → 決策真的被回覆、orchestrator inbox 真的多一個檔。
 * 負對照：用舊 token 直接打同一條 API → 403 bad token（證明情境成立，不是剛好沒換 token）。
 * 另驗：HTML 帶 Cache-Control: no-store；/api/token 跨站請求被拒、同源才給。
 * 隔離：決策檔、jobs、登記檔、指標倉、匯流、追蹤全部在暫存目錄；假 `claude` 讓 dddd0004 成為現任 orchestrator。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'token-refresh-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const decisionsPath = path.join(tmp, 'd.json');
const jobs = path.join(tmp, 'jobs');
const ORCH = 'dddd0004';
fs.mkdirSync(path.join(jobs, ORCH), {recursive: true});
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, ORCH + '  # orchestrator\n');
const bin = path.join(tmp, 'bin');
fs.mkdirSync(bin);
fs.writeFileSync(path.join(bin, 'claude'),
  '#!/bin/bash\necho \'[{"id":"' + ORCH + '","kind":"background","state":"working"}]\'\n', {mode: 0o755});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const DID = execFileSync('python3', [path.join(ROOT, 'panel_decisions.py'), 'add', '--title', '重啟後還能回覆嗎',
  '--question', '測試用', '--option', 'y=可以', '--recommend', 'y'],
  {env: Object.assign({}, process.env, {PANEL_DECISIONS_PATH: decisionsPath, CLAUDE_JOB_DIR: ''}), encoding: 'utf8'}).trim();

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
    PATH: bin + ':' + process.env.PATH, PANEL_CLAUDE_BIN: path.join(bin, 'claude'),
    PANEL_NOTES_PATH: notesPath, PANEL_DECISIONS_PATH: decisionsPath, PANEL_TRACKING_DIR: path.join(tmp, 'tracking'),
    PANEL_ORCH_REGISTRY: registry, PANEL_JOBS_DIR: jobs, PANEL_VERIFY_DIR: path.join(tmp, 'verify'),
    PANEL_PROJECTS_DIR: path.join(tmp, 'projects'), PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh'), ORCH_MAIL_DIR: path.join(tmp, 'orch-mail'),
    EVENT_BUS_DB: path.join(tmp, 'event-bus.sqlite3')});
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
async function stopServer(server){
  if (server.child.exitCode !== null) return;
  const done = new Promise(r => server.child.once('exit', r));
  server.child.kill();
  await done;
}
const inbox = () => { const d = path.join(jobs, ORCH, 'inbox'); return fs.existsSync(d) ? fs.readdirSync(d) : []; };

async function run(browser, holder){
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/state', r => r.fulfill({json: {at: 'x', capacity: {}, groups: {counts: {}, hidden: [], missing: []},
    liveness_error: '', cats: []}}));
  const first = await page.goto(origin + '/?view=decisions');
  check('HTML 帶 Cache-Control: no-store（不讓瀏覽器拿舊 token 的頁面）', (first.headers()['cache-control'] || '').includes('no-store'),
    first.headers()['cache-control']);
  await page.waitForSelector('[data-dec-open="' + DID + '"]', {timeout: 9000});
  const oldToken = await page.evaluate(() => TOKEN);

  // 草稿先打好，再重啟（同一個 port、新 TOKEN）
  await page.click('[data-dec-open="' + DID + '"]');
  await page.click('[data-dec-choice="y"]');
  await page.fill('#dec-text', '重啟前打好的草稿');
  await stopServer(holder.server);
  holder.server = startServer();
  await waitUp(holder.server);

  const stale = await fetch(origin + '/api/decisions/' + DID + '/answer', {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Panel-Token': oldToken, 'Origin': origin},
    body: JSON.stringify({choice: 'y', text: 'x'})});
  check('負對照：舊 token 直接打 API → 403 bad token（情境成立）', stale.status === 403
    && (await stale.json()).error === 'bad token');

  const before = inbox().length;
  if (process.env.DEBUG_NET) page.on('response', r => { if (r.url().includes('/api/')) console.log('NET', r.request().method(), r.url().replace(origin, ''), r.status()); });
  await page.click('[data-dec-send]');
  const status = () => (JSON.parse(fs.readFileSync(decisionsPath, 'utf8')).decisions[DID] || {}).status;
  for (let i = 0; i < 60 && status() !== 'answered'; i++) await new Promise(r => setTimeout(r, 150));
  await page.waitForFunction(() => !/送出中/.test((document.getElementById('dec-msg') || {}).textContent || ''), null, {timeout: 9000})
    .catch(() => null);
  const msg = await page.textContent('#dec-msg').catch(() => '');
  check('舊分頁送出回覆：自動換 token、重送成功（畫面沒有 bad token）', status() === 'answered' && !/bad token|403/.test(msg), msg);
  const d = JSON.parse(fs.readFileSync(decisionsPath, 'utf8')).decisions[DID];
  check('決策真的被回覆（草稿內容在）', d.status === 'answered' && d.answer.text === '重啟前打好的草稿', d.status);
  check('orchestrator inbox 真的多一個檔', inbox().length === before + 1, inbox());
  check('頁面上的 token 換成新的', await page.evaluate(o => window.PanelToken.get() !== o, oldToken));

  // /api/token：跨站拒絕、同源才給
  const cross = await fetch(origin + '/api/token', {headers: {'Sec-Fetch-Site': 'cross-site'}});
  check('/api/token 跨站請求被拒（403）', cross.status === 403);
  const evilOrigin = await fetch(origin + '/api/token', {headers: {'Origin': 'https://evil.example'}});
  check('/api/token 別的 Origin 被拒（403）', evilOrigin.status === 403);
  // Node 的 fetch 會丟掉自訂 Host 標頭，所以用原始 http.request（模擬 DNS rebinding 的 Host）
  const badHost = await new Promise(resolve => {
    const req = require('node:http').request({host: '127.0.0.1', port: Number(PORT), path: '/api/token',
      headers: {Host: 'evil.example:' + PORT}}, r => { r.resume(); resolve(r.statusCode); });
    req.on('error', () => resolve(null));
    req.end();
  });
  check('/api/token 錯的 Host 被拒（403）', badHost === 403, badHost);
  const same = await fetch(origin + '/api/token');
  check('/api/token 本機同源給 token、no-store', same.ok && typeof (await same.json()).token === 'string'
    && (same.headers.get('cache-control') || '').includes('no-store'));

  // 其他 403 不重試：Origin 不對的 POST 照樣 403，而且只打一次
  let posts = 0;
  page.on('request', r => { if (r.url().endsWith('/api/note/delete') && r.method() === 'POST') posts++; });
  await page.route('**/api/note/delete', r => r.fulfill({status: 403, json: {error: 'bad origin'}}));
  const code = await page.evaluate(async () => (await fetch('/api/note/delete', {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN}, body: '{}'})).status);
  check('其他 403（bad origin）不換 token、不重試', code === 403 && posts === 1, {code, posts});

  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();
}

(async () => {
  if (!PORT) PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const holder = {server: startServer()};
  let browser;
  try {
    await waitUp(holder.server);
    // 寫法照其他測試：run-browser-engines.py 會把這一行改成 WebKit 版（拿掉 Chrome 路徑參數）。
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    await run(browser, holder);
  } catch (e) {
    check('測試本身跑完', false, String(e && e.stack || e));
  } finally {
    if (browser) await browser.close();
    await stopServer(holder.server).catch(() => null);
    fs.rmSync(tmp, {recursive: true, force: true});
  }
  const failed = results.filter(r => !r.ok).length;
  console.log('\n' + (results.length - failed) + '/' + results.length + ' 通過');
  process.exit(failed ? 1 : 0);
})();
