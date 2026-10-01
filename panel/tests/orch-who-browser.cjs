/* 頂列那一格：「現在是哪一支 orchestrator、它活著嗎」一眼看得到。
 *
 * 跑法：node tests/orch-who-browser.cjs
 *
 * 2026-09-21 Leon 兩次在面板上找不到 orchestrator，得問另一支 session「它還活著嗎」。
 * 機制（panel_orch.py「現任是誰」那段）：orchestrator 每做完一輪 agents 就記 `done`，
 * 右欄那一格跟著消失，或跳回登記檔裡的前一任。這支測試釘住三件事：
 *   W1–W3 現任的 id 與狀態畫在**頂列**（狀態列、右欄都能收合，頂列不能），點它回到那一格終端
 *   W4    現任 done 時仍講得出是誰，而且右欄**不 attach 前一任**
 *   W5    讀不到 agents 時講「讀不到」，不講「沒有」；W5b 那時不可點
 *   W7    （2026-09-22）現任 done：不點不 attach；點了＝同意叫醒 → 右欄第一格 attach 它；
 *         重連不帶同意（410 停下）、下一輪輪詢不淘汰那一格
 * 09-08 的排除（orchestrator 不畫成貓）不動：W6 斷言板上沒有它。
 *
 * 隔離同 orch-primary-browser.cjs：暫存登記檔、暫存 jobs、假 claude、/api/state 用 fixture。
 * `/api/orch/primary` 不攔——走真的 panel.py → panel_orch。假 claude 的 agents 輸出從
 * 暫存檔讀，所以同一支面板可以換 orchestrator 的狀態再 reload。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || path.join(os.homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'orch-who-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const registry = path.join(tmp, 'dispatch-orchestrators');
const agentsFile = path.join(tmp, 'agents.json');
let PORT = '', TERM_PORT = '', origin = '';
// 給了就把 W7 的前後畫面存下來（交件證據用；暫存目錄收工會刪，所以另外指定）
const SHOTS = process.env.ORCH_WHO_SHOTS || '';
const shot = (p, name) => SHOTS ? p.screenshot({path: path.join(SHOTS, name)}) : Promise.resolve();

fs.writeFileSync(registry, 'aaaa0001  # 前一任\nbbbb0002  # 現任\n');
const XSS_NAME = '<img src=x onerror="window.__pwned=1">orch v3';
const agents = (a, b) => fs.writeFileSync(agentsFile, JSON.stringify([
  {id: 'aaaa0001', kind: 'background', state: a, name: 'orch v2'},
  {id: 'bbbb0002', kind: 'background', state: b, name: XSS_NAME}]));
const fakeClaude = path.join(tmp, 'claude');
// agents.json 不存在＝`claude agents` 失敗（讀不到），用來測 W5
fs.writeFileSync(fakeClaude,
  '#!/bin/bash\nprintf "%s " "$@" >> "$(dirname "$0")/claude-argv.log"\n'
  + 'if [ "$1" = "agents" ]; then f="$(dirname "$0")/agents.json"; [ -f "$f" ] || exit 1; cat "$f"; '
  + 'else echo "[]"; fi\n', {mode: 0o755});
const jobsDir = path.join(tmp, 'jobs');
['aaaa0001', 'bbbb0002'].forEach(id => fs.mkdirSync(path.join(jobsDir, id), {recursive: true}));

const snapshot = {at: 'UI test fixture',
  capacity: {busy: 1, load: 0.2, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [{id: 'cccc0003', name: '一般 worker', group: 'working', pose: 'typing', says: [], tokens: 1200,
          note: '', detail: '', stale_h: 2, risk: null, proc: [], respawnable: false, waking: null}]};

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

(async () => {
  PORT = await freePort();
  TERM_PORT = await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  const results = [];
  const check = (name, cond, detail) => {
    results.push([!!cond, name, detail]);
    console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  [' + JSON.stringify(detail) + ']'));
  };
  /* 等「第一次輪詢回來之後」才讀：沒畫的斷言不能靠「還沒來得及畫」過關。 */
  const who = p => p.waitForFunction(() => {
    const n = document.getElementById('orch-who');
    return n && n.dataset.presence;
  }, null, {timeout: 9000}).then(() => true, () => false).then(ok => p.evaluate(ok => {
    const n = document.getElementById('orch-who');
    const cs = n ? getComputedStyle(n) : null;
    return {ready: ok, exists: !!n, shown: !!n && !n.hidden && n.getClientRects().length > 0,
            text: n ? n.textContent : '', title: n ? n.title : '', html: n ? n.innerHTML : '',
            presence: n ? n.dataset.presence : '', role: n ? n.getAttribute('role') : '',
            color: cs ? cs.color : '', bg: cs ? cs.backgroundColor : ''};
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

    // ── W1 現任在工作：頂列講得出是哪一支、在做什麼 ──
    agents('blocked', 'working');
    await page.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    const w1 = await who(page);
    check('W1 頂列畫出現任 orchestrator 的 id 與「工作中」', w1.shown && /bbbb0002/.test(w1.text)
          && /工作中/.test(w1.text) && !/aaaa0001/.test(w1.text), w1);
    check('W1 session 名稱當文字放在 title，DOM 裡沒有真的 <img>',
          w1.title.includes(XSS_NAME) && !/<img/i.test(w1.html)
          && (await page.evaluate(() => window.__pwned)) === undefined, w1);
    const danger = await page.evaluate(() => {
      const n = document.createElement('span');
      n.style.color = 'var(--danger)';
      document.body.append(n);
      const c = getComputedStyle(n).color;
      n.remove();
      return c;
    });
    check('W1 不是警報：沒有 role=alert、不用 --danger 色', w1.role !== 'alert' && w1.color !== danger
          && w1.bg !== danger, {w1, danger});

    // ── W2 狀態列與右欄都收起來仍看得到 ──
    await page.click('#status-toggle');
    await page.click('#rterm-toggle');
    const w2 = await who(page);
    check('W2 狀態列與右欄都收起來時仍看得到', w2.shown, w2);

    // ── W3 點它：右欄展開、切到 orchestrator 那一格 ──
    await page.click('#orch-who');
    const w3 = await page.evaluate(() => ({
      rterm: document.body.dataset.rterm,
      pressed: [...document.querySelectorAll('#rt-tabs .rt-tab.orch .rt-pick')].map(b =>
        b.closest('[data-rt-tab]').dataset.rtTab + ':' + b.getAttribute('aria-pressed'))}));
    check('W3 點頂列那一格 → 右欄展開、orchestrator 那一格是作用中的',
          w3.rterm === 'open' && w3.pressed.join() === 'bbbb0002:true', w3);
    await page.click('#status-toggle');

    // ── W4 現任這一輪做完（done）、前一任還掛著 blocked ──
    agents('blocked', 'done');
    fs.writeFileSync(path.join(tmp, 'claude-argv.log'), '');
    await page.reload({waitUntil: 'domcontentloaded'});
    const w4 = await who(page);
    check('W4 現任 done：仍講得出是 bbbb0002，狀態是「這一輪做完了」',
          w4.shown && /bbbb0002/.test(w4.text) && /這一輪做完了/.test(w4.text) && w4.presence === 'idle', w4);
    await page.waitForTimeout(1500);
    const w4rt = await page.evaluate(() => ({
      orchFrames: [...document.querySelectorAll('#rt-frames iframe[data-rt-kind="orch"]')].map(f => f.src),
      empty: (document.getElementById('rt-empty') || {}).textContent || ''}));
    check('W4 右欄不 attach 前一任 aaaa0001（沒有它的 iframe、假 claude 沒收到 attach aaaa0001）',
          !w4rt.orchFrames.some(s => /aaaa0001/.test(s)) && !/\battach aaaa0001\b/.test(argvLog()),
          {w4rt, argv: argvLog().slice(0, 200)});
    check('W4 右欄空白處講出原因（現任這一輪做完了），不是「都已結束」',
          /bbbb0002/.test(w4rt.empty) && /做完/.test(w4rt.empty) && !/都已結束/.test(w4rt.empty), w4rt);

    // ── W7 現任 done：不點不 attach；點了＝同意叫醒 → 右欄第一格切到它並 attach（2026-09-22）──
    const attaches = () => (argvLog().match(/\battach bbbb0002\b/g) || []).length;
    const w7a = await page.evaluate(() => {
      const n = document.getElementById('orch-who');
      return {orch: [...document.querySelectorAll('#rt-frames iframe[data-rt-kind="orch"]')].length,
              act: n.dataset.act, disabled: n.getAttribute('aria-disabled'), title: n.title};
    });
    check('W7a 不點：done 的現任沒有 iframe、假 claude 沒收到 attach bbbb0002',
          w7a.orch === 0 && attaches() === 0, {w7a, argv: argvLog().slice(0, 200)});
    check('W7a 頂列那一格可點，title 講清楚點了會 attach 並叫醒它',
          w7a.act === 'wake' && w7a.disabled === 'false' && /attach/.test(w7a.title) && /叫醒/.test(w7a.title)
          && !/回到它的終端/.test(w7a.title), w7a);
    await shot(page, 'w7a-done-before-click.png');
    await page.click('#orch-who');
    await page.waitForFunction(() => document.querySelector('#rt-frames iframe[data-rt-kind="orch"]'), null, {timeout: 5000})
      .catch(() => null);
    const w7b = await page.evaluate(() => {
      const f = document.querySelector('#rt-frames iframe[data-rt-kind="orch"]');
      return {src: f ? f.src : '', hidden: f ? f.hidden : null, rterm: document.body.dataset.rterm,
              pressed: [...document.querySelectorAll('#rt-tabs .rt-tab.orch .rt-pick')].map(b =>
                b.closest('[data-rt-tab]').dataset.rtTab + ':' + b.getAttribute('aria-pressed'))};
    });
    check('W7b 點了 → 右欄展開、第一格是 bbbb0002（作用中），網址帶 wake=1',
          /id=bbbb0002&autoconnect=1&wake=1$/.test(w7b.src) && w7b.hidden === false && w7b.rterm === 'open'
          && w7b.pressed.join() === 'bbbb0002:true', w7b);
    for (let i = 0; i < 40 && attaches() === 0; i++) await page.waitForTimeout(250);
    check('W7b 伺服器放行（done＋同意）→ 假 claude 收到 attach bbbb0002', attaches() >= 1, argvLog().slice(0, 300));
    // 假 claude 的 attach 立刻結束 → 常駐那條自動重連；重連**不帶**同意 → 410 停下，不再叫醒
    const orchFrame = () => page.frames().find(f => /id=bbbb0002/.test(f.url()));
    let status = '';
    for (let i = 0; i < 40; i++) {
      const f = orchFrame();
      status = f ? await f.evaluate(() => document.getElementById('status').textContent).catch(() => '') : '';
      if (/不再重連/.test(status)) break;
      await page.waitForTimeout(250);
    }
    await shot(page, 'w7c-after-click-attached-then-410.png');
    check('W7c 斷線後的自動重連不帶同意：被 410 擋下（不再重連），attach 只發生一次',
          /不再重連/.test(status) && /done/.test(status) && attaches() === 1, {status, n: attaches()});
    // 下一輪輪詢（30 秒）伺服器仍回 primary=null：人叫醒過的那一格不因此被淘汰
    await page.waitForTimeout(31500);
    const w7d = await page.evaluate(() =>
      [...document.querySelectorAll('#rt-frames iframe[data-rt-kind="orch"]')].map(f => f.src));
    check('W7d 下一輪輪詢仍是 done：那一格留著（沒被淘汰、沒重建），attach 仍只一次',
          w7d.length === 1 && /bbbb0002/.test(w7d[0]) && attaches() === 1, {w7d, n: attaches()});

    // ── W5 讀不到 agents：講「讀不到」，不講「沒有」 ──
    fs.rmSync(agentsFile);
    await page.reload({waitUntil: 'domcontentloaded'});
    const w5 = await who(page);
    check('W5 agents 讀不到 → 仍指名現任 bbbb0002，狀態是「讀不到」而不是「沒有」',
          w5.shown && /bbbb0002/.test(w5.text) && /讀不到/.test(w5.text) && !/沒有/.test(w5.text)
          && w5.presence === 'unknown', w5);
    await page.click('#rterm-toggle');                     // 右欄收起來，點了若有反應就看得出來
    const before5 = await page.evaluate(() => document.body.dataset.rterm);
    await page.click('#orch-who', {force: true});          // aria-disabled：Playwright 預設不點，人照樣點得到
    const w5b = await page.evaluate(() => {
      const n = document.getElementById('orch-who');
      return {rterm: document.body.dataset.rterm, disabled: n.getAttribute('aria-disabled'), act: n.dataset.act,
              title: n.title, cursor: getComputedStyle(n).cursor};
    });
    await shot(page, 'w5b-unknown-not-clickable.png');
    check('W5b 讀不到狀態 → 不可點（aria-disabled、游標不是手指），點了右欄不動，title 講原因',
          before5 === 'closed' && w5b.rterm === 'closed' && w5b.disabled === 'true' && w5b.act === ''
          && w5b.cursor !== 'pointer' && /讀不到/.test(w5b.title) && !/點一下/.test(w5b.title), w5b);
    await page.click('#rterm-toggle');

    // ── W6 09-08 的排除不動：orchestrator 不畫成貓 ──
    agents('blocked', 'working');
    await page.reload({waitUntil: 'domcontentloaded'});
    await who(page);
    const cats = await page.evaluate(() => [...document.querySelectorAll('[data-id]')].map(n => n.dataset.id));
    check('W6 板上沒有 orchestrator（不畫成貓）；對照組：一般 worker cccc0003 有畫',
          cats.includes('cccc0003') && !cats.some(id => /aaaa0001|bbbb0002/.test(id)), cats);

    await page.screenshot({path: path.join(tmp, 'orch-who.png')});
    check('Z 沒有任何 JS 例外', errors.length === 0, errors);
  } finally {
    if (browser) await browser.close();
    // 先等面板真的結束再刪暫存：它（與它開的 attach 行程）收尾時還在寫，直接刪會 ENOTEMPTY
    await new Promise(r => { if (server.child.exitCode !== null) return r(); server.child.once('exit', r);
                             server.child.kill('SIGTERM'); setTimeout(r, 5000); });
    fs.rmSync(tmp, {recursive: true, force: true, maxRetries: 5, retryDelay: 200});
  }
  const ok = results.filter(r => r[0]).length;
  console.log('\n' + ok + '/' + results.length + ' passed');
  assert.equal(ok, results.length, '有項目沒過');
})().catch(e => { console.error(e); process.exit(1); });
