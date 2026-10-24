/* auto 權限模式的提醒（DESIGN-stage-dag §5.1 第 6 項；panel_automode.py 算、panel.html renderAutomode() 畫）。
 *
 * 跑法：node tests/automode-banner-browser.cjs
 *
 * A1 warn 時頂端有一條 role=alert 的提醒，文字是後端給的 message，三條理由在 title。
 * A2 message 當文字畫（不拼 HTML）。
 * A3 對照組：warn=false（全補好或 acceptEdits）時提醒消失。
 * A4 讀不到權限模式時照樣提醒，並帶出錯誤。
 * A6 版面：提醒多佔一列，header、狀態列、工作區依序往下（不重疊）。
 *
 * 隔離同 state-meta-browser.cjs：/api/state、/api/orch/primary 用假資料；登記檔、便條、追蹤、jobs 指到暫存；PANEL_TERMINAL=0。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || path.join(os.homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'automode-banner-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, 'dddd0004  # orchestrator\n');
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\necho "[]"\n', {mode: 0o755});
let PORT = '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const permission = {mode: 'auto', warn: true, message: 'auto 模式開著，gh api 還能繞過禁止 merge ' + XSS, error: '',
  gaps: [{item: 1, why: 'worker 允許 Bash(python3:*)'}, {item: 2, why: '使用者層 allow 有 Bash(gh api *)'},
         {item: 3, why: 'worker deny 沒有擋 gh api'}]};
const state = {at: 'UI test fixture', capacity: {busy: 0, load: 0.1, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '', cats: [],
  instance: {name: 'work', filtering: true, error: '', permission}};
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
    await page.waitForFunction(() => window.__last, null, {timeout: 10000});
    const banner = () => page.evaluate(() => { const el = document.getElementById('automode-banner');
      const box = el.getBoundingClientRect();
      return {hidden: el.hidden, visible: box.height > 0, role: el.getAttribute('role'), text: el.textContent,
              title: el.title, html: el.innerHTML}; });
    const on = await banner();
    await page.screenshot({path: path.join(os.tmpdir(), 'automode-banner.png')});
    check('A1 warn：頂端有 role=alert 的提醒，文字是 message', on.visible && !on.hidden && on.role === 'alert'
          && /gh api 還能繞過禁止 merge/.test(on.text), on);
    check('A1 三條理由在 title', /第 1 項/.test(on.title) && /第 2 項/.test(on.title) && /第 3 項/.test(on.title), on.title);
    /* A6：提醒佔一列，工作區要拿到剩下的 1fr（沒有 :has 那條規則時，1fr 會落到狀態列、工作區被壓扁）。
       四種狀態 × 兩種寬度都量：預設、狀態列收合、展開、窄螢幕。 */
    const layoutIn = async (attrs, width) => {
      await page.setViewportSize({width, height: 1000});
      return page.evaluate(a => {
        const body = document.body, saved = {};
        for (const [k, v] of Object.entries(a)) { saved[k] = body.getAttribute(k); body.setAttribute(k, v); }
        const r = sel => { const el = document.querySelector(sel); return el ? el.getBoundingClientRect() : null; };
        const status = body.getAttribute('data-expanded') === 'true' ? null
          : (r('#status-strip').height ? r('#status-strip') : r('#status-compact'));
        const out = {banner: r('#automode-banner').bottom, top: r('header.topbar').top,
                     work: r('.work-layout'), ws: r('#workspace'), status, vh: window.innerHeight};
        for (const [k, v] of Object.entries(saved)) v === null ? body.removeAttribute(k) : body.setAttribute(k, v);
        return {gap: Math.abs(out.top - out.banner), workTop: out.work.top, workBottom: out.work.bottom,
                wsBottom: out.ws.bottom, headerBottom: r('header.topbar').bottom, statusBottom: out.status ? out.status.bottom : null,
                statusH: out.status ? out.status.height : 0, vh: out.vh};
      }, attrs);
    };
    for (const [name, attrs, width] of [['預設', {}, 1440], ['狀態列收合', {'data-status': 'closed'}, 1440],
                                         ['展開', {'data-expanded': 'true'}, 1440], ['900 寬', {}, 900]]){
      const l = await layoutIn(attrs, width);
      check('A6 版面（' + name + '）：header 接在提醒下面，狀態列保有原本高度、工作區接在下面不重疊',
            l.gap < 1 && Math.abs(l.workBottom - l.wsBottom) < 2 && l.workTop >= l.headerBottom - 0.5
            && (l.statusBottom === null || (l.statusH > 20 && l.statusH < 250 && l.workTop >= l.statusBottom - 0.5)), l);
    }
    await page.setViewportSize({width: 1440, height: 1000});
    check('A2 message 當文字畫：沒有真的 <img>，沒有執行',
          !/<img/i.test(on.html) && (await page.evaluate(() => window.__pwned)) === undefined, on.html);
    const off = await page.evaluate(() => { const s = JSON.parse(JSON.stringify(window.__last));
      s.instance.permission = {mode: 'auto', warn: false, message: '', gaps: [], error: ''}; render(s);
      return document.getElementById('automode-banner').getBoundingClientRect().height; });
    check('A3 對照組：warn=false 時提醒消失', off === 0, off);
    const err = await page.evaluate(() => { const s = JSON.parse(JSON.stringify(window.__last));
      s.instance.permission = {mode: null, warn: true, message: 'auto 模式開著', gaps: [], error: '讀不到權限模式（x）'};
      render(s); return document.getElementById('automode-banner').textContent; });
    check('A4 讀不到權限模式：照樣提醒並帶出錯誤', /讀不到權限模式/.test(err), err);
    const none = await page.evaluate(() => { const s = JSON.parse(JSON.stringify(window.__last));
      delete s.instance; render(s); return document.getElementById('automode-banner').hidden; });
    check('A5 舊後端沒有 instance.permission：不顯示、不丟例外', none === true, none);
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
