/* XSS：把惡意 payload 從**每一條外來路徑**餵進面板，斷言沒有任何 script 跑起來、
 * 而且文字是原樣顯示的。
 *
 * 跑法：node tests/panel-xss-browser.cjs
 *
 * 自己起一份面板（系統給的空 port，PANEL_TEST_PORT 可指定），三條隔離跟
 * panel-confirm-browser.cjs 一樣：便條寫暫存檔、orch.sh 換成假腳本、追蹤目錄指到暫存。
 * 真正的資料全部用 page.route 假造——**這支測試不需要真的 ClickUp／GitHub／transcript**。
 *
 * ## 為什麼這支測試存在
 *
 * 面板頁被 XSS 的後果不是畫面亂掉：同源打得到 /api/tell、/api/wake、/api/stop、
 * /api/rm、/api/respawn、/api/attach、/api/restore/run —— 也就是**有人能指揮 session**。
 *
 * ## 偵測方式（兩道，都要過）
 *
 * (a) 沒有任何 script 執行：每個 payload 都去呼叫 `window.__xss(標籤)`，
 *     那個函式把標籤推進 `window.__XSS_HITS`。收工時那個陣列必須是空的。
 *     另外監看原生 dialog（alert/confirm/prompt）與 pageerror。
 *     **只看畫面沒壞掉是不夠的**——逃逸成功時畫面常常看起來很正常。
 * (b) 文字是原樣顯示的：payload 的字元要**看得到**，不是被吃掉也不是被消毒掉。
 *     只驗 (a) 的話，「把所有外來文字直接丟掉」也會全過，而那是行為變了。
 *
 * ## 涵蓋的外來路徑
 *
 *   1. session 名稱、says、note、detail、by      → /api/state
 *   2. 便條內容                                  → /api/notes（孤兒便條清單）
 *   3. 追蹤動態的標題、內文、作者、連結、綁定名  → /api/tracking
 *   4. 匯入素材：manifest 的 label 與**數值欄位** → /api/world
 *      （coats / size / identity / z / art.w/h —— 這幾個 js/world.js 沒驗，
 *        走匯入 API 會被 panel_import.py 夾成數字，但**手改的 manifest 不會**）
 *   5. transcript 文字（迷你 markdown、程式碼圍籬、連結）→ /api/history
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
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-xss-browser-'));
const notesPath = path.join(tmp, 'panel-notes.json');
const orch = path.join(tmp, 'orch.sh');
fs.writeFileSync(orch, '#!/bin/bash\necho "fixture"\n', {mode: 0o755});

/* ── payload ──────────────────────────────────────────────────────────
   四種形狀，任務指定的那幾種都在：<img onerror>、<script>、"><svg onload>、
   javascript: 連結。每一種都呼叫 window.__xss('<路徑>:<形狀>')。 */
function textPayload(tag) {
  return '<img src=x onerror="window.__xss(\'' + tag + ':img\')">'
    + '<script>window.__xss(\'' + tag + ':script\')<\/script>'
    + '"><svg onload="window.__xss(\'' + tag + ':svg\')">'
    + '\'"><iframe onload="window.__xss(\'' + tag + ':iframe\')"></iframe>';
}
/* 屬性位置的逃逸：先關掉屬性與標籤（SVG 裡要連 </svg> 一起關），再塞一個會自己跑的元素。
   兩種都放，因為同一個函式要同時餵 style="…"（HTML）與 fill="…"（SVG）。 */
function attrPayload(tag) {
  return 'red"><img src=x onerror="window.__xss(\'' + tag + ':attr-html\')">'
    + '"/></svg><img src=x onerror="window.__xss(\'' + tag + ':attr-svg\')">';
}
const jsLink = tag => '[點我](javascript:window.__xss(\'' + tag + ':jslink\'))';

const NAME = textPayload('name');
const SAYS = textPayload('says');
const NOTE_TEXT = textPayload('note');
const TRK_HEAD = textPayload('trk-head');
const TRK_TEXT = textPayload('trk-text');
const TRK_AUTHOR = textPayload('trk-author');
const ACTOR_LABEL = textPayload('actor-label');
const PROP_LABEL = textPayload('prop-label');
const SCENE_LABEL = textPayload('scene-label');
const HIST_TEXT = textPayload('hist') + '\n\n' + jsLink('hist')
  + '\n\n[正常連結](https://github.com/Acme/app/pull/7)\n\n```\n'
  + textPayload('hist-fence') + '\n```\n';

const CAT_ID = 'aaaa0001', ORPHAN_ID = 'bbbb0002';

const snapshot = {
  at: 'XSS test fixture',
  capacity: {busy: 1, load: 0.3, awaiting: 0, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: [ORPHAN_ID]},
  liveness_error: '',
  cats: [{id: CAT_ID, name: NAME, group: 'working', pose: 'typing', says: [SAYS],
          tokens: 1200, note: textPayload('cat-note'), detail: textPayload('cat-detail'),
          by: textPayload('by'), stale_h: 2, risk: null, proc: [], respawnable: false,
          waking: null}]};

const notes = {path: notesPath, notes: {[ORPHAN_ID]: {text: NOTE_TEXT, at: 1789108200}}};

const tracking = {
  enabled: true, interval_s: 600, next_at: '',
  selfcheck: {running: false, results: []},
  last_round: {finished_at: '', duration_s: 0, new_events: 0, error: ''},
  sources: {github: {configured: true, targets: 1, calls: 1, bytes: 0, ms: 1,
                     last_ok_at: '', last_error: null}},
  bindings: {at: '', notes: [textPayload('trk-bindnote')], board_age_s: 60,
    cats: {[CAT_ID]: {name: NAME, group: 'working', targets: ['gh:Acme/app#7']}},
    targets: [{id: 'gh:Acme/app#7', source: 'github', kind: 'pr',
               label: textPayload('trk-label'),
               url: 'https://github.com/Acme/app/pull/7',
               cats: [CAT_ID], why: {[CAT_ID]: [textPayload('trk-why')]},
               via: {[CAT_ID]: ['worktree']},
               baseline_at: '', last_ok: '', error: ''}]},
  unread: 2, unread_by_cat: {[CAT_ID]: 2},
  /* 第二則的 link 是 javascript:——safeUrl() 必須把它擋成「不是連結」。 */
  events: [{key: 'gh:Acme/app#7:review:55', kind: 'review', head: TRK_HEAD,
            label: 'PR#7', title: 'PR 7', text: TRK_TEXT, author: TRK_AUTHOR,
            link: 'https://github.com/Acme/app/pull/7#r55',
            cats: [CAT_ID], at: 1789108200, read: false, self: false},
           {key: 'gh:Acme/app#7:ci:abc', kind: 'ci', head: 'CI', label: 'PR#7',
            title: 'PR 7', text: 'x', author: '',
            link: 'javascript:window.__xss(\'trk-link:js\')',
            cats: [CAT_ID], at: 1789108100, read: false, self: false}]};

/* 手改過的 manifest：label 是文字位置，coats/size/identity/z/art.w/h 是屬性位置。
   frames 與 art.image 仍照白名單給合法檔名——這支測的是**其他欄位**。 */
const world = {errors: [], catalog: {
  actors: {'evil-actor': {id: 'evil-actor', label: ACTOR_LABEL, kind: 'sprite',
    __base: '/worlds/actors/evil-actor/', __source: 'imported',
    frames: {default: 'frame-default.png'}, fallback: 'vector:soft-cat',
    anims: {default: ''},
    size: {w: attrPayload('actor-size-w'), h: attrPayload('actor-size-h')},
    identity: {mode: 'collar', x: attrPayload('actor-ident-x'), y: 74,
               w: attrPayload('actor-ident-w'), h: 11},
    coats: [{b: attrPayload('coat-b'), e: attrPayload('coat-e')}]}},
  props: {'evil-props': {id: 'evil-props', label: PROP_LABEL,
    __base: '/worlds/props/evil-props/', __source: 'imported',
    props: [{id: 'evil-prop', x: 50, y: 50, z: attrPayload('prop-z'),
             label: PROP_LABEL,
             art: {image: 'art.evil.png', w: attrPayload('prop-art-w'),
                   h: attrPayload('prop-art-h')}}]}},
  scenes: {'evil-scene': {id: 'evil-scene', label: SCENE_LABEL,
    __base: '/worlds/scenes/evil-scene/', __source: 'imported',
    bounds: {x: [8, 94], y: [9, 94]}, roam: [{x: 50, y: 50}],
    population: ['working', 'waiting', 'stopped'],
    background: {css: '#eee'}}},
  relations: {'evil-rel': {id: 'evil-rel', label: 'rel',
    __base: '/worlds/relations/evil-rel/', __source: 'imported',
    propGives: [], actorUses: []}}}};

const history = {messages: [{role: 'assistant', ts: '2026-09-12T10:00:00',
    text: HIST_TEXT, idx: 0,
    tools: [{name: textPayload('tool-name'), arg: textPayload('tool-arg')}]}],
  has_more: false, oldest_idx: 0, truncated_at_source: false};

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

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  const fail = [];
  try {
    await waitUp(server);
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});

    const errors = [], native = [];
    page.on('pageerror', e => errors.push(e.message));
    /* payload 若改用 alert()，或哪裡還留著原生 confirm()，都會在這裡現形。 */
    page.on('dialog', d => { native.push(d.type() + ':' + d.message()); d.dismiss(); });
    /* 逃逸成功的唯一可觀測證據。**在任何頁面 script 之前**裝好，
       不然 payload 跑起來時 window.__xss 還不存在，會變成 pageerror 而不是命中。 */
    await page.addInitScript(() => {
      window.__XSS_HITS = [];
      window.__xss = w => { window.__XSS_HITS.push(String(w)); };
    });

    await page.route('**/api/state', r => r.fulfill({json: snapshot}));
    await page.route('**/api/notes', r => r.fulfill({json: notes}));
    await page.route('**/api/tracking', r => r.fulfill({json: tracking}));
    await page.route('**/api/world', r => r.fulfill({json: world}));
    await page.route('**/api/history*', r => r.fulfill({json: history}));

    await page.goto(origin + '/?actor=evil-actor&props=evil-props&scene=evil-scene&relations=evil-rel',
                    {waitUntil: 'domcontentloaded'});
    /* state:'attached'——這支測的是「DOM 裡有什麼」，不是「看不看得見」。
       無頭下舞台不一定排得出可見的版面，但 payload 進沒進 DOM 照樣驗得到。 */
    const attached = sel => page.waitForSelector(sel, {state: 'attached', timeout: 15000});
    const clickIt = sel => page.$eval(sel, el => el.click());
    await attached('#cats .cat');
    await attached('#fixtures .fixture');

    /* ── (b) 文字原樣顯示 ──────────────────────────────────────
       每一條都比對「畫面上讀到的字」包含 payload 原文。
       這一段先跑：如果外來文字被整個丟掉，(a) 也會過，但那是行為變了。 */
    const shows = async (what, selector, want) => {
      const got = await page.textContent(selector).catch(() => null);
      if (got == null) return fail.push(`${what}：找不到 ${selector}`);
      if (!got.includes(want)) fail.push(`${what}：${selector} 沒有原樣顯示\n    想要包含：${want.slice(0, 60)}…\n    實際讀到：${String(got).slice(0, 160)}…`);
    };

    await shows('session 名稱（工作清單）', '#work-table-body', NAME);
    await shows('session 名稱（板子上的貓）', '#cats .cat .name', NAME);
    await shows('最近訊息', '#work-table-body', SAYS);
    await shows('派工者', '#work-table-body', textPayload('by'));
    await shows('擺設 label', '#fixtures .fixture', PROP_LABEL);
    await shows('便條內容（孤兒便條）', '#orphan-list', NOTE_TEXT);

    // 貓的詳細資訊
    await clickIt('#cats .cat');
    await attached('#detail.on');
    await shows('詳細資訊的名字', '#d-name', NAME);
    await shows('詳細資訊的便條', '#d-note', textPayload('cat-note'));
    await shows('詳細資訊的細節', '#d-detail', textPayload('cat-detail'));

    // transcript（完整紀錄）
    await clickIt('#d-hist-btn');
    await attached('#hist-body .msg');
    await shows('transcript 內文', '#hist-body', textPayload('hist'));
    await shows('transcript 圍籬內', '#hist-body', textPayload('hist-fence'));
    await shows('工具名稱', '#hist-body', textPayload('tool-name'));

    // 追蹤動態（側欄）
    await clickIt('#trk-open');
    await attached('#tracking-dialog[open] .trk-ev');
    await shows('動態標題', '#trk-body', TRK_HEAD);
    await shows('動態內文', '#trk-body', TRK_TEXT);
    await shows('動態作者', '#trk-body', TRK_AUTHOR);

    /* 素材 label 在下拉選單裡（<option> 的文字），textContent 讀得到 */
    await shows('角色 label（設定的下拉）', '#d-actor', ACTOR_LABEL);

    /* ── 連結：javascript: 一律不能變成可點的連結 ───────────────── */
    const badHrefs = await page.$$eval('a[href]', els => els
      .map(el => el.getAttribute('href') || '')
      .filter(h => /^\s*(javascript|data|vbscript):/i.test(h)));
    if (badHrefs.length) fail.push('有 javascript:/data: 連結進了 DOM：' + JSON.stringify(badHrefs));

    /* markdown 的正常連結要還在——修完不能把好連結一起殺掉 */
    const goodHref = await page.$$eval('#hist-body a[href]', els => els.map(el => el.getAttribute('href')));
    if (!goodHref.includes('https://github.com/Acme/app/pull/7'))
      fail.push('markdown 的正常 https 連結不見了：' + JSON.stringify(goodHref));

    /* ── 注入出來的元素一個都不該存在 ──────────────────────────── */
    const injected = await page.evaluate(() => ({
      img: document.querySelectorAll('img[onerror], img[src="x"]').length,
      iframe: document.querySelectorAll('iframe').length,
      svgOnload: document.querySelectorAll('svg[onload]').length,
      inlineHandlers: document.querySelectorAll('[onerror],[onload],[onmouseover]').length,
    }));
    if (injected.img || injected.iframe || injected.svgOnload || injected.inlineHandlers)
      fail.push('payload 變成了真的元素／事件處理屬性：' + JSON.stringify(injected));

    /* ── (a) 沒有任何 script 執行 ──────────────────────────────── */
    await page.waitForTimeout(1200);           // 讓 onerror/onload 這類非同步的有機會跑
    const hits = await page.evaluate(() => window.__XSS_HITS);
    if (hits.length) fail.push('有 payload 執行了：' + JSON.stringify([...new Set(hits)]));
    if (native.length) fail.push('跳出了原生對話框：' + JSON.stringify(native));

    /* pageerror：payload 寫壞的語法會在這裡出現，但既有程式的錯也會。
       只要有就報出來——寧可吵，不要讓真的逃逸躲在雜訊裡。 */
    if (errors.length) fail.push('頁面有 JS 例外：' + JSON.stringify(errors.slice(0, 5)));

    if (fail.length) {
      console.error('❌ XSS 測試沒過：');
      fail.forEach(f => console.error('  - ' + f));
      throw new assert.AssertionError({message: fail.length + ' 條沒過（見上）'});
    }
    console.log('✅ XSS：5 條外來路徑的 payload 都沒執行，且文字原樣顯示');
  } finally {
    if (browser) await browser.close();
    server.child.kill();
    fs.rmSync(tmp, {recursive: true, force: true});
  }
})().catch(e => { console.error(e); process.exit(1); });
