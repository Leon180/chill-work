/* 嵌入式終端在真的瀏覽器裡：三件事。
 *   1. 「別的 origin 的頁面」（模擬面板被 XSS）碰不到終端：讀不到頁、preflight 失敗、iframe 讀不到，
 *      而且**伺服器端確認沒有開出任何行程**（/__live）。
 *   2. 正向：term 頁連線 → xterm 畫出 stub 的輸出 → 打字回顯 → 改尺寸 → 中斷 → 行程收掉。
 *      全程收集 pageerror 與 console error（CSP 違規會出現在這裡）。
 *   3. 面板入口：待處理橫條的權限 chip 把右欄切到正確的 term 網址（iframe），**且不自動連線**。
 * 伺服器端是 `python3 tests/term_test.py --serve`：假的 claude、不碰任何真 session。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');

const PW = (process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
let chromium = null;
try { ({chromium} = require(PW)); } catch (e) { /* 下面用 skip 講出來，不靜默通過 */ }
// 預設寫到暫存目錄：每跑一次就改 repo 裡的圖，worktree 永遠是髒的。
// 要更新 docs/shots/ 裡那兩張：TERM_SHOTS_DIR=docs/shots node --test tests/term-browser.cjs
const SHOTS = process.env.TERM_SHOTS_DIR || path.join(require('node:os').tmpdir(), 'term-browser-shots');

function startFixture(base) {
  const fx = spawn('python3', [path.join(__dirname, 'term_test.py'), '--serve'],
    {env: {...process.env, TERM_TEST_PORT: String(base)}, stdio: ['pipe', 'pipe', 'ignore']});
  const ready = new Promise((ok, bad) => {
    let buf = '';
    fx.stdout.on('data', d => { buf += d; const m = buf.match(/READY (\d+) (\d+) (\d+)/); if (m) ok(m); });
    fx.on('exit', c => bad(new Error('fixture exited ' + c)));
  });
  return {fx, ready};
}

const until = async (fn, ms = 8000) => {
  const end = Date.now() + ms;
  for (;;) { const v = await fn(); if (v) return v; if (Date.now() > end) return v; await new Promise(r => setTimeout(r, 100)); }
};

test('embedded terminal in a real browser', {skip: !chromium && ('playwright not found at ' + PW), timeout: 120000}, async () => {
  const {fx, ready} = startFixture(8871);
  const m = await ready;
  const PANEL = 'http://127.0.0.1:' + m[1], TERM = 'http://127.0.0.1:' + m[2], SIM = 'http://127.0.0.1:' + m[3];
  const live = async () => (await fetch(SIM + '/__live')).json();
  const browser = await chromium.launch({executablePath: CHROME, headless: true});
  try {
    // ── 1. 別的 origin 的頁面 ─────────────────────────────
    const evil = await browser.newPage();
    await evil.goto(SIM + '/evil.html?' + TERM);
    await evil.waitForFunction(() => document.title === 'DONE', null, {timeout: 20000});
    const r = await evil.evaluate(() => window.__r);
    assert.equal(r.readPage, 'blocked', '跨 origin 讀 term 頁（token 在裡面）必須失敗');
    assert.equal(r.preflight, 'blocked', '帶自訂 header 的 POST 必須卡在 preflight');
    assert.equal(r.iframeRead, 'blocked', 'iframe 內容不可讀');
    // 不帶自訂 header 的簡單 POST：瀏覽器**會送出**（沒有 preflight），所以要伺服器自己擋。
    // JS 這一端看到的是 rejected——因為回應帶 CORP: same-origin，連 403 這個狀態碼都讀不到。
    assert.equal(r.simplePost, 'blocked', 'no-cors 回應被 CORP 擋下');
    const after = await live();
    assert.equal(after.live, 0, '以上全部都沒有開出 attach 行程');
    assert.equal(after.spawned, 0, 'stub 一次都沒被叫起來');
    assert.deepEqual(after.rejected.map(x => [x.path, x.err, x.origin]),
      [['/api/term/open', 'bad origin', SIM]],
      '簡單 POST 真的到了伺服器、被 Origin 那一道擋下；preflight 那一條根本沒送到 POST');

    // ── 2. 正向 ──────────────────────────────────────────
    const page = await browser.newPage({viewport: {width: 1100, height: 700}});
    const errors = [];
    page.on('pageerror', e => errors.push('pageerror: ' + e.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push('console: ' + msg.text()); });
    page.on('response', res => { if (res.status() >= 400) errors.push('http ' + res.status() + ' ' + res.url()); });
    await page.goto(TERM + '/term?id=feedbeef');
    await page.waitForSelector('.xterm, #connect');
    assert.equal((await live()).live, 0, '只打開頁面不能開出行程（要按連線）');
    await page.click('#connect');
    const rows = () => page.evaluate(() => (document.querySelector('.xterm-rows') || {}).textContent || '');
    assert.ok(await until(async () => (await rows()).includes('STUB ATTACH feedbeef')), 'xterm 畫出 stub 的輸出');
    await page.keyboard.type('hi');
    assert.ok(await until(async () => /ECHO:68(69)?/.test(await rows())), '打字經過輸入佇列寫進 PTY：' + await rows());
    await page.setViewportSize({width: 800, height: 560});
    assert.ok(await until(async () => /WINCH \d+x\d+/.test(await rows())), '改視窗大小 → SIGWINCH');
    // 方向鍵：真機上 `←` 不會離開 attach（TERMINAL.md §3.1）。這裡驗的是**我們這一側沒送壞**：
    // 一次 read、正確的三個位元組。這條不能證明真 claude 會怎樣，只能排除「被我們拆壞」。
    await page.keyboard.press('ArrowLeft');
    assert.ok(await until(async () => /ECHO:1b5b44/.test(await rows())),
      '← 送出的是一次 read 的 ESC [ D：' + await rows());
    fs.mkdirSync(SHOTS, {recursive: true});
    await page.screenshot({path: path.join(SHOTS, 'term-stub.png')});
    await page.click('#close');
    assert.ok(await until(async () => (await page.textContent('#status')).includes('已斷開')), '按中斷 → 畫面講出來');
    assert.ok(await until(async () => (await live()).live === 0), '按中斷 → 伺服器端沒有活著的終端');
    assert.deepEqual(errors, [], '沒有 JS 錯誤、沒有 CSP 違規');

    // ── 2b. application cursor keys：TUI 開了 DECCKM 之後，← 要變成 ESC O D ──
    const appcur = await browser.newPage({viewport: {width: 900, height: 600}});
    await appcur.goto(TERM + '/term?id=abcdef01');          // 這支 stub 開頭送 ESC[?1h
    await appcur.click('#connect');
    const rows2 = () => appcur.evaluate(() => (document.querySelector('.xterm-rows') || {}).textContent || '');
    assert.ok(await until(async () => (await rows2()).includes('STUB ATTACH abcdef01')), 'DECCKM 那支連得上');
    await appcur.keyboard.press('ArrowLeft');
    assert.ok(await until(async () => /ECHO:1b4f44/.test(await rows2())),
      'app 開了 DECCKM 之後，← 變成一次 read 的 ESC O D（與實體終端機相同）：' + await rows2());
    await appcur.click('#close');
    assert.ok(await until(async () => (await live()).live === 0), 'DECCKM 那條也收乾淨');

    // ── 3. 面板入口：2026-09-14 起權限 chip 把**右欄**切到那一支（iframe），不再開新視窗 ──
    // （右欄的完整行為——自動連線、焦點、淘汰、遠端層——在 tests/right-term-browser.cjs）
    const panel = await browser.newPage({viewport: {width: 1440, height: 900}});
    const cat = {id: 'feedbeef', name: 'Blocked task', group: 'waiting', pose: 'sign', tokens: 1,
                 pending_tool: 'Bash: rm -rf build/', note: '要核可：Bash: rm -rf build/', detail: '', says: []};
    await panel.route('**/api/state', route => route.fulfill({json: {at: 'fixture', cats: [cat],
      capacity: {busy: 0, load: 0, awaiting: 1}, groups: {counts: {}, hidden: [], missing: []}}}));
    const popups = [];
    panel.on('popup', pp => popups.push(pp));
    await panel.goto(PANEL + '/');
    await panel.waitForSelector('#blocked-list [data-term-id="feedbeef"]', {timeout: 15000});
    const before = (await live()).spawned;
    await panel.click('#blocked-list [data-term-id="feedbeef"]');
    await panel.waitForSelector('#rt-frames iframe[data-rt-id="feedbeef"]', {timeout: 5000});
    assert.equal(await panel.getAttribute('#rt-frames iframe[data-rt-id="feedbeef"]', 'src'), TERM + '/term?id=feedbeef');
    const inner = await until(async () => panel.frames().find(f => f.url() === TERM + '/term?id=feedbeef'));
    assert.ok(await until(async () => { try { return (await inner.textContent('#sid')) === 'feedbeef'; } catch (e) { return false; } }),
      '右欄 iframe 載入的是那一支的終端頁');
    await new Promise(r => setTimeout(r, 1000));
    assert.equal((await live()).spawned, before, '從面板點開不會自動連線');
    assert.equal(popups.length, 0, '不再開新視窗');
    await panel.screenshot({path: path.join(SHOTS, 'term-entry.png'), clip: {x: 0, y: 0, width: 1440, height: 520}});

    // 合併 main（追蹤 v2／respawn／全部復原）之後，詳細資訊抽屜裡**兩邊的東西都要在**。
    // 這一條是為了擋「解衝突時把對方的區塊吃掉」——那種錯誤測試不會紅，只有人打開才發現。
    await panel.evaluate(() => openDetail(window.__last.cats[0]));     // 權限 chip 現在是切終端，抽屜從程式開
    await panel.waitForSelector('#detail.on', {timeout: 5000});
    assert.equal(await panel.isVisible('#d-term-row'), true, '抽屜裡有「在面板中開啟終端」');
    for (const sel of ['#d-tracking', '#d-respawn-box', '#d-rm', '#d-memo', '#d-proc'])
      assert.equal(await panel.locator(sel).count(), 1, '抽屜裡仍有 ' + sel + '（main 的功能沒被吃掉）');
    await panel.locator('#d-term-row').scrollIntoViewIfNeeded();
    await panel.locator('#detail').screenshot({path: path.join(SHOTS, 'term-merged-drawer.png')});

    // ── 3b. PanelExternal.openLocalWindow 不帶 noopener 的取捨（TERMINAL.md §2.4 R11）──
    // 面板本身已經不再用它開終端（改成右欄 iframe），但這個出口還在、term 頁的 COOP 也還在，
    // 所以直接呼叫它量一次，把「COOP 讓 opener 是 null」這件事繼續釘住。
    // 規格上「不帶 noopener ⇒ 被開的那一頁拿得到 window.opener ⇒ 它可以把面板導走」。
    // 但 term 頁帶 Cross-Origin-Opener-Policy: same-origin，所以這裡**實際量一次**，不用推論的。
    const openUrl = TERM + '/term?id=feedbeef';
    const [popup] = await Promise.all([panel.waitForEvent('popup'),
      panel.evaluate(u => PanelExternal.openLocalWindow(u, 'term-feedbeef'), openUrl)]);
    await popup.waitForLoadState();
    assert.equal(popup.url(), openUrl);
    assert.equal(await popup.textContent('#sid'), 'feedbeef');
    const openerProbe = await popup.evaluate(() => {
      const out = {opener: window.opener === null ? 'null' : typeof window.opener};
      try { window.opener.location = 'ABOUT_TO_NAVIGATE'; out.write = 'ok'; }
      catch (e) { out.write = 'threw:' + e.name; }
      return out;
    });
    assert.equal(openerProbe.opener, 'null',
      'COOP: same-origin 讓終端頁拿不到 opener（拿得到的話 R11 就是真的風險）：' + JSON.stringify(openerProbe));
    assert.equal(openerProbe.write, 'threw:TypeError',
      '寫 opener.location 失敗的原因是 opener 根本是 null：' + JSON.stringify(openerProbe));
    await new Promise(r => setTimeout(r, 500));
    assert.ok(panel.url().startsWith(PANEL), '面板沒有被終端頁導走：' + panel.url());

    // 具名視窗重用：COOP 會把新視窗放進另一個 browsing context group，所以同名不會重用。
    // 這一條是**記錄現況**，不是主張它應該如此——換掉 COOP 兩件事會一起變（見報告）。
    await panel.evaluate(u => PanelExternal.openLocalWindow(u, 'term-feedbeef'), openUrl);
    await new Promise(r => setTimeout(r, 1500));
    assert.equal(popups.length, 2, '再開一次是新分頁（COOP 之下具名重用不成立）');
    assert.equal((await live()).spawned, before, '再點一次仍然不會自動連線');
  } finally {
    await browser.close();
    fx.stdin.end();
  }
});
