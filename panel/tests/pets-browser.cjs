/* 桌面寵物頁（pets.html＋js/pets.js）的瀏覽器測試。殼（Swift）不在這裡測——這裡測的是殼會收到什麼。
 *
 * 跑法：node tests/pets-browser.cjs
 *       python3 tests/run-browser-engines.py -k pets   # Chromium＋WebKit
 *
 * 自己起一份面板（空 port、路徑全部指到暫存目錄）；/api/open-items 用假資料（含 XSS）。
 * 用 window.__petsBridge 攔下要送給殼的訊息（rects／open）。每條「被擋」都有負對照。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pets-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const item = (o) => Object.assign({kind: 'session', ref: '', title: '', owner: 'you', next: '', since: 1, age_s: 60,
  severity: 'none', url: '', action: {}}, o);
const openItems = {at: 1, counts: {}, gaps: [], items: [
  item({kind: 'session', ref: 'abcd1234', title: '交件的那支' + XSS, owner: 'you', next: '驗收', age_s: 120,
    severity: 'orange', action: {kind: 'session', id: 'abcd1234'}}),
  item({kind: 'decision', ref: '0597f8f533ae', title: 'dev flag', owner: 'you', next: '回覆決策', age_s: 7200,
    severity: 'red', action: {kind: 'decision', id: '0597f8f533ae'}}),
  item({kind: 'pr', ref: '#9', title: 'lint 紅', owner: 'worker', next: '修', age_s: 1800, severity: 'red',
    action: {kind: 'link', url: 'https://github.com/o/r/pull/9'}}),
  item({kind: 'session', ref: 'eeee0001', title: '工作中、沒卡', owner: 'worker', next: '工作中', age_s: 30,
    severity: 'none', action: {kind: 'session', id: 'eeee0001'}}),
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
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh')});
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

async function newPetsPage(browser, data){
  const page = await browser.newPage({viewport: {width: 1440, height: 900}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { window.__msgs = []; window.__petsBridge = m => window.__msgs.push(m); });
  await page.route('**/api/open-items', r => r.fulfill({json: data}));
  await page.goto(origin + '/pets.html');
  return {page, errors};
}

async function run(browser){
  // 靜態路由：pets.json 是對應表、pets.html 帶 CSP
  const head = await fetch(origin + '/pets.html');
  check('pets.html 有 CSP', /frame-ancestors 'self'/.test(head.headers.get('content-security-policy') || ''));
  const cfg = await (await fetch(origin + '/pets.json')).json();
  check('pets.json 讀得到且是 v1', cfg.version === 1 && Array.isArray(cfg.show.owners));
  check('pets.html 不吃 query（精確比對）', (await fetch(origin + '/pets.html?x=1')).status === 404);

  const {page, errors} = await newPetsPage(browser, openItems);
  await page.waitForSelector('.pet', {timeout: 9000});
  const refs = await page.$$eval('.pet', ps => ps.map(p => p.dataset.ref));
  check('只顯示卡在 Leon 或紅燈的（3 隻；沒卡的 worker 不出現）', refs.length === 3 && !refs.includes('eeee0001'), refs);
  const classes = await page.$$eval('.pet', ps => ps.map(p => p.className));
  check('停滯分級對應動作：2 分＝bob、2 時＝alarm、30 分＝sweat',
    classes[0].includes('bob') && classes[1].includes('alarm') && classes[2].includes('sweat'), classes);
  check('每隻都畫出角色 SVG', await page.$$eval('.pet .pet-art svg', s => s.length) === 3);
  check('惡意字串沒有執行', await page.evaluate(() => window.__pwned) === undefined);
  check('惡意字串以文字呈現（title 屬性）', (await page.getAttribute('.pet[data-ref="abcd1234"]', 'title')).includes('<img'));

  const rects = await page.evaluate(() => window.__msgs.filter(m => m.type === 'rects').pop());
  check('回報熱區給殼：3 個、有寬高', rects && rects.rects.length === 3 && rects.rects.every(r => r.w > 0 && r.h > 0), rects);

  // 點一下（短按）→ 送 open；session 走面板既有的 #session= 深連結
  await page.click('.pet[data-ref="abcd1234"]');
  let open = await page.evaluate(() => window.__msgs.filter(m => m.type === 'open').pop());
  check('點 session 寵物 → open #session=', open && open.url === origin + '/#session=abcd1234', open);
  await page.click('.pet[data-ref="0597f8f533ae"]');
  open = await page.evaluate(() => window.__msgs.filter(m => m.type === 'open').pop());
  check('點非 session 的 → open ?view=open', open && open.url === origin + '/?view=open', open);

  // 長按後拖曳 → 移動＋記住位置，**不**送 open（負對照：上面短按有送）
  const before = await page.evaluate(() => window.__msgs.filter(m => m.type === 'open').length);
  const box = await page.locator('.pet[data-ref="#9"]').boundingBox();
  await page.mouse.move(box.x + 30, box.y + 30);
  await page.mouse.down();
  await page.waitForTimeout(cfg.longPressMs + 150);
  await page.mouse.move(box.x - 170, box.y - 70, {steps: 6});
  await page.mouse.up();
  const after = await page.locator('.pet[data-ref="#9"]').boundingBox();
  check('長按拖曳 → 寵物移動了', Math.abs(after.x - (box.x - 200)) < 6 && Math.abs(after.y - (box.y - 100)) < 6, {box, after});
  check('長按拖曳不算點擊（沒有多送 open）',
    await page.evaluate(() => window.__msgs.filter(m => m.type === 'open').length) === before);
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('chill-pets-pos:#9') || 'null'));
  check('位置存進 localStorage', saved && Math.abs(saved.x - after.x) < 2, saved);
  const lastRects = await page.evaluate(() => window.__msgs.filter(m => m.type === 'rects').pop());
  check('拖曳後熱區跟著更新', lastRects.rects.some(r => Math.abs(r.x - after.x) < 2 && Math.abs(r.y - after.y) < 2), lastRects);

  // 重新載入：位置還在
  await page.reload();
  await page.waitForSelector('.pet[data-ref="#9"]');
  const reloaded = await page.locator('.pet[data-ref="#9"]').boundingBox();
  check('重新載入後位置還在', Math.abs(reloaded.x - after.x) < 2 && Math.abs(reloaded.y - after.y) < 2, {reloaded, after});
  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();

  // 面板資料讀不到 → 不畫寵物、熱區清空（殼會整片穿透，不擋桌面）
  const broken = await browser.newPage({viewport: {width: 1440, height: 900}});
  await broken.addInitScript(() => { window.__msgs = []; window.__petsBridge = m => window.__msgs.push(m); });
  await broken.route('**/api/open-items', r => r.fulfill({status: 500, body: 'boom'}));
  await broken.goto(origin + '/pets.html');
  await broken.waitForFunction(() => window.__msgs.some(m => m.type === 'rects'), null, {timeout: 9000}).catch(() => null);
  const empty = await broken.evaluate(() => ({pets: document.querySelectorAll('.pet').length,
    rects: (window.__msgs.filter(m => m.type === 'rects').pop() || {}).rects}));
  check('讀不到資料：0 隻、熱區是空的', empty.pets === 0 && Array.isArray(empty.rects) && empty.rects.length === 0, empty);
  await broken.close();
}

(async () => {
  if (!PORT) PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser;
  try {
    await waitUp(server);
    // 寫法照其他測試：run-browser-engines.py 會把這一行改成 WebKit 版（拿掉 Chrome 路徑參數）。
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
