/* respawn 按鈕／背景喚醒／便條紙的瀏覽器測試。
 *
 * 跑法：node tests/panel-controls-browser.cjs
 *
 * 自己起一份面板（系統給的空 port，PANEL_TEST_PORT 可指定），並確認回應的真的是它（見 waitUp）。三條隔離：
 *   - PANEL_NOTES_PATH 指到暫存目錄——真的 ~/.claude/panel-notes.json 一次都不寫
 *   - PANEL_ORCH_SH 換成假腳本——真的 orch.sh --respawn 一次都不跑
 *   - /api/state 用固定的假 session 回應——不依賴、也不動任何真的 session
 * /api/note、/api/notes、/api/respawn 走真的後端（打到假腳本與暫存檔）。
 * 截圖寫到 docs/shots/orch-controls-*.png。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const net = require('node:net');

const ROOT = path.dirname(__dirname);
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';
const shots = path.join(ROOT, 'docs', 'shots');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-controls-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const orch = path.join(tmp, 'orch.sh');
const REFUSAL = '拒絕：dddd0001 最後退場原因是「settled:0」，不是閒置回收。 確定要叫回就加 --force。';
fs.writeFileSync(orch, [
  '#!/bin/bash',
  'printf "%s " "$@" >> "$(dirname "$0")/argv.log"; echo >> "$(dirname "$0")/argv.log"',
  'if [ "${3:-}" = "--dry-run" ]; then echo "DRY_RUN：檢查全數通過，會執行 `claude respawn $2`（fixture）"; exit 0; fi',
  'echo "' + REFUSAL + '" >&2; exit 2', ''].join('\n'), {mode: 0o755});

/* claude rm 也換成假的：就算守門壞了，這支測試也刪不到任何真的 session。 */
const fakeClaude = path.join(tmp, 'claude');
fs.writeFileSync(fakeClaude, '#!/bin/bash\nprintf "%s " "$@" >> "$(dirname "$0")/claude-argv.log"\necho removed\n', {mode: 0o755});

const WAKE = {via: 'ps', age_s: null, why: '行程表裡有 claude --resume 在跑這一支'};
const cat = (id, name, group, pose, extra) => Object.assign(
  {id, name, group, pose, says: [], tokens: 1200, note: '', detail: '', stale_h: 2, risk: null,
   proc: [], respawnable: false, waking: null}, extra);
const snapshot = {at: 'UI test fixture', capacity: {busy: 2, load: 0.4, awaiting: 1, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: ['ffff0001']}, liveness_error: '',
  cats: [
    cat('aaaa0001', '背景喚醒中的那支', 'working', 'typing',
        {waking: WAKE, proc: ['背景喚醒中（' + WAKE.why + '）'], note: '背景喚醒中，正在工作（registry 仍記 stopped）：' + WAKE.why}),
    cat('bbbb0001', '一般工作中', 'working', 'typing', {proc: ['pid=101']}),
    cat('dddd0001', '被閒置回收的交件', 'delivered', 'deliver', {respawnable: true}),
    cat('eeee0001', '還有行程的提問', 'waiting', 'hand', {proc: ['pid=4242']}),
    cat('cccc0001', '已結案的那支', 'closed', 'archive', {respawnable: true}),
  ]};

/* 埠號用系統給的空 port。2026-09-11 踩過：寫死 8811 時，別的 worker 的面板在測試中途
   佔了同一個 port，我們的伺服器 bind 失敗、測試卻打到別人的面板上——而且照樣「通過」。 */
function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {PANEL_PORT: PORT, PANEL_HEADLESS: '1',
    PANEL_NOTES_PATH: notesPath, PANEL_ORCH_SH: orch, PANEL_CLAUDE_BIN: fakeClaude,
    // 任務追蹤也指到暫存目錄：不然會讀到 Leon 真的 ~/.cat-cafe-panel/tracking（已開啟），截圖跟著真資料變
    PANEL_TRACKING_DIR: path.join(path.dirname(notesPath), 'tracking')});
  const child = spawn('python3', [path.join(ROOT, 'panel.py')], {env, stdio: ['ignore', 'pipe', 'pipe']});
  let log = '';
  child.stdout.on('data', d => { log += d; });
  child.stderr.on('data', d => { log += d; });
  return {child, log: () => log};
}
/* 「有東西回應」不等於「是我們起的那一份」：還要子行程活著、而且回報的便條路徑是我們給的。 */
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
const openById = async (page, id) => {
  await page.evaluate(id => openDetail(window.__last.cats.find(k => k.id === id)), id);
  await page.waitForTimeout(300);          // 側欄滑入動畫 .18s，截圖前等它停
};

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  try {
    await waitUp(server);
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [], claudeCalls = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (/\/api\/(tell|wake|attach|stop|close)\b/.test(r.url())) claudeCalls.push(r.url()); });
    /* 確認框已經改成頁內的 <dialog>（js/confirm.js）。原生對話框一個都不該再出現——
       記下來、一律取消，收尾時斷言是空的。 */
    const native = [];
    page.on('dialog', d => { native.push(d.type() + ':' + d.message()); d.dismiss(); });
    const okConfirm = async () => {
      await page.waitForFunction(() => (document.getElementById('panel-confirm') || {}).open === true);
      await page.click('#pc-go');
      await page.waitForFunction(() => (document.getElementById('panel-confirm') || {}).open === false);
    };
    await page.route('**/api/state', route => route.fulfill({json: snapshot}));
    await page.goto(origin + '/?view=focus');   // 首頁改成「未結案」（A-2）；這支測的是舞台
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 5);

    // ── 背景喚醒：場上 ⏰、佇列與列表標出來 ──
    await page.waitForSelector('#cats [data-id="aaaa0001"] .mark');
    assert.equal(await page.textContent('#cats [data-id="aaaa0001"] .mark'), '⏰');
    assert.equal(await page.locator('#cats [data-id="bbbb0001"] .mark').count(), 0, '一般工作中的不掛 ⏰');
    assert.match(await page.textContent('[data-queue-id="aaaa0001"] .queue-badge'), /背景喚醒/);
    await openById(page, 'aaaa0001');
    assert.match(await page.textContent('#d-meta'), /在工作（背景喚醒）/);
    assert.match(await page.textContent('#d-how'), /沒有驗證過/);
    assert.equal(await page.isVisible('#d-respawn-box'), false, '背景喚醒中不能給叫回');

    // ── 叫回按鈕：只在 respawnable 出現 ──
    await openById(page, 'bbbb0001');
    assert.equal(await page.isVisible('#d-respawn-box'), false);
    await openById(page, 'eeee0001');
    assert.equal(await page.isVisible('#d-respawn-box'), false);
    assert.match(await page.textContent('#d-proc'), /pid=4242/);
    await openById(page, 'dddd0001');
    assert.equal(await page.isVisible('#d-respawn-box'), true);
    assert.equal(await page.isVisible('#d-proc'), false);
    assert.equal(await page.locator('#detail button', {hasText: /force/i}).count(), 0, '不准有 --force 按鈕');

    await page.click('#d-respawn-check');
    await page.waitForFunction(() => !document.getElementById('d-respawn-out').hidden);
    assert.match(await page.textContent('#d-respawn-out'), /^DRY_RUN：檢查全數通過/);
    assert.match(await page.textContent('#d-respawn-meta'), /orch\.sh --respawn dddd0001 --dry-run → rc=0/);
    await page.click('#d-respawn');
    await okConfirm();
    await page.waitForFunction(() => /rc=2/.test(document.getElementById('d-respawn-meta').textContent));
    assert.equal(await page.textContent('#d-respawn-out'), REFUSAL, '拒絕訊息必須原文照給');
    const argv = fs.readFileSync(path.join(tmp, 'argv.log'), 'utf8').trim().split('\n').map(s => s.trim());
    assert.deepEqual(argv, ['--respawn dddd0001 --dry-run', '--respawn dddd0001'], '固定 argv，沒有別的 token');
    await page.screenshot({path: path.join(shots, 'orch-controls-respawn.png')});

    // ── 便條：停打 1 秒自動存、寫到暫存檔、不打任何會碰 session 的端點 ──
    await page.fill('#d-memo', '明天問 PM：G1 要不要開單');
    await page.waitForFunction(() => /^已存/.test(document.getElementById('d-memo-status').textContent), null, {timeout: 5000});
    assert.equal(notesOnDisk().dddd0001.text, '明天問 PM：G1 要不要開單');
    assert.match(await page.textContent('#d-memo-path'), /panel-controls-browser-/, '側欄要寫實際路徑');

    // 打字途中直接點另一支（真的點列表）：A 的字要存在 A，B 的框要是空的
    await page.click('#d-memo');
    await page.keyboard.type('／補：先看 CI');
    await page.evaluate(() => setView('list'));
    await page.click('[data-work-id="cccc0001"]');
    await page.waitForFunction(() => document.getElementById('d-name').textContent === '已結案的那支');
    assert.equal(await page.inputValue('#d-memo'), '');
    for (let i = 0; i < 20 && !/先看 CI/.test((notesOnDisk().dddd0001 || {}).text || ''); i++) await page.waitForTimeout(100);
    assert.equal(notesOnDisk().dddd0001.text, '明天問 PM：G1 要不要開單／補：先看 CI');
    assert.equal(notesOnDisk().cccc0001, undefined);

    // 已結案的也寫得了、看得到；失焦就存（不等 1 秒）
    await page.fill('#d-memo', '結案了但 PR 還沒 merge');
    await page.locator('#d-memo').blur();
    await page.waitForFunction(() => /^已存/.test(document.getElementById('d-memo-status').textContent));
    assert.equal(notesOnDisk().cccc0001.text, '結案了但 PR 還沒 merge');

    // 超過 4096 bytes：不送、不截斷，舊的留著
    await page.fill('#d-memo', '字'.repeat(1366));
    await page.waitForTimeout(1300);
    assert.match(await page.textContent('#d-memo-status'), /超過 4096 bytes/);
    assert.match(await page.textContent('#d-memo-bytes'), /4098 \/ 4096/);
    assert.equal(notesOnDisk().cccc0001.text, '結案了但 PR 還沒 merge');
    await page.fill('#d-memo', '結案了但 PR 還沒 merge');
    await page.locator('#d-memo').blur();
    await page.waitForFunction(() => /^已存/.test(document.getElementById('d-memo-status').textContent));

    // 重新整理之後還在
    await page.reload();
    await page.waitForFunction(() => window.__last && window.__last.cats.length === 5);
    await openById(page, 'dddd0001');
    await page.waitForFunction(() => document.getElementById('d-memo').value.includes('先看 CI'));
    await page.screenshot({path: path.join(shots, 'orch-controls-memo.png')});

    // ── D：側欄直接刪除 ──
    assert.equal(await page.isVisible('#d-memo-delete'), true);
    await page.click('#d-memo-delete');
    await okConfirm();
    await page.waitForFunction(() => document.getElementById('d-memo-status').textContent === '已刪除');
    assert.equal(await page.inputValue('#d-memo'), '');
    assert.equal(notesOnDisk().dddd0001, undefined);
    assert.equal(await page.isVisible('#d-memo-delete'), false);

    // ── 不在名單上的便條：session 被 claude rm 了，便條還在，而且在面板上看得到、刪得掉 ──
    await page.evaluate(() => fetch('/api/note', {method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Panel-Token': TOKEN},
      body: JSON.stringify({id: 'ffff0001', text: '這支已經 rm 了，但 PR #12 還要追'})}));
    await page.evaluate(() => { closeDetail(); setView('list'); });
    await openById(page, 'bbbb0001');                 // 任一次 show() 都會重讀便條
    await page.evaluate(() => closeDetail());
    await page.waitForFunction(() => !document.getElementById('orphan-notes').hidden);
    await page.click('#orphan-notes summary');
    assert.equal(await page.textContent('#orphan-count'), '1');
    assert.match(await page.textContent('#orphan-list'), /claude rm/);
    assert.match(await page.textContent('#orphan-list pre'), /PR #12 還要追/);
    await page.screenshot({path: path.join(shots, 'orch-controls-orphans.png')});
    await page.click('[data-orphan-delete="ffff0001"]');
    await okConfirm();
    await page.waitForFunction(() => document.getElementById('orphan-notes').hidden);
    assert.equal(notesOnDisk().ffff0001, undefined);
    await page.evaluate(() => setView('focus'));

    assert.deepEqual(claudeCalls, [], '便條與叫回不該打到 tell/wake/attach/stop/close');
    await page.evaluate(() => closeDetail());
    await page.evaluate(() => setView('focus'));
    await page.screenshot({path: path.join(shots, 'orch-controls-waking.png')});

    // ── 粗框撞色（neo）主題：同一組元件換 token，不另起樣式 ──
    await page.click('#world-toggle');
    await page.check('[name="world-theme"][value="neo"]');
    await page.click('#settings-apply');
    await page.waitForFunction(() => document.body.dataset.skin !== 'pocket');
    await openById(page, 'dddd0001');
    await page.locator('#d-respawn-box').scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(shots, 'orch-controls-neo.png')});

    // 合併了但 panel.py 沒重啟（panel.html 會熱重讀、後端不會）：要講人話，不是 undefined
    await page.route('**/api/note', r => r.fulfill({status: 404, json: {error: 'not found'}}));
    await page.fill('#d-memo', '後端是舊版的時候');
    await page.locator('#d-memo').blur();
    await page.waitForFunction(() => /還沒重啟/.test(document.getElementById('d-memo-status').textContent));
    assert.match(await page.textContent('#d-memo-status'), /^沒存到：not found（面板後端可能還沒重啟到新版）$/);
    await page.unroute('**/api/note');
    await page.fill('#d-memo', '明天問 PM：G1 要不要開單／補：先看 CI');
    await page.locator('#d-memo').blur();
    await page.waitForFunction(() => /^已存/.test(document.getElementById('d-memo-status').textContent));
    await page.evaluate(() => closeDetail());

    // ── 刪除 session（claude rm）：打字確認才解鎖，伺服器的拒絕原文照給 ──
    await openById(page, 'dddd0001');
    assert.equal(await page.isVisible('#d-rm-confirm'), false, '預設收起來');
    await page.click('#d-rm summary');
    assert.equal(await page.textContent('#d-rm-id'), 'dddd0001');
    assert.equal(await page.isDisabled('#d-rm-go'), true);
    await page.fill('#d-rm-confirm', 'DDDD0001');
    assert.equal(await page.isDisabled('#d-rm-go'), true, '大小寫不同也不算');
    await page.fill('#d-rm-confirm', 'dddd0001');
    assert.equal(await page.isDisabled('#d-rm-go'), false);
    // 真的打後端：fixture 的 id 不在 claude agents 裡，伺服器要擋下並講原因（不是前端自己判斷）
    await page.click('#d-rm-go');
    await page.waitForFunction(() => !document.getElementById('d-rm-out').hidden, null, {timeout: 60000});
    assert.match(await page.textContent('#d-rm-out'), /^拒絕：claude agents --all 查無 dddd0001/);
    assert.match(await page.textContent('#d-rm-meta'), /被守門擋下/);
    assert.equal(fs.existsSync(path.join(tmp, 'claude-argv.log')), false, '被擋下就不該執行 claude');
    await page.locator('#d-rm').scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(shots, 'orch-controls-rm.png')});
    // 成功路徑（後端用 route 模擬）：顯示 rc 與原文、清空確認框、重新整理板子
    await page.route('**/api/rm', r => r.fulfill({json: {ok: true, rc: 0, command: 'claude rm dddd0001',
      message: '已刪除 dddd0001（claude agents 已查不到它）。'}}));
    await page.fill('#d-rm-confirm', 'dddd0001');
    await page.click('#d-rm-go');
    await page.waitForFunction(() => /rc=0/.test(document.getElementById('d-rm-meta').textContent));
    assert.equal(await page.inputValue('#d-rm-confirm'), '');
    assert.equal(await page.isDisabled('#d-rm-go'), true);
    await page.unroute('**/api/rm');
    await page.evaluate(() => closeDetail());

    // ── 全部復原：預覽 → 勾選（wake 最多 4）→ 執行 → 逐支結果。後端在 python 測試驗，這裡驗畫面 ──
    const rItem = (id, category, label, action, extra) => Object.assign({id, name: '復原測試 ' + id, state: 'working',
      category, label, action, burns_tokens: category === 'disconnected', reasons: [label + '的理由'],
      evidence: {daemon_reason: '', timeline_last: 'working', proc_signals: [], transcript_age_s: 1800}}, extra);
    const pv = {plan_hash: 'a'.repeat(64), at: Date.now() / 1000, ttl_s: 600, errors: [],
      counts: {display_mismatch: 1, idle_retired: 2, disconnected: 5, undetermined: 1, normal: 1},
      items: [rItem('aaaa1001', 'display_mismatch', '顯示不實', null),
              rItem('bbbb1001', 'idle_retired', '被閒置回收', 'respawn', {evidence: {daemon_reason: 'retire:idle-prompt'}}),
              rItem('bbbb1002', 'idle_retired', '被閒置回收', 'respawn', {state: 'stopped'}),
              ...[1, 2, 3, 4, 5].map(i => rItem('cccc100' + i, 'disconnected', '中途斷線', 'wake')),
              rItem('dddd1001', 'undetermined', '判斷不了', null),
              rItem('eeee1001', 'normal', '正常', null, {state: 'stopped'})]};
    let runBody = null;
    await page.route('**/api/restore/preview', r => r.fulfill({json: pv}));
    await page.route('**/api/restore/run', r => { runBody = JSON.parse(r.request().postData());
      r.fulfill({json: {ok: true, job: 'jobtest1', rejected: [{id: 'cccc1002',
        reason: '預覽時是「中途斷線」（wake），現在是「正常」（不動）：有行程（pid=5）'}]}}); });
    await page.route('**/api/restore/job*', r => r.fulfill({json: {state: 'finished', rejected: [], items: [
      {id: 'bbbb1001', action: 'respawn', status: 'done', rc: 0, command: 'orch.sh --respawn bbbb1001', message: '✅ 已叫回 bbbb1001'},
      {id: 'cccc1001', action: 'wake', status: 'done', rc: 0, command: 'dispatch.sh --wake cccc1001 restore/resume-after-disconnect.md', message: '✅ 已接回 cccc1001'},
      {id: 'cccc1003', action: 'wake', status: 'failed', rc: 3, command: 'dispatch.sh --wake cccc1003 restore/resume-after-disconnect.md', message: '❌ 沒有接回原 session：CLI 開了複本（9f9f9f9f）'},
      {id: 'cccc1004', action: 'wake', status: 'skipped', rc: null, message: '動手前再核一次，狀態變了，跳過：…'}]}}));
    await page.click('#restore-open');
    await page.waitForSelector('#restore-groups [data-group="disconnected"] .restore-row');
    const wakeBoxes = page.locator('#restore-groups input[data-action="wake"]');
    assert.equal(await wakeBoxes.count(), 5);
    assert.deepEqual(await wakeBoxes.evaluateAll(b => b.map(x => [x.checked, x.disabled])),
      [[true, false], [true, false], [true, false], [true, false], [false, true]], 'wake 預設只勾 4 支，第 5 支鎖住');
    assert.equal(await page.locator('#restore-groups .burn').count(), 5, '中途斷線每一列都標燒 token');
    assert.deepEqual(await page.locator('#restore-groups input[data-action="respawn"]').evaluateAll(b => b.map(x => x.checked)),
      [true, false], 'agents 記 stopped 的 respawn 預設不勾');
    assert.equal(await page.locator('#restore-groups [data-group="display_mismatch"] input').count(), 0, '顯示不實沒有動作');
    assert.match(await page.textContent('#restore-summary'), /respawn 1／8、wake 4／4/);
    await wakeBoxes.nth(0).uncheck();
    assert.equal(await wakeBoxes.nth(4).isDisabled(), false, '取消一支之後第 5 支可以勾');
    await wakeBoxes.nth(0).check();
    await page.screenshot({path: path.join(shots, 'orch-controls-restore-preview.png')});
    await page.click('#restore-run');
    await okConfirm();
    await page.waitForFunction(() => /這一批跑完/.test(document.getElementById('restore-summary').textContent));
    assert.equal(runBody.plan_hash, 'a'.repeat(64));
    assert.deepEqual(runBody.items, [{id: 'bbbb1001', action: 'respawn'}, ...[1, 2, 3, 4].map(i => ({id: 'cccc100' + i, action: 'wake'}))]);
    const result = id => page.textContent('.restore-row[data-id="' + id + '"] .result');
    assert.match(await result('cccc1002'), /伺服器拒絕：預覽時是「中途斷線」/);
    assert.match(await result('cccc1003'), /rc=3[\s\S]*CLI 開了複本（9f9f9f9f）/);
    assert.match(await result('bbbb1001'), /orch\.sh --respawn bbbb1001 → rc=0/);
    assert.equal(await page.isDisabled('#restore-run'), true, '跑完要重新預覽才能再執行');
    await page.screenshot({path: path.join(shots, 'orch-controls-restore-result.png')});
    await page.click('#restore-close');
    for (const g of ['**/api/restore/preview', '**/api/restore/run', '**/api/restore/job*']) await page.unroute(g);

    // ── 手機寬度：側欄不能撐出橫向捲軸 ──
    await page.setViewportSize({width: 390, height: 844});
    await openById(page, 'dddd0001');
    assert.equal(await page.locator('#detail').evaluate(el => el.scrollWidth > el.clientWidth), false);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.screenshot({path: path.join(shots, 'orch-controls-mobile.png')});

    assert.deepEqual(native, [], '不該再有任何原生 confirm()／alert()／prompt()');
    assert.deepEqual(errors, []);
    console.log('PASS: waking mark/labels, respawn visibility + dry-run + verbatim refusal, fixed argv, '
      + 'memo autosave/blur/switch/limit/reload on temp path, no session endpoints hit, mobile; no JS errors.');
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
