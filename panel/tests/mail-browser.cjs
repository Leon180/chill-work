/* 決策＋報告（同一個收件匣）＋段落評論的瀏覽器測試（後端 panel_mail.py／panel.py _answer_with_review、前端 js/mail.js＋js/decisions.js）。
 * Leon 2026-10-14：「報告和決策應該要一起」——報告畫在決策底下，一次送出＝回覆決策＋評論給作者。
 *
 * 跑法：node tests/mail-browser.cjs
 *       python3 tests/run-browser-engines.py -k mail   # Chromium＋WebKit
 *
 * **後端不攔**：起一份真的面板，指標倉（ORCH_MAIL_DIR）與 jobs 都在暫存目錄；報告用 orch_mail.py put 寫進去，
 * 內容刻意含 XSS、emoji（UTF-16 與 code point 不同長）、程式碼圍欄。送出評論後檢查：倉庫多一封 review、
 * 作者的 inbox 收到**一行**指標。每條「被擋」都有負對照。
 * 兩段：(A) 沒有決策的報告 → 收件匣的「只有報告」，自己送評論；(B) 決策 context-link 指到另一份報告 →
 * 報告畫在決策下，選項＋段落評論一次送出：orchestrator 收到決策回覆、作者收到評論指標。
 * 假的 `claude` 放在 PATH 前面：`claude agents` 回 ORCH 在工作，現任 orchestrator 就是它（同 decisions-browser）。 */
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
const AUTHOR = 'abcd1234', ORCH = 'dddd0004';
for (const sid of [AUTHOR, ORCH]) fs.mkdirSync(path.join(jobs, sid), {recursive: true});
const registry = path.join(tmp, 'dispatch-orchestrators');
fs.writeFileSync(registry, ORCH + '  # orchestrator\n');
const bin = path.join(tmp, 'bin');
fs.mkdirSync(bin);
fs.writeFileSync(path.join(bin, 'claude'),
  '#!/bin/bash\necho \'[{"id":"' + ORCH + '","kind":"background","state":"working"}]\'\n', {mode: 0o755});
const decisionsPath = path.join(tmp, 'd.json');
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';

const XSS = '<img src=x onerror="window.__pwned=1">';
const REPORT = '# 測試報告\n\n## TL;DR\n- 第一點 ' + XSS + '\n- [惡意](javascript:alert(1)) 連結\n\n'
  + '## 細節\n前面 😀 後面這句要被評論\n\n```\ncode <script>window.__pwned=2</script>\n```\n\n最後一段。\n';
const mailPy = path.join(ROOT, '..', 'orchestrator', 'orch_mail.py');
const putMail = (body, summary) => JSON.parse(execFileSync('python3', [mailPy, 'put', '--kind', 'report', '--from', AUTHOR,
  '--to', 'orch-work', '--summary', summary, '--json'], {input: body, env: Object.assign({}, process.env, {ORCH_MAIL_DIR: store}), encoding: 'utf8'})).id;
const MID = putMail(REPORT, '測試報告' + XSS);
const REPORT2 = '# 要決定的事\n\n選 run 的理由在這段。\n\n風險在這段。\n';
const MID2 = putMail(REPORT2, '決策附的報告');
const MID3 = putMail('# 已轉述的\n\n只是 FYI。\n', '已經轉述過的報告');
execFileSync('python3', [mailPy, 'state', MID3, 'relayed'], {env: Object.assign({}, process.env, {ORCH_MAIL_DIR: store})});
const stateOf = mid => { const f = path.join(store, 'states', mid + '.jsonl');
  return fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, 'utf8').trim().split('\n').pop()) : {state: 'delivered'}; };
const DID = execFileSync('python3', [path.join(ROOT, 'panel_decisions.py'), 'add', '--session', AUTHOR, '--title', '要不要跑',
  '--question', '看報告後決定', '--option', 'run=跑', '--option', 'skip=不跑', '--recommend', 'run', '--context-link', '~/.claude/orch-mail/' + MID2 + '.md'],
  {env: Object.assign({}, process.env, {PANEL_DECISIONS_PATH: decisionsPath, CLAUDE_JOB_DIR: '', ORCH_MAIL_DIR: store}),
   encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']}).trim();
const ATTACHED_BY_CLI = stateOf(MID2);   // 面板起來之前：只有 CLI 可能寫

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
  await page.route('**/api/orch/primary', r => r.fulfill({json: {path: '~/x', error: '', agents_error: '', primary: null,
    current: ORCH, presence: 'alive', label: '', state: '', why: '', inbox: {known: false}}}));
  await page.goto(origin + '/?view=mail');
  await page.waitForSelector('[data-dec-open="' + MID + '"]', {timeout: 9000});
  check('舊書籤 ?view=mail 導到決策收件匣', await page.evaluate(() => document.body.dataset.view) === 'decisions');
  check('沒有獨立的「報告」分頁了', await page.$('[data-view-select="mail"]') === null);
  check('沒有決策的報告列在「只有報告」（摘要裡的 XSS 當文字）',
    (await page.textContent('#dec-list')).includes('只有報告（2）')
    && (await page.textContent('[data-mail-group="delivered"]')).includes('待看的報告（1）')
    && (await page.textContent('[data-dec-open="' + MID + '"]')).includes('<img'));
  check('負對照：決策連到的報告不在「只有報告」', await page.$('[data-dec-open="' + MID2 + '"]') === null);
  check('已轉述的報告在收起來的「已轉述」組', await page.$eval('details[data-mail-group="relayed"]', d => !d.open)
    && !!await page.$('details[data-mail-group="relayed"] [data-dec-open="' + MID3 + '"]'));
  check('決策 add 帶 mail 連結 → CLI 就把報告標成 attached', ATTACHED_BY_CLI.state === 'attached' && ATTACHED_BY_CLI.decision === DID
    && ATTACHED_BY_CLI.by === 'decision', ATTACHED_BY_CLI);
  check('決策列表標「有報告」', (await page.textContent('[data-dec-open="' + DID + '"]')).includes('有報告'));
  await page.click('[data-dec-open="' + MID + '"]');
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

  // 投遞模式切換鈕（§5.7，Leon 決策 37d70c8b0072）：預設勾＝interrupt
  check('「打斷對方」預設是勾的', await page.isChecked('#mail-interrupt'));
  // 送出：真的後端
  await page.click('[data-mail-send]');
  await page.waitForFunction(() => /已存/.test(document.querySelector('.mail-msg') && document.querySelector('#mail-compose .mail-msg').textContent || ''),
    null, {timeout: 9000}).catch(() => null);
  check('送出後訊息：已存並投遞', (await page.textContent('#mail-compose .mail-msg')).includes('投遞給 ' + AUTHOR));
  const box = path.join(jobs, AUTHOR, 'inbox');
  const files = fs.existsSync(box) ? fs.readdirSync(box) : [];
  const delivered = files.length === 1 ? fs.readFileSync(path.join(box, files[0]), 'utf8') : '';
  check('作者 inbox 收到 1 個檔、檔名帶 mail-review', files.length === 1 && files[0].includes('mail-review'), files);
  check('預設 interrupt：檔名帶 -int（PostToolUse hook 認得）', files.length === 1 && /-int(-\d+)?-panel\.md$/.test(files[0]), files);
  await page.uncheck('#mail-interrupt');
  check('取消勾選＝inbox，並記在 localStorage', await page.evaluate(() => PanelMail.delivery() === 'inbox'
    && localStorage.getItem('panel.mail.delivery') === 'inbox'));
  await page.check('#mail-interrupt');
  check('再勾回去＝interrupt', await page.evaluate(() => PanelMail.delivery() === 'interrupt'));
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

  // 生命週期：看完標成已結束 → 移到收起來的「已結束」組；倉庫狀態檔真的改了
  check('負對照：標之前是 delivered', stateOf(MID).state === 'delivered');
  await page.click('[data-mail-state="closed"]');
  await page.waitForSelector('details[data-mail-group="closed"] [data-dec-open="' + MID + '"]', {timeout: 5000}).catch(() => null);
  check('標成已結束 → 進「已結束的報告」組、狀態檔＝closed', stateOf(MID).state === 'closed'
    && !!await page.$('details[data-mail-group="closed"] [data-dec-open="' + MID + '"]')
    && await page.$('[data-mail-group="delivered"]') === null, stateOf(MID));
  const asAttached = await fetch(origin + '/api/mail/' + MID + '/state', {method: 'POST', headers: {'Content-Type': 'application/json',
    'Origin': origin, 'X-Panel-Token': await page.evaluate(() => window.TOKEN || '')}, body: JSON.stringify({state: 'attached'})});
  check('面板不能手動設 attached（400 或 403）', asAttached.status === 400 || asAttached.status === 403);
  await decisionWithReport(page);
  check('沒有 JS 例外', errors.length === 0, errors);
  await page.close();
}

/* (B) 決策底下的報告：選段落留言 → 只按決策的「送出回覆」一次 → orchestrator 收到回覆、作者收到評論指標 */
async function decisionWithReport(page){
  const before = fs.readdirSync(path.join(jobs, AUTHOR, 'inbox')).length;
  await page.click('[data-dec-open="' + DID + '"]');
  await page.waitForFunction(() => document.querySelectorAll('#dec-read #mail-body .mb').length === 3, null, {timeout: 9000});
  check('決策窗格裡畫出報告（3 塊）', true);
  check('嵌入模式沒有自己的「送出評論」', await page.$('#dec-read [data-mail-send]') === null);
  check('選得到決策附的報告裡的文字', await selectIn(page, 2, '風險在這段'));
  await page.waitForSelector('#mail-pin', {timeout: 3000});
  await page.click('#mail-pin');
  await page.fill('#mail-comment', '風險要量化');
  await page.click('[data-mail-add]');
  await page.click('[data-dec-choice="run"]');
  await page.fill('#dec-text', '照做');
  await page.click('[data-dec-send]');
  const done = await page.waitForFunction(() => /評論/.test((document.getElementById('dec-msg') || {}).textContent || ''),
    null, {timeout: 9000}).then(() => true, () => false);
  check('一次送出：訊息含決策與評論的結果', done, await page.textContent('#dec-msg'));
  const oBox = fs.existsSync(path.join(jobs, ORCH, 'inbox')) ? fs.readdirSync(path.join(jobs, ORCH, 'inbox')) : [];
  check('orchestrator 收到決策回覆', oBox.some(n => n.includes(DID)), oBox);
  const aBox = fs.readdirSync(path.join(jobs, AUTHOR, 'inbox'));
  const fresh = aBox.filter(n => n.includes('mail-review')).map(n => fs.readFileSync(path.join(jobs, AUTHOR, 'inbox', n), 'utf8'));
  // 同一秒內對同一位作者第二次投遞 mail-review：舊版 do_tell 用秒級檔名＋"w"，會把 (A) 的那一則蓋掉。
  check('作者多收到一則評論指標（一行；不蓋掉 (A) 那一則）', aBox.length === before + 1
    && fresh.some(t => /^\[mail [0-9a-f]{16}\] review from leon: /.test(t) && t.trim().split('\n').length === 1), aBox);
  const sides = fs.readdirSync(path.join(store, 'reviews')).filter(n => n.endsWith('.json'))
    .map(n => JSON.parse(fs.readFileSync(path.join(store, 'reviews', n), 'utf8')));
  const mine = sides.find(x => (x.comments || []).some(c => c.text === '風險要量化'));
  check('評論信記在決策附的報告上、整體說明＝回覆＋選項', !!mine && mine.report === MID2 && /照做（選擇：run）/.test(mine.overall || ''),
    mine && {report: mine.report, overall: mine.overall});
  const d = JSON.parse(fs.readFileSync(decisionsPath, 'utf8'));
  const row = (d.decisions || {})[DID];
  check('決策標成已回覆、選項 run', row && row.status === 'answered' && row.answer.choice === 'run', row && row.status);
  await page.waitForFunction(() => /風險要量化/.test((document.querySelector('#dec-read .mail-old') || {}).textContent || ''),
    null, {timeout: 9000}).catch(() => null);
  check('送出後報告留在決策下、先前的評論列出來、改成可單獨評論',
    /風險要量化/.test(await page.textContent('#dec-read .mail-old').catch(() => '')) && await page.$('#dec-read [data-mail-send]') !== null);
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
