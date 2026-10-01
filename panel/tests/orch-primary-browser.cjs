/* 右欄第一格仍會自動連上 orchestrator——**把 UI 拆掉之後的回歸測試**。
 *
 * 跑法：node tests/orch-primary-browser.cjs
 *
 * 前身是 tests/orch-entry-browser.cjs（右欄頂部那塊 orchestrator 專屬面板的測試）。
 * 2026-09-16 那塊 UI 移除，但**常駐終端的 id 是從同一條路來的**：
 *   panel_orch.pick_primary → GET /api/orch/primary → js/orch.js → right-term.setOrchestrator
 * 所以測試不是刪掉，是換成釘住那條路還通。舊檔裡「卡片畫了什麼」的斷言沒有對象了，
 * 仍然有效的（XSS 當文字畫、不打會開行程的端點、PANEL_TERMINAL=0 的行為）留下來。
 *
 * 自己起一份面板（系統給的空 port，驗證 terminal 預設開啟），並確認回應的真的是它（waitUp）。四條隔離：
 *   - PANEL_ORCH_REGISTRY 指到暫存檔——不讀 Leon 真的 ~/.claude/dispatch-orchestrators
 *   - PANEL_NOTES_PATH／PANEL_TRACKING_DIR／PANEL_JOBS_DIR 指到暫存目錄
 *   - /api/state 用固定的假 session 回應——不依賴、也不動任何真的 session
 *   - `claude` 換成假腳本；就算守門壞了也碰不到真的 session
 *
 * ⚠️ **`GET /api/orch/primary` 刻意不攔**：這一支要測的就是真的 panel.py → panel_orch → term.py
 * 接得起來（假 claude 的 argv 記錄看得到 attach 了誰）。攔掉就只剩「前端照著 fixture 畫」。
 * G 段掛的 route 是**原樣轉送**（route.fetch → fulfill），只為了數「回來了幾次」。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const shots = path.join(ROOT, 'docs', 'shots');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'orch-primary-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
let PORT = process.env.PANEL_TEST_PORT || '', TERM_PORT = '', origin = '';

/* 註解欄故意放一段 HTML：登記檔是本機檔案，但它的內容會經過面板那個 origin，
   而那正是被 XSS 之後最值錢的地方。必須當成文字畫（或根本不畫）。 */
const XSS_NOTE = '<img src=x onerror="window.__pwned=1">v3';
/* 登記檔**故意有三行**：舊的（已結束）、新的（還活著）、寫壞的。
   pick_primary 的規則是「嚴格解析的行、排除確定已結束的，取最後一支」，
   所以正確答案是 bbbb0002——不是第一行，也不是寫壞的那一行。 */
fs.writeFileSync(registry, [
  '# orchestrator 自己的 session 短 id，一行一個。',
  'aaaa0001  # orchestrator v2（交接前） 2026-09-08',
  '',
  'bbbb0002\t# ' + XSS_NOTE,
  'not-hex-  # 寫壞的一行',
  ''].join('\n'));

const fakeClaude = path.join(tmp, 'claude');
// `claude agents` 說 bbbb0002 還活著、aaaa0001 已經 stopped。jobs 目錄兩支都要有：
// term.py 開 orchestrator 的 PTY 前會問 panel_orch.liveness，「jobs 目錄不存在」＝已結束 → 410。
// name 裡放 <b>：常駐那一格的分頁標題會用到它，必須當文字畫。
fs.writeFileSync(fakeClaude,
  '#!/bin/bash\nprintf "%s " "$@" >> "$(dirname "$0")/claude-argv.log"\n'
  + 'if [ "$1" = "agents" ]; then echo \'[{"id":"aaaa0001","kind":"background","state":"stopped"},'
  + '{"id":"bbbb0002","kind":"background","state":"working","name":"<b>orch v3</b>"}]\'; else echo "[]"; fi\n',
  {mode: 0o755});
const jobsDir = path.join(tmp, 'jobs');
fs.mkdirSync(path.join(jobsDir, 'aaaa0001'), {recursive: true});
fs.mkdirSync(path.join(jobsDir, 'bbbb0002'), {recursive: true});

const cat = (id, name, group) => ({id, name, group, pose: 'typing', says: [], tokens: 1200,
  note: '', detail: '', stale_h: 2, risk: null, proc: [], respawnable: false, waking: null});
const snapshot = {at: 'UI test fixture',
  capacity: {busy: 1, load: 0.2, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [cat('cccc0003', '一般 worker', 'working')]};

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
    PANEL_ORCH_REGISTRY: registry, PANEL_NOTES_PATH: notesPath,
    PANEL_CLAUDE_BIN: fakeClaude,
    PANEL_TRACKING_DIR: path.join(tmp, 'tracking'), PANEL_JOBS_DIR: jobsDir,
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
const argvLog = () => {
  const p = path.join(tmp, 'claude-argv.log');
  return fs.existsSync(p) ? fs.readFileSync(p, 'utf8') : '';
};
const eventually = async (fn, ms = 12000) => {
  for (let i = 0; i < ms / 200; i++) { if (await fn()) return true; await new Promise(r => setTimeout(r, 200)); }
  return false;
};

(async () => {
  PORT = PORT || await freePort();
  TERM_PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const TERM = 'http://127.0.0.1:' + TERM_PORT;
  const server = startServer();
  let browser = null;
  const results = [];
  const check = (name, cond, detail) => {
    results.push([!!cond, name, detail]);
    console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  [' + JSON.stringify(detail) + ']'));
  };
  const routes = async p => {
    await p.route('**/api/state*', route =>
      route.fulfill({status: 200, contentType: 'application/json', body: JSON.stringify(snapshot)}));
  };
  try {
    await waitUp(server);
    browser = await chromium.launch({
      executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [], posts = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => d.dismiss());
    page.on('request', r => { if (r.method() === 'POST' && r.url().startsWith(origin)) posts.push(r.url().replace(origin, '')); });
    await routes(page);
    await page.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    /* 開新視窗的唯一出口換成記錄器（js/external.js）：右欄不該再經過它。 */
    await page.evaluate(() => {
      window.__opened = [];
      window.PanelExternal.openLocalWindow = (url, name) => { window.__opened.push([url, name]); return true; };
    });

    // ── A 右欄頂部那塊 orchestrator 專屬面板：整塊不在了 ──
    const gone = await page.evaluate(() => ({
      ids: ['rt-orch', 'orch-summary', 'orch-limits', 'orch-errors', 'orch-list', 'orch-path', 'orch-refresh']
        .filter(id => document.getElementById(id)),
      cards: document.querySelectorAll('.orch-card, .orch-tools, .orch-say').length,
      css: [...document.styleSheets].flatMap(s => { try { return [...s.cssRules].map(r => r.selectorText || ''); }
        catch (e) { return []; } }).filter(t => /\.orch-card|\.orch-tools|\.orch-say|#orch-limits|\.rt-orch[^-]/.test(t)),
    }));
    check('A1 #rt-orch 與只服務它的 id／class 都不在了',
          gone.ids.length === 0 && gone.cards === 0, gone);
    check('A1 只服務那塊 UI 的 CSS 規則也拿掉了（不是留著沒人用）', gone.css.length === 0, gone.css);

    // ── B 右欄第一格：伺服器挑人 → 真的 attach 上去 ──
    const rt = await page.evaluate(async () => {
      for (let i = 0; i < 60; i++) {
        const f = document.querySelector('#rt-frames iframe[data-rt-kind="orch"]');
        if (f) return {tabs: [...document.querySelectorAll('#rt-tabs .rt-tab')].map(t => t.dataset.rtTab),
                       src: f.getAttribute('src'),
                       tabText: document.getElementById('rt-tabs').innerText,
                       tabHtml: document.getElementById('rt-tabs').innerHTML};
        await new Promise(r => setTimeout(r, 200));
      }
      return {tabs: [], src: '', tabText: '', tabHtml: ''};
    });
    check('B1 右欄第一格＝伺服器挑的 primary（登記檔最後一支還活著的 bbbb0002，不是第一行）',
          rt.tabs[0] === 'bbbb0002', rt);
    check('B1 網址指向終端 port（另一個 origin）並請求自動連線',
          rt.src === TERM + '/term?id=bbbb0002&autoconnect=1', rt.src);
    check('B2 真的 panel.py → term.py 准了自動連線：假 claude 收到 attach bbbb0002',
          await eventually(() => /\battach bbbb0002\b/.test(argvLog())), argvLog().slice(0, 200));
    check('B3 分頁標題裡的 <b> 當文字畫，DOM 裡沒有真的 <b>',
          rt.tabText.includes('<b>orch v3</b>') && !/<b>/i.test(rt.tabHtml), rt.tabText);
    check('B3 登記檔註解裡的 <img onerror> 沒有跑掉',
          (await page.evaluate(() => window.__pwned)) === undefined);

    // ── C 端點本身：只回「常駐誰」，不再回整份狀態 ──
    const api = await page.evaluate(async o => {
      const r = await fetch(o + '/api/orch/primary');
      return {status: r.status, body: await r.json()};
    }, origin);
    check('C1 GET /api/orch/primary 回得出 primary 與 label',
          api.status === 200 && api.body.primary === 'bbbb0002'
          && api.body.label === '<b>orch v3</b>', api);
    check('C1 不再回整份狀態（items／allowed／forbidden 都沒了）——少交給面板 origin 的那幾欄',
          !('items' in api.body) && !('allowed' in api.body) && !('forbidden' in api.body),
          Object.keys(api.body));
    const old = await page.evaluate(async o => (await fetch(o + '/api/orch')).status, origin);
    check('C2 舊的 GET /api/orch 不在了（404，不是還留著沒人用）', old === 404, old);

    // ── D 有終端時不畫說話框：終端裡直接打字就是了 ──
    const say = await page.evaluate(() => {
      const box = document.getElementById('rt-orch-say');
      return {exists: !!box, children: box ? box.children.length : -1,
              remoteHidden: document.getElementById('rt-remote').hidden};
    });
    check('D1 有終端時 #rt-orch-say 是空的、#rt-remote 收著',
          say.children === 0 && say.remoteHidden === true, say);

    /* ── G 有終端時 orchestrator 的未讀 inbox 數仍然看得到 ──
       2026-09-20 orchestrator 累積 3 則未讀而不自知：計數每輪都從 /api/orch/primary 送到前端，
       但只畫進說話框，而說話框在有終端時不存在（D1）。這一段釘住「計數跟說話框解耦」。
       走真的 panel.py → panel_inbox：檔案寫進這支測試自己的暫存 jobs 目錄，不攔端點。 */
    const badge = p => p.evaluate(() => {
      const n = document.getElementById('orch-inbox-badge');
      return {exists: !!n, shown: !!n && !n.hidden && n.getClientRects().length > 0,
              text: n ? n.textContent : '', html: n ? n.innerHTML : ''};
    });
    // 「回來了」之後再等一下讓 render 跑完：沒畫的斷言不能靠「還沒來得及畫」過關
    const polled = p => p.waitForFunction(() => window.__orchPolls > 0, null, {timeout: 9000})
      .then(() => p.waitForTimeout(500)).then(() => true, () => false);
    await page.evaluate(() => { window.__orchPolls = 0; });
    await page.route('**/api/orch/primary', async route => {
      const res = await route.fetch();                 // 真的後端回應，只是數一下回來了沒
      await route.fulfill({response: res});
      await page.evaluate(() => { window.__orchPolls = (window.__orchPolls || 0) + 1; }).catch(() => {});
    });
    await page.reload({waitUntil: 'domcontentloaded'});
    const polled0 = await polled(page);
    const zero = await badge(page);
    check('G1 pending == 0 時不畫（不畫一個「0」出來）',
          polled0 && !zero.shown, {polled0, zero});
    const orchBox = path.join(jobsDir, 'bbbb0002', 'inbox');
    fs.mkdirSync(orchBox, {recursive: true});
    const oldest = Date.now() / 1000 - 300;           // 最舊那則已等 5 分
    ['a-panel.md', 'b-orchestrator.md'].forEach((f, i) => {
      fs.writeFileSync(path.join(orchBox, f), 'x');
      fs.utimesSync(path.join(orchBox, f), oldest + i * 60, oldest + i * 60);
    });
    await page.evaluate(() => { window.__orchPolls = 0; });
    await page.reload({waitUntil: 'domcontentloaded'});
    await polled(page);
    const two = await badge(page);
    check('G2 有終端時 pending > 0 的計數畫在常駐位置（筆數＋已等多久）',
          two.shown && /2 則/.test(two.text) && /已等 5 分/.test(two.text), two);
    check('G2 只畫計數與秒數，不帶 inbox 檔名或路徑',
          !/panel\.md|orchestrator\.md|inbox\/|jobs/.test(two.text + two.html), two);
    await page.click('#status-toggle');
    await page.click('#rterm-toggle');
    const collapsed = await badge(page);
    check('G3 狀態列與右欄都收起來時計數仍看得到（收起來等於沒改）', collapsed.shown, collapsed);
    await page.click('#rterm-toggle');
    await page.click('#status-toggle');
    fs.readdirSync(orchBox).forEach(f => fs.unlinkSync(path.join(orchBox, f)));
    await page.evaluate(() => { window.__orchPolls = 0; });
    await page.reload({waitUntil: 'domcontentloaded'});
    const polled2 = await polled(page);
    const back = await badge(page);
    check('G4 讀完（歸零）後計數消失', polled2 && !back.shown, {polled2, back});
    await page.unroute('**/api/orch/primary');

    check('E1 全程沒有打到任何會開行程的面板端點',
          !posts.some(p => /\/api\/(stop|rm|respawn|wake|attach|restore\/run|board\/refresh)/.test(p)), posts);

    fs.mkdirSync(shots, {recursive: true});
    await page.screenshot({path: path.join(shots, 'orch-primary-right.png')});

    // ── F PANEL_TERMINAL=0：沒有終端，說話框是唯一的通道 ──
    const p2 = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const posts2 = [];
    p2.on('request', r => { if (r.method() === 'POST' && r.url().startsWith(origin)) posts2.push(r.url().replace(origin, '')); });
    await routes(p2);
    await p2.route(origin + '/', async route => {
      const res = await route.fetch();
      const body = (await res.text()).replace(/const TERM_PORT = "\d+";/, 'const TERM_PORT = "";');
      route.fulfill({status: 200, contentType: 'text/html; charset=utf-8', body});
    });
    await p2.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    /* ⚠️ 等的是**第一次輪詢回來之後**的狀態，不是「textarea 出現了」。
       說話框是 init 時就同步組出來的，那一刻它還寫著「讀取中」——在 WebKit 上
       2026-09-16 實測讀到那個中間狀態而誤判（chromium 剛好比較慢，看不到）。 */
    await p2.waitForFunction(() =>
      !/讀取中/.test(((document.querySelector('#rt-orch-say div') || {}).textContent) || '讀取中'));
    const noTerm = await p2.evaluate(() => ({
      iframes: document.querySelectorAll('iframe').length,
      why: document.getElementById('rt-remote-why').textContent,
      who: document.querySelector('#rt-orch-say div').textContent,
      disabled: document.querySelector('#rt-orch-say textarea').disabled}));
    check('F1 PANEL_TERMINAL=0 → 右欄沒有終端、講出原因，並畫出說話框',
          noTerm.iframes === 0 && /PANEL_TERMINAL=0/.test(noTerm.why)
          && noTerm.disabled === false && /bbbb0002|orch v3/.test(noTerm.who), noTerm);

    /* 說話打到**真的** /api/orch/tell，不攔。重點是它**通過了登記檔白名單**
       （回應不是「不在 orchestrator 登記檔」），而且訊息落在這支測試自己的暫存
       PANEL_JOBS_DIR 裡——收尾時連同 tmp 一起刪掉，一個字都不會進真的 inbox。 */
    await p2.fill('#rt-orch-say textarea', '先把報告看完再派新的');
    await p2.click('#rt-orch-say button');
    await p2.waitForFunction(() =>
      /查無此 job|已投遞/.test(document.querySelector('#rt-orch-say [role=status]').textContent));
    const said = await p2.$eval('#rt-orch-say [role=status]', n => n.textContent);
    const inbox = path.join(jobsDir, 'bbbb0002', 'inbox');
    check('F2 說話打到真的 /api/orch/tell 並過了登記檔白名單（不是「不在登記檔」）',
          posts2.includes('/api/orch/tell') && /已投遞|查無此 job/.test(said)
          && !/不在 orchestrator 登記檔/.test(said), {said, posts2});
    check('F2 訊息只落在這支測試自己的暫存 jobs 目錄',
          fs.existsSync(inbox) && fs.readdirSync(inbox).length === 1,
          fs.existsSync(inbox) ? fs.readdirSync(inbox) : 'no inbox');

    check('Z 沒有任何 JS 例外', errors.length === 0, errors);
    const args = argvLog();
    check('Z 假 claude 只被叫來讀 agents 與 attach 常駐的那一支，沒有 stop／rm、沒有 attach 別支',
          !/\b(stop|rm)\b/.test(args) && !/\battach (?!bbbb0002\b)\S+/.test(args), args.slice(0, 300));
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  assert.equal(ok, results.length, '有項目沒過');
})().catch(e => { console.error(e); process.exit(1); });
