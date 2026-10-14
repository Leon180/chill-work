/* 報告檢視＋段落評論的瀏覽器測試（後端 panel_mail.py、前端 js/mail.js）。
 *
 * 跑法：node tests/mail-browser.cjs
 *       python3 tests/run-browser-engines.py -k mail   # Chromium＋WebKit
 *
 * **後端不攔**：起一份真的面板，指標倉（ORCH_MAIL_DIR）與 jobs 都在暫存目錄；報告用 orch_mail.py put 寫進去，
 * 內容刻意含 XSS、emoji（UTF-16 與 code point 不同長）、程式碼圍欄。送出評論後檢查：倉庫多一封 review、
 * 作者的 inbox 收到**一行**指標。每條「被擋」都有負對照。 */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'mail-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const store = path.join(tmp, 'orch-mail');
const jobs = path.join(tmp, 'jobs');
const AUTHOR = 'abcd1234';
fs.mkdirSync(path.join(jobs, AUTHOR), {recursive: true});
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const REPORT = '# 測試報告\n\n## TL;DR\n- 第一點 ' + XSS + '\n- [惡意](javascript:alert(1)) 連結\n\n'
  + '## 細節\n前面 😀 後面這句要被評論\n\n```\ncode <script>window.__pwned=2</script>\n```\n\n最後一段。\n';
const mailPy = path.join(ROOT, '..', 'orchestrator', 'orch_mail.py');
const put = JSON.parse(execFileSync('python3', [mailPy, 'put', '--kind', 'report', '--from', AUTHOR, '--to', 'orch-work',
  '--summary', '測試報告' + XSS, '--json'], {input: REPORT, env: Object.assign({}, process.env, {ORCH_MAIL_DIR: store}), encoding: 'utf8'}));
const MID = put.id;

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
    PANEL_ORCH_REGISTRY: path.join(tmp, 'reg'), PANEL_JOBS_DIR: jobs, PANEL_VERIFY_DIR: path.join(tmp, 'verify'),
    PANEL_PROJECTS_DIR: path.join(tmp, 'projects'), PANEL_CLOSED_PATH: path.join(tmp, 'closed.json'),
    PANEL_ORCH_SH: path.join(tmp, 'no-orch.sh'), ORCH_MAIL_DIR: store});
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

/* 在第 b 個區塊裡，選取文字 needle（用 Range 直接選，跟拖曳選取一樣觸發 mouseup） */
async function selectIn(page, b, needle){
  return page.evaluate(([b, needle]) => {
    const blk = document.querySelector('#mail-body .mb[data-b="' + b + '"]');
    const walker = document.createTreeWalker(blk, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const i = node.data.indexOf(needle);
      if (i >= 0) {
        const r = document.createRange();
        r.setStart(node, i); r.setEnd(node, i + needle.length);
        const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
        document.getElementById('mail-read').dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
        return true;
      }
    }
    return false;
  }, [b, needle]);
}

async function run(browser){
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/state', r => r.fulfill({json: {at: 'x', capacity: {}, groups: {counts: {}, hidden: [], missing: []},
    liveness_error: '', cats: []}}));
  await page.goto(origin + '/?view=mail');
  await page.waitForSelector('[data-mail-open="' + MID + '"]', {timeout: 9000});
  check('?view=mail 進到報告檢視', await page.evaluate(() => document.body.dataset.view) === 'mail');
  check('清單有這份報告（摘要裡的 XSS 當文字）', (await page.textContent('[data-mail-open="' + MID + '"]')).includes('<img'));
  await page.click('[data-mail-open="' + MID + '"]');
  await page.waitForSelector('#mail-body .mb', {timeout: 5000});

  check('區塊數＝後端切法（5 塊：標題、TL;DR、細節、圍欄、最後一段）', await page.$$eval('#mail-body .mb', b => b.length) === 5);
  check('惡意字串沒有執行', await page.evaluate(() => window.__pwned) === undefined);
  check('報告內容沒有長出 <img>／<a>／<script>', await page.$$eval('#mail-body img, #mail-body a, #mail-body script', n => n.length) === 0);
  check('負對照：惡意字串以文字出現', (await page.textContent('#mail-body')).includes('<img src=x'));
  check('圍欄區塊用等寬樣式', await page.$eval('#mail-body .mb[data-b="3"]', b => b.classList.contains('code')));

  // 跨區塊選取 → 不出現「留言」
  const crossed = await page.evaluate(() => {
    const a = document.querySelector('#mail-body .mb[data-b="1"]').firstChild.firstChild;
    const b = document.querySelector('#mail-body .mb[data-b="2"]').lastChild.firstChild;
    const r = document.createRange(); r.setStart(a, 0); r.setEnd(b, 2);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    document.getElementById('mail-read').dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
    return true;
  });
  await page.waitForTimeout(100);
  check('跨區塊選取不出現「留言」', crossed && await page.$('#mail-pin') === null);

  // 同一區塊、在 emoji 後面選取 → 留言 → 加入
  check('選得到區塊裡的文字', await selectIn(page, 2, '後面這句'));
  await page.waitForSelector('#mail-pin', {timeout: 3000});
  check('負對照：同一區塊選取 → 出現「留言」', await page.$('#mail-pin') !== null);
  await page.click('#mail-pin');
  await page.fill('#mail-comment', '這句要改成肯定句' + XSS);
  await page.click('[data-mail-add]');
  check('加入後草稿 1 則', (await page.textContent('#mail-compose h3')).includes('1 則'));
  await page.fill('#mail-overall', '整體 OK，修完再合');

  // 第二則：刪掉，確認刪得掉；整體回覆在重畫後還在
  await selectIn(page, 4, '最後一段');
  await page.waitForSelector('#mail-pin', {timeout: 3000});
  await page.click('#mail-pin');
  await page.fill('#mail-comment', '這則等一下刪掉');
  await page.click('[data-mail-add]');
  await page.click('[data-mail-drop="1"]');
  check('刪掉後剩 1 則', (await page.textContent('#mail-compose h3')).includes('1 則'));
  check('整體回覆在重畫後還在', await page.inputValue('#mail-overall') === '整體 OK，修完再合');

  // 送出：真的後端
  await page.click('[data-mail-send]');
  await page.waitForFunction(() => /已存/.test(document.querySelector('.mail-msg') && document.querySelector('#mail-compose .mail-msg').textContent || ''),
    null, {timeout: 9000}).catch(() => null);
  check('送出後訊息：已存並投遞', (await page.textContent('#mail-compose .mail-msg')).includes('投遞給 ' + AUTHOR));
  const box = path.join(jobs, AUTHOR, 'inbox');
  const files = fs.existsSync(box) ? fs.readdirSync(box) : [];
  const delivered = files.length === 1 ? fs.readFileSync(path.join(box, files[0]), 'utf8') : '';
  check('作者 inbox 收到 1 個檔、檔名帶 mail-review', files.length === 1 && files[0].includes('mail-review'), files);
  check('投遞內容是一行指標（不是整份評論）', /^\[mail [0-9a-f]{16}\] review from leon: .* → /.test(delivered)
    && delivered.trim().split('\n').length === 1, delivered);
  const reviews = fs.readdirSync(path.join(store, 'reviews')).filter(n => n.endsWith('.json'));
  const side = JSON.parse(fs.readFileSync(path.join(store, 'reviews', reviews[0]), 'utf8'));
  const c = side.comments[0];
  check('錨點：區塊 2、exact＝選取的字', c.anchor.block === 2 && c.anchor.quote.exact === '後面這句', c.anchor);
  // 區塊 2＝"## 細節\n前面 😀 後面這句…"：標題行 6 個 code point＋「前面 😀 」5 個 → 11；UTF-16 會是 12（emoji 佔 2）。
  check('位移以 code point 計（emoji 算 1）：start＝11（UTF-16 會是 12）', c.anchor.position.start === 11, c.anchor.position);
  check('評論的 XSS 存成純文字', c.text.includes('<img'));
  check('重新讀取後，有評論的區塊標色、先前的評論列出來',
    await page.$eval('#mail-body .mb[data-b="2"]', b => b.classList.contains('has-comment'))
    && (await page.textContent('.mail-old')).includes('這句要改成肯定句'));
  check('評論送出後仍沒有執行任何惡意字串', await page.evaluate(() => window.__pwned) === undefined);

  // 沒有 token 的 POST → 403（負對照：上面帶 token 的送得出去）
  const noToken = await fetch(origin + '/api/mail/' + MID + '/review', {method: 'POST',
    headers: {'Content-Type': 'application/json', 'Origin': origin}, body: JSON.stringify({overall: 'x'})});
  check('沒有 token 的 POST 被拒（403）', noToken.status === 403);

  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();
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
