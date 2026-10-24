/* 註冊成 kind=interactive 的 orchestrator（桌面 app 的 session；2026-10-24，desktop 實例）：頂列講得出是誰、右欄不開終端。
 *
 * 跑法：node tests/orch-desktop-browser.cjs
 *
 * 釘住：
 *   D1 頂列畫出現任（桌面 session）的 id 與「工作中（桌面 app）」，點了會開 Claude app（data-act=app）；
 *      session 名稱是任意文字，只放在 title、DOM 裡不出現真的標籤
 *   D2 右欄沒有它的 orch 終端分頁、假 claude 從沒收到 attach（attach 接不上互動 session，還會另起複本）
 *   D3 /api/orch/tell 送得進 chill-inbox/<id>/，沒有在 jobs/ 底下建目錄
 *   D4 它的行程結束（sessions 登記還在、pid 已不在）→ 頂列不再說它活著
 *
 * 隔離同 orch-who-browser.cjs：暫存登記檔、jobs、chill-inbox、sessions、假 claude、/api/state 用 fixture。
 * 「活著的互動 session」用一支真的 sleep 行程當替身：面板用 pid＋啟動時間驗身分，不能假造。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || path.join(os.homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'orch-desktop-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
const jobsDir = path.join(tmp, 'jobs');
const chill = path.join(tmp, 'chill-inbox');
const sessions = path.join(tmp, 'sessions');
const registrations = path.join(tmp, 'orch-registrations.json');
const DESK = 'd00dfeed';
const HOST = 'local_f721c4ca-b27d-4517-8b52-e950c025ab55';
const XSS_NAME = '<img src=x onerror="window.__pwned=1">桌面 orchestrator';
let PORT = '', TERM_PORT = '', origin = '';

fs.writeFileSync(registry, 'aaaa0001  # 前一任（bg，已停）\n' + DESK + '  # desktop orchestrator\n');
fs.mkdirSync(path.join(jobsDir, 'aaaa0001'), {recursive: true});
fs.mkdirSync(path.join(chill, DESK), {recursive: true});
fs.mkdirSync(sessions, {recursive: true});
// 註冊紀錄（dispatch/orchestrators.py register 寫的形狀）：kind 決定面板怎麼對它
fs.writeFileSync(registrations, JSON.stringify({[DESK]: {id: DESK, kind: 'interactive', instance: 'work',
  host_session_id: HOST}}));
fs.writeFileSync(path.join(tmp, 'agents.json'), JSON.stringify([{id: 'aaaa0001', kind: 'background', state: 'stopped'}]));
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude,
  '#!/bin/bash\nprintf "%s " "$@" >> "$(dirname "$0")/claude-argv.log"\n'
  + 'if [ "$1" = "agents" ]; then cat "$(dirname "$0")/agents.json"; else echo "[]"; fi\n', {mode: 0o755});
const argvLog = () => {
  const p = path.join(tmp, 'claude-argv.log');
  return fs.existsSync(p) ? fs.readFileSync(p, 'utf8') : '';
};

const snapshot = {at: 'UI test fixture',
  capacity: {busy: 0, load: 0.2, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '', cats: []};

/* 互動 session 的替身：一支真的行程＋它的 sessions 登記（procStart 照 ps 以 UTC 讀到的啟動時間）。 */
function fakeSession(){
  const child = spawn('sleep', ['600'], {stdio: 'ignore'});
  const start = execFileSync('ps', ['-o', 'lstart=', '-p', String(child.pid)],
                             {env: Object.assign({}, process.env, {TZ: 'UTC0', LC_ALL: 'C'})}).toString().trim();
  fs.writeFileSync(path.join(sessions, child.pid + '.json'), JSON.stringify({
    pid: child.pid, sessionId: DESK + '-1111-2222-3333-444444444444', kind: 'interactive',
    entrypoint: 'claude-desktop', name: XSS_NAME, status: 'busy', hostSessionId: HOST, procStart: start}));
  return child;
}

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {
    PANEL_PORT: PORT, PANEL_HEADLESS: '1', PANEL_TERM_PORT: TERM_PORT,
    PANEL_ORCH_REGISTRY: registry, PANEL_NOTES_PATH: notesPath, PANEL_CLAUDE_BIN: fakeClaude,
    PANEL_TRACKING_DIR: path.join(tmp, 'tracking'), PANEL_JOBS_DIR: jobsDir, ORCH_JOBS_DIR: jobsDir,
    CHILL_INBOX_DIR: chill, PANEL_SESSIONS_DIR: sessions, ORCH_REGISTRATIONS_FILE: registrations,
    PATH: tmp + path.delimiter + process.env.PATH});
  delete env.PANEL_TERMINAL;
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
  TERM_PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const desk = fakeSession();
  const server = startServer();
  let browser = null;
  const results = [];
  const check = (name, cond, detail) => {
    results.push([!!cond, name, detail]);
    console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  [' + JSON.stringify(detail) + ']'));
  };
  const who = p => p.waitForFunction(() => {
    const n = document.getElementById('orch-who');
    return n && n.dataset.presence;
  }, null, {timeout: 9000}).then(() => true, () => false).then(ok => p.evaluate(ok => {
    const n = document.getElementById('orch-who');
    return {ready: ok, shown: !!n && !n.hidden && n.getClientRects().length > 0,
            text: n ? n.textContent : '', title: n ? n.title : '', html: n ? n.innerHTML : '',
            presence: n ? n.dataset.presence : '', act: n ? n.dataset.act : ''};
  }, ok));
  try {
    await waitUp(server);
    browser = await chromium.launch({
      executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => d.dismiss());
    await page.route('**/api/state*', route =>
      route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(snapshot)}));

    // ── D1 頂列 ──
    await page.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    const d1 = await who(page);
    check('D1 頂列畫出桌面 orchestrator 的 id 與「工作中（桌面 app）」',
          d1.shown && d1.text.includes(DESK) && /工作中（桌面 app）/.test(d1.text) && d1.presence === 'alive', d1);
    check('D1 點了開 Claude app（data-act=app），title 講清楚', d1.act === 'app' && /Claude app/.test(d1.title), d1);
    check('D1 session 名稱只當文字，DOM 裡沒有真的 <img>',
          d1.title.includes(XSS_NAME) && !/<img/i.test(d1.html) && (await page.evaluate(() => window.__pwned)) === undefined, d1);
    const primary = await page.evaluate(() => fetch('/api/orch/primary').then(r => r.json()));
    check('D1 /api/orch/primary：kind=interactive、primary=null、app_link 指向 hostSessionId',
          primary.kind === 'interactive' && primary.primary === null && primary.current === DESK
          && primary.app_link === 'claude://claude.ai/epitaxy/' + HOST, primary);

    // ── D2 右欄不開終端 ──
    await page.waitForTimeout(1500);
    const d2 = await page.evaluate(() =>
      [...document.querySelectorAll('#rt-frames iframe[data-rt-kind="orch"]')].map(f => f.src));
    check('D2 右欄沒有 orch 終端、假 claude 沒收到 attach', d2.length === 0 && !/\battach\b/.test(argvLog()),
          {d2, argv: argvLog().slice(0, 200)});

    // ── D3 說話：進 chill-inbox，不碰 jobs/ ──
    const tell = await page.evaluate(id => fetch('/api/orch/tell', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
      body: JSON.stringify({id, text: '先看 PR-B 的報告'})}).then(r => r.json()), DESK);
    const box = fs.readdirSync(path.join(chill, DESK)).filter(f => f.endsWith('.md'));
    check('D3 /api/orch/tell 寫進 chill-inbox/<id>/、jobs/ 底下沒有它',
          tell.ok === true && box.length === 1 && !fs.existsSync(path.join(jobsDir, DESK)), {tell, box});

    // ── D4 行程結束 ──
    desk.kill('SIGTERM');
    await new Promise(r => setTimeout(r, 300));
    await page.reload({waitUntil: 'domcontentloaded'});
    const d4 = await who(page);
    check('D4 互動 session 的行程結束 → 頂列不再說它活著', !(d4.text.includes(DESK) && d4.presence === 'alive'), d4);

    check('Z 沒有任何 JS 例外', errors.length === 0, errors);
  } finally {
    if (browser) await browser.close();
    try { desk.kill('SIGTERM'); } catch (e) { /* 已結束 */ }
    await new Promise(r => { if (server.child.exitCode !== null) return r(); server.child.once('exit', r);
                             server.child.kill('SIGTERM'); setTimeout(r, 5000); });
    fs.rmSync(tmp, {recursive: true, force: true, maxRetries: 5, retryDelay: 200});
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  assert.equal(ok, results.length, '有項目沒過');
})().catch(e => { console.error(e); process.exit(1); });
