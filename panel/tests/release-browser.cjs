/* 新版切換的瀏覽器測試（DESIGN-release-deploy §7；後端 panel_release.py、release/；前端 js/release.js、js/open-items.js）。
 *
 * 跑法：node tests/release-browser.cjs
 *       python3 tests/run-browser-engines.py -k release   # Chromium＋WebKit
 *
 * 全部在暫存目錄：CHILL_HOME、拋棄式 git repo（用真的 chill_release.py build 建兩版）、面板的所有路徑。
 * launchctl 與自我測試換成替身（不碰 launchd）。第二版的 commit 訊息刻意放惡意字串。
 * 驗：A-1 出現「新版可用」→「看變更」只出計畫（什麼都沒動）→「確認切換」→ 背景切換＋自我測試 → 連結換了。
 * 負對照：沒帶 token 的 POST 403；確認碼只能用一次；計畫階段連結不動。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const TOOL = path.join(path.dirname(ROOT), 'release', 'chill_release.py');
const tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'release-browser-')));
const chill = path.join(tmp, '.chill-work');
const repo = path.join(tmp, 'repo');
const notesPath = path.join(tmp, 'panel-notes.json');
const stubLog = path.join(tmp, 'stub.log');
const XSS = '<img src=x onerror="window.__pwned=1">';
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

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
const toolEnv = () => Object.assign({}, process.env, {CHILL_HOME: chill, CHILL_SELFTEST: path.join(tmp, 'selftest.py'),
  CHILL_LAUNCHCTL: path.join(tmp, 'launchctl'), STUB_LOG: stubLog});
function git(...args){
  execFileSync('git', ['-C', repo, ...args], {env: Object.assign({}, process.env, {GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@x',
    GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@x'}), stdio: 'pipe'});
}
function tool(...args){ return execFileSync('python3', [TOOL, ...args], {env: toolEnv(), encoding: 'utf8'}); }
function link(name){ try { return path.basename(fs.readlinkSync(path.join(chill, name))); } catch (e) { return ''; } }

function setup(){
  fs.writeFileSync(path.join(tmp, 'selftest.py'), 'import os, sys\nopen(os.environ["STUB_LOG"], "a").write("selftest\\n")\n');
  fs.writeFileSync(path.join(tmp, 'launchctl'), '#!/bin/bash\necho "launchctl $*" >> "$STUB_LOG"\n', {mode: 0o755});
  fs.mkdirSync(path.join(repo, 'panel', 'js'), {recursive: true});
  fs.mkdirSync(path.join(repo, 'dispatch'), {recursive: true});
  git('init', '-q', '-b', 'main');
  fs.writeFileSync(path.join(repo, 'dispatch', 'x.py'), 'X = 1\n');
  fs.writeFileSync(path.join(repo, 'panel', 'js', 'a.js'), 'var a = 1;\n');
  git('add', '-A'); git('commit', '-q', '-m', 'first');
  const v1 = tool('build', 'HEAD', '--repo', repo, '--version', '0.1.0').split(/\s/)[0];
  tool('switch', v1, '--target', 'all');
  fs.writeFileSync(path.join(repo, 'panel', 'js', 'a.js'), 'var a = 2;\n');
  git('add', '-A'); git('commit', '-q', '-m', 'ui tweak ' + XSS);
  const v2 = tool('build', 'HEAD', '--repo', repo, '--version', '0.2.0').split(/\s/)[0];
  return {v1, v2};
}

function startServer(){
  const env = Object.assign(toolEnv(), {PANEL_PORT: PORT, PANEL_HEADLESS: '1', PANEL_TERMINAL: '0', PANEL_ORCH_INSTANCE: 'work',
    PANEL_NOTES_PATH: notesPath, PANEL_DECISIONS_PATH: path.join(tmp, 'd.json'), PANEL_TRACKING_DIR: path.join(tmp, 'tracking'),
    PANEL_ORCH_REGISTRY: path.join(tmp, 'reg'), PANEL_JOBS_DIR: path.join(tmp, 'jobs'), PANEL_VERIFY_DIR: path.join(tmp, 'verify'),
    PANEL_PROJECTS_DIR: path.join(tmp, 'projects'), PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh'), PANEL_USER_DIR: path.join(tmp, 'user'),
    ORCH_MAIL_DIR: path.join(tmp, 'orch-mail'), EVENT_BUS_DB: path.join(tmp, 'event-bus.sqlite3')});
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

async function run(browser, v1, v2){
  const ver = await (await fetch(origin + '/api/version')).json();
  check('GET /api/version：checkout 模式回 git sha', ver.in_release === false && /^[0-9a-f]{40}$/.test(ver.sha), ver);
  const rels = await (await fetch(origin + '/api/releases')).json();
  check('GET /api/releases：兩版、current-work 指 v1', rels.releases.length === 2 && rels.links['current-work'] === v1, rels.links);
  const noTok = await fetch(origin + '/api/releases/switch', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({release: v2, target: 'work'})});
  check('沒帶 X-Panel-Token 的 POST 被拒（403）', noTok.status === 403);

  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(origin + '/');
  await page.waitForSelector('[data-oi-release="' + v2 + '"]', {timeout: 15000}).catch(() => null);
  check('A-1 有「新版可用」一列、按鈕帶 v2', await page.$('[data-oi-release="' + v2 + '"][data-oi-target="work"]') !== null);
  check('那一列寫出「只動面板畫面」', (await page.textContent('#oi-view')).includes('只動面板畫面'));

  await page.click('[data-oi-release="' + v2 + '"]');
  await page.waitForSelector('#rel-dlg[open]', {timeout: 5000}).catch(() => null);
  const dlg = await page.textContent('#rel-dlg').catch(() => '');
  check('計畫：current-work 與 current 都從 v1 → v2', dlg.includes('current-work：' + v1 + ' → ' + v2) && dlg.includes('current：' + v1 + ' → ' + v2), dlg);
  check('計畫：commit 訊息以文字呈現、沒有執行', dlg.includes('<img src=x') && await page.evaluate(() => window.__pwned) === undefined);
  check('計畫階段什麼都沒動（負對照）', link('current-work') === v1 && link('current') === v1);

  await page.click('#rel-confirm');
  await page.waitForFunction(() => /自我測試通過/.test((document.querySelector('#rel-dlg .rel-msg:last-of-type') || {}).textContent || '')
    || /自我測試通過/.test(document.querySelector('#rel-dlg').textContent), null, {timeout: 30000}).catch(() => null);
  check('確認後：背景切換完成、自我測試通過', (await page.textContent('#rel-dlg')).includes('自我測試通過'), await page.textContent('#rel-dlg'));
  check('連結真的換了：current-work、current → v2；current-personal 不動', link('current-work') === v2 && link('current') === v2
    && link('current-personal') === v1, [link('current-work'), link('current'), link('current-personal')]);
  const stub = fs.existsSync(stubLog) ? fs.readFileSync(stubLog, 'utf8') : '';
  check('自我測試有跑（替身記錄）', (stub.match(/selftest/g) || []).length >= 2, stub);

  // 確認碼只能用一次：拿一張新的計畫確認碼，連用兩次——第一次撞到 60 秒限流（429，碼已用掉），第二次 409
  const codes = await page.evaluate(async (v2) => {
    const post = b => fetch('/api/releases/switch', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN}, body: JSON.stringify(b)});
    const plan = await (await post({release: v2, target: 'personal'})).json();
    const first = (await post({release: v2, target: 'personal', confirm_token: plan.confirm_token})).status;
    const second = (await post({release: v2, target: 'personal', confirm_token: plan.confirm_token})).status;
    return [first, second];
  }, v2);
  check('限流（60 秒內第二次切換 → 429）且確認碼只能用一次（→ 409）', codes[0] === 429 && codes[1] === 409, codes);
  check('personal 沒有被偷切（限流擋下）', link('current-personal') === v1);
  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();
}

(async () => {
  let server, browser;
  try {
    const {v1, v2} = setup();
    PORT = PORT || await freePort();
    origin = 'http://127.0.0.1:' + PORT;
    server = startServer();
    await waitUp(server);
    // run-browser-engines.py 會把這一行改成 WebKit 版（拿掉 Chrome 路徑參數）
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    await run(browser, v1, v2);
  } catch (e) {
    check('測試本身跑完（沒有例外）', false, String(e && e.stack || e));
  } finally {
    if (browser) await browser.close();
    if (server) server.child.kill();
  }
  const failed = results.filter(r => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} 通過`);
  process.exit(failed ? 1 : 0);
})();
