/* 頁內確認框（js/confirm.js）與外部連結唯一出口（js/external.js）的瀏覽器測試。
 *
 * 跑法：node tests/panel-confirm-browser.cjs
 *
 * 自己起一份面板（系統給的空 port，PANEL_TEST_PORT 可指定），三條隔離跟
 * panel-controls-browser.cjs 一樣：便條寫暫存檔、orch.sh 換成假腳本、追蹤目錄指到暫存。
 *
 * 這支測試要證的是「取消之後那個 API 一次都沒被呼叫」——所以每一顆按鈕都跑三遍：
 * Esc 取消、點「取消」、確認。前兩遍之後端點的呼叫數必須原地不動，不是「畫面看起來沒事」。
 * 另外驗：原生 confirm() 一次都不該再跳（頁面若還有 confirm()，dialog 事件會抓到）。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-confirm-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const orch = path.join(tmp, 'orch.sh');
fs.writeFileSync(orch, '#!/bin/bash\nprintf "%s " "$@" >> "$(dirname "$0")/argv.log"; echo >> "$(dirname "$0")/argv.log"\necho "fixture"\n',
  {mode: 0o755});

const cat = (id, name, group, extra) => Object.assign(
  {id, name, group, pose: 'typing', says: [], tokens: 1200, note: '', detail: '', stale_h: 2, risk: null,
   proc: [], respawnable: false, waking: null}, extra);
const snapshot = {at: 'UI test fixture', capacity: {busy: 1, load: 0.4, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: ['ffff0001']}, liveness_error: '',
  cats: [cat('dddd0001', '被閒置回收的交件', 'delivered', {respawnable: true}),
         cat('bbbb0001', '一般工作中', 'working', {proc: ['pid=101']})]};

/* 追蹤的 fixture：只要夠畫出兩種外部連結（動態列的「在 GitHub 開啟」、綁定清單的單號連結），
   外加一則 link 不在白名單上的——它不能變成連結。 */
const tracking = {enabled: true, interval_s: 600, next_at: '', selfcheck: {running: false, results: []},
  last_round: {finished_at: '', duration_s: 0, new_events: 0, error: ''},
  sources: {github: {configured: true, targets: 1, calls: 1, bytes: 0, ms: 1, last_ok_at: '', last_error: null}},
  bindings: {at: '', notes: [], board_age_s: 60,
    cats: {dddd0001: {name: '被閒置回收的交件', group: 'delivered', targets: ['gh:Acme/app#7']}},
    targets: [{id: 'gh:Acme/app#7', source: 'github', kind: 'pr', label: '#7',
               url: 'https://github.com/Acme/app/pull/7', cats: ['dddd0001'],
               why: {dddd0001: ['worktree 相同']}, via: {dddd0001: ['worktree']},
               baseline_at: '', last_ok: '', error: ''}]},
  unread: 1, unread_by_cat: {dddd0001: 1},
  events: [{key: 'gh:Acme/app#7:review:55', kind: 'review', head: '要求修改', label: '#7', title: 'PR 7',
            text: '請改', author: 'max', link: 'https://github.com/Acme/app/pull/7#r55',
            cats: ['dddd0001'], at: 1789108200, read: false, self: false},
           {key: 'gh:Acme/app#7:ci:abc', kind: 'ci', head: 'CI 失敗', label: '#7', title: 'PR 7',
            text: '失敗：lint', author: '', link: 'javascript:alert(1)',
            cats: ['dddd0001'], at: 1789108100, read: false, self: false}]};

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {PANEL_PORT: PORT, PANEL_HEADLESS: '1',
    PANEL_NOTES_PATH: notesPath, PANEL_ORCH_SH: orch,
    PANEL_TRACKING_DIR: path.join(tmp, 'tracking')});
  const child = spawn('python3', [path.join(ROOT, 'panel.py')], {env, stdio: ['ignore', 'pipe', 'pipe']});
  let log = '';
  child.stdout.on('data', d => { log += d; });
  child.stderr.on('data', d => { log += d; });
  return {child, log: () => log};
}
async function waitUp(server){
  for (let i = 0; i < 60; i++){
    if (server.child.exitCode !== null) throw new Error('面板起不來（多半是 port 被佔）：\n' + server.log());
    try {
      const r = await fetch(origin + '/api/notes');
      if (r.ok && (await r.json()).path === notesPath) return;
    } catch (e) { /* 還沒起來 */ }
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('15 秒內沒等到「我們自己的」面板：\n' + server.log());
}
const notesOnDisk = () => fs.existsSync(notesPath) ? JSON.parse(fs.readFileSync(notesPath, 'utf8')) : {};

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  try {
    await waitUp(server);
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [], native = [], calls = [];
    page.on('pageerror', e => errors.push(e.message));
    /* 原生對話框一律記下來並「取消」。改完之後這個陣列必須是空的；
       要是哪裡還留著 confirm()，它會在這裡現形，而不是靜悄悄地被 accept 掉。 */
    page.on('dialog', d => { native.push(d.type() + ':' + d.message()); d.dismiss(); });
    page.on('request', r => {
      const p = new URL(r.url()).pathname;
      if (/^\/api\/(respawn|stop|close|note\/delete|restore\/run)$/.test(p)) calls.push(p);
    });
    const countOf = p => calls.filter(x => x === p).length;

    let stopBody = null;
    await page.route('**/api/state', r => r.fulfill({json: snapshot}));
    await page.route('**/api/tracking', r => r.fulfill({json: tracking}));
    await page.route('**/api/stop', r => {
      stopBody = r.request().postDataJSON();
      r.fulfill({json: {ok: true, message: '已停止（fixture）'}});
    });
    await page.goto(origin + '/');
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 2);

    /* ── 共用的小工具 ───────────────────────────────────────── */
    const isOpen = () => page.evaluate(() => !!(document.getElementById('panel-confirm') || {}).open);
    const waitOpen = () => page.waitForFunction(() => (document.getElementById('panel-confirm') || {}).open === true);
    const waitClosed = () => page.waitForFunction(() => (document.getElementById('panel-confirm') || {}).open === false);
    const activeId = () => page.evaluate(() => document.activeElement && document.activeElement.id);
    /* 取消之後再等一拍：如果有「取消了還是送出」的路徑，請求會在這段時間內出現。 */
    const settleWait = () => page.waitForTimeout(400);

    /* 一顆按鈕跑三遍：Esc 取消、點「取消」、確認。前兩遍端點呼叫數必須不變。 */
    async function threeWays(name, endpoint, trigger, opts){
      opts = opts || {};
      const before = countOf(endpoint);

      await trigger();
      await waitOpen();
      assert.equal(await page.locator('#panel-confirm .pc-go.danger').count(), 1, name + '：危險動作的確認鈕要標成 danger');
      assert.equal(await activeId(), 'pc-go', name + '：開起來焦點就在確認鈕上（Enter 才等於確認）');
      await page.keyboard.press('Escape');
      await waitClosed();
      await settleWait();
      assert.equal(countOf(endpoint), before, name + '：Esc 取消之後 ' + endpoint + ' 一次都不該被呼叫');
      if (opts.triggerId) {
        assert.equal(await activeId(), opts.triggerId, name + '：關閉後焦點要回到觸發的按鈕');
      }

      await trigger();
      await waitOpen();
      await page.click('#pc-cancel');
      await waitClosed();
      await settleWait();
      assert.equal(countOf(endpoint), before, name + '：點「取消」之後 ' + endpoint + ' 一次都不該被呼叫');
      if (opts.afterCancel) await opts.afterCancel();

      await trigger();
      await waitOpen();
      await page.keyboard.press('Enter');                 // Enter 確認
      await waitClosed();
      for (let i = 0; i < 50 && countOf(endpoint) === before; i++) await page.waitForTimeout(100);
      assert.equal(countOf(endpoint), before + 1, name + '：確認之後 ' + endpoint + ' 要被呼叫一次');
    }

    const openById = async id => {
      await page.evaluate(i => openDetail(window.__last.cats.find(k => k.id === i)), id);
      await page.waitForTimeout(300);
    };

    /* ── ① 叫回 ─────────────────────────────────────────────
       順便在這裡驗焦點鎖與文案（其餘四處共用同一個 PanelConfirm，不重複驗）。 */
    await openById('dddd0001');
    await page.click('#d-respawn');
    await waitOpen();
    assert.match(await page.textContent('#pc-body'), /要叫回「被閒置回收的交件」嗎？/);
    assert.match(await page.textContent('#pc-body'), /跟牠說話/, '換行的第二段也要在（不是被截掉）');
    assert.equal(await page.textContent('#pc-go'), '叫回');
    assert.equal(await page.textContent('#pc-cancel'), '取消');
    // 焦點鎖：一直 Tab 也只會在這兩顆之間繞，不會跑到外面的按鈕
    for (let i = 0; i < 6; i++){
      await page.keyboard.press('Tab');
      const id = await activeId();
      assert.ok(id === 'pc-go' || id === 'pc-cancel', '焦點鎖：Tab 第 ' + (i + 1) + ' 次跑到 ' + id);
    }
    for (let i = 0; i < 4; i++){
      await page.keyboard.press('Shift+Tab');
      const id = await activeId();
      assert.ok(id === 'pc-go' || id === 'pc-cancel', '焦點鎖：Shift+Tab 跑到 ' + id);
    }
    // 焦點被程式移到對話框外面也要拉回來
    await page.evaluate(() => document.getElementById('d-respawn').focus());
    await page.keyboard.press('Tab');
    assert.ok(['pc-go', 'pc-cancel'].includes(await activeId()), '焦點跑到外面時 Tab 要拉回對話框');
    await page.keyboard.press('Escape');
    await waitClosed();
    assert.equal(await activeId(), 'd-respawn', '關閉後焦點回到「叫回」按鈕');

    await page.route('**/api/respawn', r => r.fulfill({json: {ok: true, rc: 0, command: 'orch.sh --respawn dddd0001', message: 'fixture'}}));
    await threeWays('叫回', '/api/respawn', () => page.click('#d-respawn'), {triggerId: 'd-respawn'});
    /* Enter 確認不能只靠「焦點剛好在按鈕上」——那是瀏覽器自己的按鈕行為，
       焦點被移走（或在 WebKit 裡本來就沒給按鈕）時就沒了。這一條專門測那個情況。 */
    const beforeEnter = countOf('/api/respawn');
    await page.click('#d-respawn');
    await waitOpen();
    await page.evaluate(() => document.activeElement && document.activeElement.blur());
    await page.keyboard.press('Enter');
    await waitClosed();
    for (let i = 0; i < 50 && countOf('/api/respawn') === beforeEnter; i++) await page.waitForTimeout(100);
    assert.equal(countOf('/api/respawn'), beforeEnter + 1, '焦點不在按鈕上時 Enter 也要確認');
    // 只檢查（dry run）那一條沒有確認框，行為跟以前一樣
    const beforeCheck = countOf('/api/respawn');
    await page.click('#d-respawn-check');
    for (let i = 0; i < 30 && countOf('/api/respawn') === beforeCheck; i++) await page.waitForTimeout(100);
    assert.equal(countOf('/api/respawn'), beforeCheck + 1, '「只檢查」不該多一個確認框');
    assert.equal(await isOpen(), false);

    /* ── ② 停止 session ─────────────────────────────────────── */
    await threeWays('停止', '/api/stop', () => page.click('#d-stop'), {triggerId: 'd-stop'});
    assert.equal(countOf('/api/close'), 0, '「標記結案」沒有確認框，而且全程沒被按到');

    /* 確認框是非同步的：等人按確定的期間換了貓，停的還是按下當下那一支。
       同步的 confirm() 沒有這個時間差，改成非同步才有——所以要有測試釘住。 */
    stopBody = null;
    await page.click('#d-stop');                                  // 現在停的是 dddd0001
    await waitOpen();
    await page.evaluate(() => openDetail(window.__last.cats.find(k => k.id === 'bbbb0001')));
    await page.click('#pc-go');
    for (let i = 0; i < 50 && !stopBody; i++) await page.waitForTimeout(100);
    assert.deepEqual(stopBody, {id: 'dddd0001'}, '確認期間換了貓，停的還是原本那一支');
    await openById('dddd0001');

    /* ── ③ 側欄刪便條：取消時檔案裡的便條要還在 ─────────────── */
    await page.fill('#d-memo', '取消時這行必須還在');
    await page.locator('#d-memo').blur();
    await page.waitForFunction(() => /^已存/.test(document.getElementById('d-memo-status').textContent));
    assert.equal(notesOnDisk().dddd0001.text, '取消時這行必須還在');
    await threeWays('刪便條（側欄）', '/api/note/delete', () => page.click('#d-memo-delete'), {
      triggerId: 'd-memo-delete',
      afterCancel: async () => {
        assert.equal(notesOnDisk().dddd0001.text, '取消時這行必須還在', '取消之後便條不能被刪掉');
      }});
    await page.waitForFunction(() => document.getElementById('d-memo-status').textContent === '已刪除');
    assert.equal(notesOnDisk().dddd0001, undefined, '確認之後便條真的不見了');

    /* ── ④ 不在名單上的便條 ─────────────────────────────────── */
    await page.evaluate(() => fetch('/api/note', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
      body: JSON.stringify({id: 'ffff0001', text: '這支已經 rm 了'})}));
    await openById('bbbb0001');                       // 任一次 show() 都會重讀便條
    await page.evaluate(() => { closeDetail(); setView('list'); });   // 孤兒便條在任務列表那一頁
    await page.waitForFunction(() => !document.getElementById('orphan-notes').hidden);
    await page.click('#orphan-notes summary');
    await threeWays('刪便條（孤兒）', '/api/note/delete',
      () => page.click('[data-orphan-delete="ffff0001"]'), {
        afterCancel: async () => {
          assert.equal(notesOnDisk().ffff0001.text, '這支已經 rm 了', '取消之後孤兒便條不能被刪掉');
          assert.equal(await page.locator('[data-orphan-delete="ffff0001"]').count(), 1, '取消之後那一列還在');
        }});
    await page.waitForFunction(() => document.getElementById('orphan-notes').hidden);
    assert.equal(notesOnDisk().ffff0001, undefined);

    /* ── ⑤ 全部復原的執行：確認框開在另一個 modal <dialog> 之上 ── */
    const rItem = (id, category, label, action) => ({id, name: '復原測試 ' + id, state: 'working',
      category, label, action, burns_tokens: category === 'disconnected', reasons: [label],
      evidence: {daemon_reason: '', timeline_last: 'working', proc_signals: [], transcript_age_s: 1800}});
    let planHash = 'a'.repeat(64);
    await page.route('**/api/restore/preview', r => r.fulfill({json: {
      plan_hash: planHash, at: Date.now() / 1000, ttl_s: 600, errors: [],
      counts: {idle_retired: 1, disconnected: 1},
      items: [rItem('bbbb1001', 'idle_retired', '被閒置回收', 'respawn'),
              rItem('cccc1001', 'disconnected', '中途斷線', 'wake')]}}));
    await page.route('**/api/restore/run', r => r.fulfill({json: {ok: true, job: 'jobtest1', rejected: []}}));
    await page.route('**/api/restore/job*', r => r.fulfill({json: {state: 'finished', rejected: [], items: [
      {id: 'bbbb1001', action: 'respawn', status: 'done', rc: 0, command: 'orch.sh --respawn bbbb1001', message: '✅'}]}}));
    await page.click('#restore-open');
    await page.waitForSelector('#restore-groups [data-group="disconnected"] .restore-row');
    assert.ok(await page.$eval('#restore-dialog', el => Math.abs(el.getBoundingClientRect().left) <= 1),
      '全部復原要從左側開啟');
    await threeWays('全部復原的執行', '/api/restore/run', () => page.click('#restore-run'), {triggerId: 'restore-run'});
    await page.waitForFunction(() => /這一批跑完/.test(document.getElementById('restore-summary').textContent));

    /* 同一個時間差：等人按確定的期間重新預覽過，那份勾選已經不是畫面上的東西了，不准送出。 */
    const beforeRun = countOf('/api/restore/run');
    await page.click('#restore-refresh');
    await page.waitForFunction(() => document.getElementById('restore-run').disabled === false);
    await page.click('#restore-run');
    await waitOpen();
    planHash = 'b'.repeat(64);
    await page.evaluate(() => document.getElementById('restore-refresh').click());
    await page.waitForFunction(() => (document.getElementById('panel-confirm') || {}).open === true);
    await page.click('#pc-go');
    await waitClosed();
    await settleWait();
    assert.equal(countOf('/api/restore/run'), beforeRun, '確認期間重新預覽過就不該送出');
    assert.match(await page.textContent('#restore-errors'), /預覽在你確認的期間更新過了/);
    await page.click('#restore-close');

    /* ── ⑥ 外部連結：全部走 PanelExternal.open，一個新分頁都不是自己開的 ── */
    await page.evaluate(() => {
      window.__opened = [];
      window.__viaExternal = 0;
      /* 兩層都記：window.open 記「開了幾個新分頁」，PanelExternal.open 記「有幾個走了那個出口」。
         兩邊對不起來就代表有人繞過去直接開——那正是 Tauri 會靜默失效的寫法。 */
      const real = PanelExternal.open;
      PanelExternal.open = function (u) { window.__viaExternal++; return real.call(PanelExternal, u); };
      window.open = function(){ window.__opened.push(Array.prototype.slice.call(arguments)); return null; };
    });
    const opened = () => page.evaluate(() => window.__opened.slice());

    // (a) 素材搜尋（原本是直接 window.open）
    await page.click('#world-toggle');
    assert.ok(await page.$eval('#world-controls', el => Math.abs(el.getBoundingClientRect().left) <= 1),
      '世界設定要從左側開啟');
    await page.click('#world-controls details:has(#resource-search) > summary');
    await page.fill('#resource-query', 'cat sprite');
    await page.locator('#resource-search button[type=submit]').click();
    let got = await opened();
    assert.equal(got.length, 1, '素材搜尋要開一個');
    assert.match(got[0][0], /^https:\/\/kenney\.nl\/assets\?s=cat\+sprite$/);
    assert.deepEqual(got[0].slice(1), ['_blank', 'noopener,noreferrer'], '新分頁的參數不變');
    await page.click('#settings-cancel');

    // (b) 迷你 markdown 的連結：標上 data-external，屬性沒有放寬
    const mdOut = await page.evaluate(() => md('看 [PR](https://github.com/Acme/app/pull/7) 這裡'));
    assert.match(mdOut, /<a href="https:\/\/github\.com\/Acme\/app\/pull\/7" target="_blank" rel="noopener noreferrer" data-external>PR<\/a>/);

    // (c) 任務動態裡的兩種連結：點下去走 open()，頁面不會跳走
    const url0 = page.url();
    const workBeforeFeed = await page.evaluate(() => {
      const rect = id => document.querySelector(id).getBoundingClientRect();
      const s = rect('.focus-view'), rt = rect('#right-term');
      return {stageLeft:s.left, stageWidth:s.width, rtLeft:rt.left, rtWidth:rt.width};
    });
    await page.click('#trk-open');
    await page.waitForSelector('#tracking-dialog[open]');
    /* 2026-09-17：動態改成右側 overlay。開啟前後舞台與 terminal 幾何必須完全不動，
       抽屜疊在第二列最右側，不能再增加第三欄擠壓工作區。 */
    const feedBox = await page.evaluate(() => {
      const f = document.getElementById('tracking-dialog').getBoundingClientRect();
      const rt = document.getElementById('right-term').getBoundingClientRect();
      const s = document.querySelector('.focus-view').getBoundingClientRect();
      const q = document.getElementById('queue').getBoundingClientRect();
      const work = document.querySelector('.work-layout').getBoundingClientRect();
      const hit = document.elementFromPoint(f.left + f.width / 2, f.top + 20);
      return {fLeft:f.left, fRight:f.right, fTop:f.top, fBottom:f.bottom,
        stageLeft:s.left, stageWidth:s.width, rtLeft:rt.left, rtRight:rt.right, rtWidth:rt.width,
        queueBottom:q.bottom, queueHeight:q.height, workTop:work.top, workRight:work.right, workBottom:work.bottom,
        overlayHit:!!hit && document.getElementById('tracking-dialog').contains(hit)};
    });
    assert.deepEqual(
      [feedBox.stageLeft, feedBox.stageWidth, feedBox.rtLeft, feedBox.rtWidth].map(Math.round),
      [workBeforeFeed.stageLeft, workBeforeFeed.stageWidth, workBeforeFeed.rtLeft, workBeforeFeed.rtWidth].map(Math.round),
      '開動態不能改變 Focus Space 或 terminal 的位置與寬度');
    const expectedFeedTop = feedBox.queueHeight ? feedBox.queueBottom : feedBox.workTop;
    assert.ok(Math.abs(feedBox.fRight - feedBox.workRight) <= 2 && Math.abs(feedBox.fTop - expectedFeedTop) <= 2
      && Math.abs(feedBox.fBottom - feedBox.workBottom) <= 2 && feedBox.fLeft < feedBox.rtRight && feedBox.overlayHit,
      '任務動態要浮在第二列最右側、蓋在原畫面上層：' + JSON.stringify(feedBox));
    await page.waitForFunction(() => document.querySelectorAll('#trk-body .trk-ev').length > 0);
    assert.equal(await page.locator('#trk-body a[href^="javascript:"]').count(), 0, '白名單維持現狀：不是 clickup／github 的連結不變成 <a>');
    const links = page.locator('#trk-body a[data-external]');
    assert.ok(await links.count() >= 1, '動態列的「在 GitHub 開啟」要有 data-external');
    await links.first().click();
    got = await opened();
    assert.equal(got.length, 2, '點外部連結要走 PanelExternal.open');
    assert.equal(got[1][0], 'https://github.com/Acme/app/pull/7#r55');
    assert.deepEqual(got[1].slice(1), ['_blank', 'noopener,noreferrer']);
    assert.equal(page.url(), url0, '外部連結不能把面板本身導走');
    // 綁定清單那一種連結（bindingItem）是另一段程式，要分開驗
    await page.click('#trk-binds > summary');
    const bind = page.locator('#trk-binds .trk-bind a[data-external]');
    assert.equal(await bind.count(), 1, '綁定清單的單號連結也要有 data-external');
    await bind.first().click();
    got = await opened();
    assert.equal(got.length, 3);
    assert.equal(got[2][0], 'https://github.com/Acme/app/pull/7');
    assert.equal(page.url(), url0);
    await page.click('#trk-close');

    // 三個 UI 入口都必須經過那個唯一的出口，一個都不能自己 window.open
    const exits = await page.evaluate(() => ({via: window.__viaExternal, opened: window.__opened.length}));
    assert.deepEqual(exits, {via: 3, opened: 3}, '三個新分頁都要經過 PanelExternal.open，沒有第二個出口');

    // (d) open() 本身：不是 http/https 就什麼都不做（不放寬，也不偷偷導去別的地方）
    const guard = await page.evaluate(() => {
      const n = window.__opened.length;
      const bad = ['javascript:alert(1)', 'data:text/html,x', 'file:///etc/passwd', '', null].map(u => PanelExternal.open(u));
      return {bad, grew: window.__opened.length - n, good: PanelExternal.open('https://github.com/a/b')};
    });
    assert.deepEqual(guard.bad, [false, false, false, false, false], '非 http(s) 一律不開');
    assert.equal(guard.grew, 0, '非 http(s) 連 window.open 都不該碰到');
    assert.equal(guard.good, true);

    /* (e) openLocalWindow()：本機自家服務的具名視窗。
       這條是給還沒合併的終端機分支用的（openTerm 開 127.0.0.1:<TERM_PORT>）。
       兩個關鍵：具名（同名再點是切回那一頁，不是開第二條 PTY）、
       **不能帶 noopener**（帶了具名重用就失效）。 */
    const local = await page.evaluate(() => {
      window.__opened = [];
      const calls = {
        term: PanelExternal.openLocalWindow('http://127.0.0.1:8788/term?id=abcdef12', 'term-abcdef12'),
        again: PanelExternal.openLocalWindow('http://127.0.0.1:8788/term?id=abcdef12', 'term-abcdef12'),
        localhost: PanelExternal.openLocalWindow('http://localhost:9999/term', 'term-x'),
        sameHost: PanelExternal.openLocalWindow(location.origin + '/term', 'term-y'),
      };
      const rejected = {
        otherHost: PanelExternal.openLocalWindow('http://evil.example/term', 'term-z'),
        publicIp: PanelExternal.openLocalWindow('http://8.8.8.8:8788/term', 'term-z'),
        scheme: PanelExternal.openLocalWindow('javascript:alert(1)', 'term-z'),
        noName: PanelExternal.openLocalWindow('http://127.0.0.1:8788/term', ''),
        spaceName: PanelExternal.openLocalWindow('http://127.0.0.1:8788/term', 'term x'),
        commaName: PanelExternal.openLocalWindow('http://127.0.0.1:8788/term', 'term,noopener'),
      };
      return {calls, rejected, opened: window.__opened.slice()};
    });
    assert.deepEqual(local.calls, {term: true, again: true, localhost: true, sameHost: true},
      '本機的 host（127.0.0.1／localhost／同 hostname）都要開得起來，port 不限');
    assert.deepEqual(local.rejected,
      {otherHost: false, publicIp: false, scheme: false, noName: false, spaceName: false, commaName: false},
      'openLocalWindow 只准開本機，而且一定要有合法的視窗名稱');
    assert.equal(local.opened.length, 4, '被拒絕的那六個連 window.open 都不該碰到');
    assert.deepEqual(local.opened[0], ['http://127.0.0.1:8788/term?id=abcdef12', 'term-abcdef12'],
      '具名視窗：第二個參數是名稱，而且**沒有第三個參數**（帶了 noopener 具名重用就失效）');
    assert.equal(local.opened[1][1], 'term-abcdef12', '同一支 session 再點一次用同一個名字');

    /* ── ⑦ 收尾 ─────────────────────────────────────────────── */
    assert.deepEqual(native, [],'不該再有任何原生 confirm()／alert()／prompt()');
    assert.deepEqual(errors, []);
    console.log('PASS: 5 confirm sites cancel→no API call / confirm→API called, Esc+Enter+focus trap+focus return, '
      + 'nested modal over #restore-dialog, external links all via PanelExternal.open, allowlist unchanged, '
      + 'openLocalWindow named-window + local-host-only + no noopener, no native dialogs.');
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
