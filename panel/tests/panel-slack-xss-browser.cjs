/* Slack 訊息路徑的 XSS：把 PANEL-XSS-AUDIT.md §4 的 payload 從**每一個外來欄位**
 * 餵進訊息檢視，斷言沒有任何 script 跑起來、而且文字是原樣顯示的。
 *
 * 跑法：node tests/panel-slack-xss-browser.cjs
 *
 * ## 為什麼這支測試比既有那支更需要存在
 *
 * 既有的 tests/panel-xss-browser.cjs 餵的是 transcript、ClickUp 留言、便條——
 * 那些多半是 Leon 自己或他的 session 產生的。Slack 不一樣：
 * **公司任何同事、任何 bot、任何被 unfurl 的網站標題都寫得進來**（§4.2-1）。
 * 這是面板第一個「外人可以遠端觸發」的不可信輸入，而面板同源打得到
 * /api/tell、/api/wake、/api/rm——XSS 的後果是有人能指揮 session。
 *
 * ## 兩道斷言（都要過）
 *
 * (a) **沒有任何 script 執行**：每個 payload 呼叫 `window.__xss(標籤)`，收工時
 *     `window.__XSS_HITS` 必須是空的；另外監看原生 dialog 與 pageerror；
 *     再加「注入出來的元素一個都不該存在」。
 * (b) **payload 原文原樣顯示得出來**：少了這一半，「把所有外來文字丟掉」也會全過，
 *     而那是行為變了。這一條在 Slack 這條路上特別重要——訊息內文如果被伺服器
 *     或前端偷偷消毒掉，畫面上就會是一段看不懂的字，而沒有人會發現。
 *
 * ## 餵進去的六個欄位（派工單指定）
 *
 *   1. 訊息文字      → conversations 的 preview 與 history 的 text（含 mrkdwn 各種形狀）
 *   2. 使用者名稱    → message.name（users.info 的 display_name）
 *   3. 頻道名        → conversation.name
 *   4. 檔名          → message.files[].name
 *   5. unfurl 標題   → message.unfurls[].title / .service / .text
 *   6. reaction 名稱 → message.reactions[].name
 *
 * 全部用 page.route 假造——**不需要真的 Slack、不需要 token**。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require('/private/tmp/workroom-design-qa/node_modules/playwright');

const ROOT = path.dirname(__dirname);
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-slack-xss-'));
const orch = path.join(tmp, 'orch.sh');
fs.writeFileSync(orch, '#!/bin/bash\necho "fixture"\n', {mode: 0o755});

/* ── payload：形狀跟 tests/panel-xss-browser.cjs 完全相同（同一份稽核清單）── */
function textPayload(tag) {
  return '<img src=x onerror="window.__xss(\'' + tag + ':img\')">'
    + '<script>window.__xss(\'' + tag + ':script\')<\/script>'
    + '"><svg onload="window.__xss(\'' + tag + ':svg\')">'
    + '\'"><iframe onload="window.__xss(\'' + tag + ':iframe\')"></iframe>';
}

const MSG_TEXT = textPayload('sl-text');
const USER_NAME = textPayload('sl-user');
const CHAN_NAME = textPayload('sl-chan');
const FILE_NAME = textPayload('sl-file');
const UNFURL_TITLE = textPayload('sl-unfurl');
const REACTION = textPayload('sl-react');

/* mrkdwn 專屬的形狀：這些是 `mrkdwn()` 真的會動手改的那幾條，
   所以逃逸最可能發生在這裡（先 esc 再轉標籤的順序若寫反，這幾條會現形）。 */
const MRK = [
  '<https://evil.example/a|' + textPayload('sl-linklabel') + '>',
  '<javascript:window.__xss(\'sl-jsscheme\')|點我>',
  '<vbscript:window.__xss(\'sl-vb\')>',
  '<data:text/html,<script>window.__xss(\'sl-data\')<\/script>>',
  '<@U012AB3CD> <#C024BE7LR|general> <!here> <!channel>',
  '<@" onmouseover="window.__xss(\'sl-mentionattr\')>',
  '*粗* `code` ~刪~ _斜_',
  '```\n' + textPayload('sl-fence') + '\n```',
  '正常連結：<https://github.com/Acme/app/pull/7|PR #812>',
].join('\n');

const CH = 'C123ABC456', TS = '1355517523.000005', TS2 = '1355517600.000005';

const conversations = {
  enabled: true, passive: false, error: '',
  me: {id: 'U0LEON001', name: 'leon', team: 'T111'},
  interval_s: 60, watch_max: 20, merge_gap_s: 300, day_gap_s: 1800,
  token: {configured: true, from: '~/.cat-cafe-panel/slack-token', warn: ''},
  cooldown: [], last_round: {started_at: '', finished_at: '2026-09-16 10:42:00', calls: 3,
                             methods: ['conversations.history'], errors: [textPayload('sl-error')],
                             token_from: '', token_warn: ''},
  next_at: '', unread: 2, mentions: 1, watch: [CH], muted: [],
  conversations: [{
    id: CH, kind: 'channel', name: CHAN_NAME, topic: textPayload('sl-topic'),
    watched: true, muted: false, unread: 2, mention: true,
    last_ts: TS2, preview: MSG_TEXT, last_name: USER_NAME, cached: 2,
  }],
};

const history = {
  channel: CH, seen_ts: '', error: '', merge_gap_s: 300, day_gap_s: 1800,
  me: 'U0LEON001', kind: 'channel',
  messages: [
    {ts: TS, user: 'U012AB3CD', bot: '', name: USER_NAME, text: MSG_TEXT + '\n' + MRK,
     subtype: '', broadcast: false, thread_ts: TS, reply_count: 3, latest_reply: TS2,
     edited: false, mine: false, mention: true,
     reactions: [{name: REACTION, count: 2}],
     files: [{name: FILE_NAME, size: 4242}],
     unfurls: [{title: UNFURL_TITLE, service: textPayload('sl-service'),
                text: textPayload('sl-unfurltext')}]},
    {ts: TS2, user: 'U0LEON001', bot: '', name: 'leon', text: textPayload('sl-mine'),
     subtype: '', broadcast: false, thread_ts: '', reply_count: 0, latest_reply: '',
     edited: true, mine: true, mention: false, reactions: [], files: [], unfurls: []},
  ],
};

const replies = {
  channel: CH, ts: TS, error: '', merge_gap_s: 300, me: 'U0LEON001',
  messages: [{ts: TS2, user: 'U012AB3CD', bot: '', name: USER_NAME,
              text: textPayload('sl-reply'), subtype: 'thread_broadcast', broadcast: true,
              thread_ts: TS, reply_count: 0, latest_reply: '', edited: false,
              mine: false, mention: false, reactions: [], files: [], unfurls: []}],
};

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {
    PANEL_PORT: PORT, PANEL_HEADLESS: '1', PANEL_TERMINAL: '0',
    PANEL_SLACK: '1',                                  // ← 沒有這個，那一格根本不會出現
    PANEL_SLACK_DIR: path.join(tmp, 'slack'),
    PANEL_USER_DIR: tmp,                               // 絕不碰 Leon 真的 ~/.cat-cafe-panel
    PANEL_NOTES_PATH: path.join(tmp, 'panel-notes.json'), PANEL_ORCH_SH: orch,
    PANEL_TRACKING_DIR: path.join(tmp, 'tracking')});
  delete env.SLACK_USER_TOKEN;                         // 不要意外用到真 token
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
      const r = await fetch(origin + '/api/slack/conversations');
      if (r.ok) return;
    } catch (e) { /* 還沒起來 */ }
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('15 秒內沒等到面板：\n' + server.log());
}

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  const fail = [];
  try {
    await waitUp(server);
    browser = await chromium.launch({
      executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});

    const errors = [], native = [], external = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => { native.push(d.type() + ':' + d.message()); d.dismiss(); });
    /* **在任何頁面 script 之前**裝好，不然 payload 跑起來時 window.__xss 還不存在，
       會變成 pageerror 而不是命中（同 tests/panel-xss-browser.cjs 的教訓）。 */
    await page.addInitScript(() => {
      window.__XSS_HITS = [];
      window.__xss = w => { window.__XSS_HITS.push(String(w)); };
    });
    /* 外部請求監看：CSP 的 img-src／connect-src 應該擋住，但這裡直接量
       「有沒有往非本機的地方發請求」——兩層都要成立（§4.2-2）。 */
    page.on('request', r => {
      const u = r.url();
      if (!u.startsWith(origin) && !u.startsWith('data:') && !u.startsWith('about:')) external.push(u);
    });

    await page.route('**/api/slack/conversations', r => r.fulfill({json: conversations}));
    await page.route('**/api/slack/history*', r => r.fulfill({json: history}));
    await page.route('**/api/slack/replies*', r => r.fulfill({json: replies}));
    await page.route('**/api/state', r => r.fulfill({json: {
      at: 'slack xss fixture', capacity: {busy: 0, load: 0, awaiting: 0, max_awaiting: 4},
      groups: {counts: {}, window_h: 48, hidden: [], missing: []},
      liveness_error: '', cats: []}}));

    await page.goto(origin + '/', {waitUntil: 'domcontentloaded'});
    const attached = sel => page.waitForSelector(sel, {state: 'attached', timeout: 15000});

    // 切到訊息檢視
    await attached('[data-view-select="msgs"]:not([hidden])');
    await page.$eval('[data-view-select="msgs"]', el => el.click());
    await attached('#msgs-view .sl-row');

    const shows = async (what, selector, want) => {
      const got = await page.textContent(selector).catch(() => null);
      if (got == null) return fail.push(`${what}：找不到 ${selector}`);
      if (!got.includes(want))
        fail.push(`${what}：${selector} 沒有原樣顯示\n    想要包含：${want.slice(0, 70)}…\n    實際讀到：${String(got).slice(0, 200)}…`);
    };

    /* ── (b) 原樣顯示：列表 ─────────────────────────────── */
    await shows('頻道名（列表）', '#sl-rows', CHAN_NAME);
    /* 列表的預覽**本來就截斷**（伺服器 200 字、前端 90 字），所以這裡只比對開頭那一段。
       重點是「有沒有被消毒掉」，不是「有沒有截斷」——完整原文在下面的對話區比對。 */
    await shows('訊息預覽（列表）', '#sl-rows', MSG_TEXT.slice(0, 60));
    await shows('輪詢錯誤原文', '#msgs-view', textPayload('sl-error'));

    // 打開對話
    await page.$eval('#sl-rows [data-sl-open]', el => el.click());
    await attached('#sl-log .sl-b');

    /* ── (b) 原樣顯示：對話 ─────────────────────────────── */
    await shows('訊息文字', '#sl-log', MSG_TEXT);
    await shows('使用者名稱', '#sl-log', USER_NAME);
    await shows('檔名', '#sl-log', FILE_NAME);
    await shows('unfurl 標題', '#sl-log', UNFURL_TITLE);
    await shows('unfurl 內文', '#sl-log', textPayload('sl-unfurltext'));
    await shows('reaction 名稱', '#sl-log', REACTION);
    await shows('自己的訊息', '#sl-log', textPayload('sl-mine'));
    await shows('頻道名（標頭）', '#msgs-view .sl-head', CHAN_NAME);
    /* 認不得的 `<…>` 形狀要原樣顯示，不能被吃掉 */
    await shows('javascript: scheme 的連結原文', '#sl-log', "javascript:window.__xss('sl-jsscheme')");
    await shows('data: scheme 的原文', '#sl-log', 'data:text/html');
    await shows('圍籬內的 payload', '#sl-log', textPayload('sl-fence'));
    /* `<…|標籤>` 的標籤會在**第一個 `>`** 就結束（那就是 Slack 的文法），
       所以標籤裡的 payload 只顯示到 `<img …` 那一段為止，後面變成普通文字。
       兩邊都要在畫面上讀得到——比對各取一段。 */
    await shows('連結標籤裡的 payload（前半）', '#sl-log', "window.__xss('sl-linklabel:img')");
    await shows('連結標籤裡的 payload（後半仍是文字）', '#sl-log', "window.__xss('sl-linklabel:script')");

    /* mrkdwn 真的有作用的對照組：少了這一段，「mrkdwn() 直接回傳 esc(text)」
       （也就是什麼都不轉）會讓上面每一條都過，而那不是我們要的行為。 */
    const marks = await page.evaluate(() => ({
      bold: document.querySelectorAll('#sl-log .sl-b b').length,
      code: document.querySelectorAll('#sl-log .sl-b code').length,
      pre: document.querySelectorAll('#sl-log .sl-b pre').length,
      mention: [...document.querySelectorAll('#sl-log .sl-mention')].map(e => e.textContent),
      goodLink: [...document.querySelectorAll('#sl-log a[href]')].map(e => e.getAttribute('href')),
      log: document.getElementById('sl-log').textContent,
    }));
    if (!marks.bold) fail.push('mrkdwn 的 *粗* 沒有變成 <b>——轉換整個沒作用，上面的斷言不算數');
    if (!marks.code) fail.push('mrkdwn 的 `code` 沒有變成 <code>');
    if (!marks.pre) fail.push('mrkdwn 的 ``` 圍籬沒有變成 <pre>');
    /* `<!here>`／`<!channel>` 刻意畫成**純文字**，不是 span 也不是連結——
       面板上按不出任何通知，畫成可按的東西就是在假裝（js/slack.js 的 token_()）。 */
    if (!marks.log.includes('@here')) fail.push('<!here> 沒有變成 @here');
    if (!marks.log.includes('@channel')) fail.push('<!channel> 沒有變成 @channel');
    if (marks.log.includes('<!here>')) fail.push('<!here> 原樣留著，代表 mrkdwn 沒動到它');
    if (!marks.mention.includes('#general')) fail.push('<#C…|general> 沒有變成 #general：' + JSON.stringify(marks.mention));
    /* `<@U012AB3CD>` → 顯示名。那個名字本身是 payload，所以它要**原樣顯示**在 mention 裡。 */
    if (!marks.mention.some(t => t.indexOf("window.__xss('sl-user:img')") >= 0))
      fail.push('<@U…> 沒有換成顯示名，或顯示名被消毒掉了：' + JSON.stringify(marks.mention).slice(0, 200));
    if (!marks.goodLink.includes('https://github.com/Acme/app/pull/7'))
      fail.push('正常的 https 連結不見了：' + JSON.stringify(marks.goodLink));

    // 串：payload 也要走過那條路
    await page.$eval('[data-sl-thread]', el => el.click());
    await attached('#sl-thread');
    await shows('串裡的訊息', '#sl-thread', textPayload('sl-reply'));

    /* ── 連結 scheme ────────────────────────────────────── */
    const badHrefs = await page.$$eval('a[href]', els => els
      .map(el => el.getAttribute('href') || '')
      .filter(h => !/^https:\/\//i.test(h) && !/^\/|^#/.test(h)));
    if (badHrefs.length) fail.push('有非 https 的連結進了 DOM：' + JSON.stringify(badHrefs));

    /* ── 注入出來的元素一個都不該存在 ───────────────────── */
    const injected = await page.evaluate(() => ({
      img: document.querySelectorAll('#msgs-view img').length,
      iframe: document.querySelectorAll('#msgs-view iframe').length,
      svgOnload: document.querySelectorAll('#msgs-view svg[onload]').length,
      inlineHandlers: document.querySelectorAll('#msgs-view [onerror],#msgs-view [onload],#msgs-view [onmouseover]').length,
      scripts: document.querySelectorAll('#msgs-view script').length,
    }));
    if (Object.values(injected).some(Boolean))
      fail.push('payload 變成了真的元素／事件處理屬性：' + JSON.stringify(injected));

    /* ── 外部請求：一個都不該有（§3.1「不載任何外部圖片」）── */
    if (external.length) fail.push('往外站發了請求：' + JSON.stringify([...new Set(external)].slice(0, 5)));

    /* ── (a) 沒有任何 script 執行 ───────────────────────── */
    await page.waitForTimeout(1500);        // 讓 onerror/onload 這類非同步的有機會跑
    const hits = await page.evaluate(() => window.__XSS_HITS);
    if (hits.length) fail.push('有 payload 執行了：' + JSON.stringify([...new Set(hits)]));
    if (native.length) fail.push('跳出了原生對話框：' + JSON.stringify(native));
    if (errors.length) fail.push('頁面有 JS 例外：' + JSON.stringify(errors.slice(0, 5)));

    /* ── 版面：訊息檢視不能把動態那一格或右欄擠掉（基準變更第 1 點）── */
    const layout = await page.evaluate(() => {
      const rt = document.getElementById('right-term');
      const queue = document.getElementById('queue');
      const view = document.getElementById('msgs-view');
      const r = el => { const b = el.getBoundingClientRect(); return {w: b.width, h: b.height, x: b.x}; };
      return {rt: r(rt), queue: r(queue), view: r(view),
              overlap: r(view).x + r(view).w > r(rt).x + 1};
    });
    if (layout.rt.w < 200) fail.push('右欄被壓掉了：' + JSON.stringify(layout.rt));
    if (layout.queue.h < 10) fail.push('待處理橫條不見了：' + JSON.stringify(layout.queue));
    if (layout.overlap) fail.push('訊息那一格蓋到右欄了：' + JSON.stringify(layout));

    if (fail.length) {
      console.error('❌ Slack XSS 測試沒過：');
      fail.forEach(f => console.error('  - ' + f));
      throw new assert.AssertionError({message: fail.length + ' 條沒過（見上）'});
    }
    console.log('✅ Slack XSS：6 個外來欄位的 payload 都沒執行、原樣顯示得出來，且零外部請求');
  } finally {
    if (browser) await browser.close();
    server.child.kill();
    fs.rmSync(tmp, {recursive: true, force: true});
  }
})().catch(e => { console.error(e); process.exit(1); });
