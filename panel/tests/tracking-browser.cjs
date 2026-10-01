/* 任務追蹤前端的瀏覽器測試。/api/state 與 /api/tracking 都是假的，POST 被攔下來記錄——
 * 不會真的開啟追蹤，也不會打 ClickUp／GitHub。
 *
 *   PANEL_ORIGIN=http://127.0.0.1:8811 node tests/tracking-browser.cjs
 *
 * 需要一個跑著這個 worktree 的面板（預設 8797，與其他 browser test 相同）與本機 Playwright／Chrome。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));
const origin = process.env.PANEL_ORIGIN || 'http://127.0.0.1:8797';
const output = process.env.QA_OUT || '/private/tmp/workroom-tracking-qa';

const cats = [
  {id:'aaaa1111', name:'綁定的貓', group:'working', pose:'typing', says:[]},
  {id:'bbbb2222', name:'沒綁定的貓', group:'working', pose:'typing', says:[]},
];
const snapshot = {at:'UI test fixture', capacity:{busy:2, load:0.5, awaiting:0}, cats};
/* 釘選／通知（2026-09-15）。外部文字一律塞 XSS 載荷，連結塞 javascript: */
const PIN_URL = 'https://github.com/example-org/example-portal-api/issues/140';
const PIN_ID = 'gh:example-org/example-portal-api#140';
const XSS = '<img src=x onerror="window.__pwned=2">';
const PIN_ROW = {id:PIN_ID, label:'example-portal-api#140', url:PIN_URL, repo:'example-org/example-portal-api',
  kind:'issue', status:'open', closed:false, version:0, error:'', queued:'', origins:['pinned']};
const WATCH = {orgs:['example-org'], pin_cap:50, pins_error:'', pins:[], threads:[
  {id:'gh:example-org/example-auth#241', label:'example-auth#241', url:'https://github.com/example-org/example-auth/issues/241', repo:'example-org/example-auth',
   kind:'issue', status:'closed', closed:true, version:2, error:'', queued:'', origins:['notification'], reason:'mention',
   reason_label:'被提及' + XSS, title:'請看 ' + XSS, watch:'closing'},
  {id:'gh:example-org/example-auth#9', label:'example-auth#9' + XSS, url:'javascript:alert(1)', repo:'example-org/example-auth', kind:'issue',
   status:'', closed:false, version:0, error:'', queued:'排隊中：本輪已建 10 個新目標的基準線，下一輪再建', origins:['notification'],
   reason:'author', reason_label:'你開的', title:'t', watch:'active'}]};
const WATCH_EVENTS = [
  {key:PIN_ID + ':v2:comments/9:comment', kind:'comment', head:'新留言', label:'example-portal-api#140', title:'x',
   text:'VCC 可以繼續 ' + XSS, author:'maxmilian', link:PIN_URL + '#issuecomment-9', cats:[], via:['pinned'], source:'github', at:1789108400, read:false, self:false},
  {key:'gh:example-org/example-auth#241:n1789108350:notification/mention:notification', kind:'notification', head:'GitHub 通知：被提及',
   label:'example-auth#241', title:'t', text:XSS, author:'', link:'javascript:alert(2)', cats:[], via:['notification'], source:'github',
   at:1789108350, read:false, self:false}];
const off = {enabled:false, interval_s:600, next_at:'', last_round:{}, sources:{clickup:{configured:false, token_from:'', token_warn:''}},
  bindings:{at:'', notes:[], cats:{}, targets:[]}, unread:0, unread_by_cat:{}, events:[]};
const on = {enabled:true, interval_s:600, deep_every_s:1800, deep_every_rounds:3, next_at:'2026-09-11 14:00:00',
  selfcheck:{running:false, started_at:'2026-09-11 13:40:00', finished_at:'2026-09-11 13:41:00', results:[
    {id:'gh:Acme/app#7', label:'#7', stable:true, root:'d84d35ab6331', calls:8, diffs:[]},
    {id:'cu:86abc1234', label:'CU-86abc1234', stable:false, root:'aa', calls:4, diffs:['task/description']}]},
  last_round:{finished_at:'2026-09-11 13:50:00', duration_s:5.2, new_events:2, error:''},
  sources:{clickup:{configured:false, token_from:'', token_warn:'', targets:1, calls:0, bytes:0, ms:0,
                    last_ok_at:'', last_error:{at:'2026-09-11 13:50:00', message:'未設定 ClickUp token：1 張有綁定的單沒有追',
                      messages:['未設定 ClickUp token：1 張有綁定的單沒有追'], count:1, urgent:true, recovered:false, top:true}},
           /* 已恢復的錯誤：不能上頂端，但來源區塊要看得到原文與時間 */
           github:{configured:true, targets:1, calls:4, bytes:0, ms:2400, not_modified:4, last_ok_at:'2026-09-11 13:50:00',
                   last_error:{at:'2026-09-10 21:51:14', message:'#6963：GitHub HTTP ? x：connection reset by peer',
                     messages:['#6963：GitHub HTTP ? x：connection reset by peer'], count:1, urgent:false, recovered:true, top:false}}},
  alerts:[{source:'clickup', count:1, message:'未設定 ClickUp token：1 張有綁定的單沒有追', at:'2026-09-11 13:50:00'}],
  bindings:{at:'2026-09-11 13:50:00', notes:[], board_age_s:60,
    cats:{aaaa1111:{name:'綁定的貓', group:'working', targets:['cu:86abc1234','gh:Acme/app#7']},
          cccc3333:{name:'86ewq4b87 改預付款類型後驚嘆號檢查（名字很長的貓）', group:'working', targets:[]}},
    targets:[{id:'cu:86abc1234', source:'clickup', kind:'task', label:'CU-86abc1234', url:'https://app.clickup.com/t/86abc1234',
              cats:['aaaa1111'], why:{aaaa1111:['派工單號（dispatch-intent）']}, via:{aaaa1111:['intent']}, baseline_at:'', last_ok:'', error:'未設定 ClickUp token'},
             {id:'gh:Acme/app#7', source:'github', kind:'pr', label:'#7', url:'https://github.com/Acme/app/pull/7',
              cats:['aaaa1111'], why:{aaaa1111:['worktree 相同（wt）']}, via:{aaaa1111:['worktree']}, baseline_at:'2026-09-11 13:40:00', last_ok:'', error:'',
              version:3, root:'d84d35ab6331', last_deep:'2026-09-11 13:40:00',
              history:[{v:3, at:'2026-09-11 13:50:00', root:'d84d35ab6331', deep:false, changes:['要求修改（max）','CI 失敗']},
                       {v:2, at:'2026-09-11 13:45:00', root:'c0ffee', deep:true, changes:['串內回覆被刪除（alice）']},
                       {v:1, at:'2026-09-11 13:40:00', root:'b0b0', deep:true, changes:['建立基準線']}]}]},
  unread:3, unread_by_cat:{aaaa1111:2, dead0000:1},
  events:[
    {key:'gh:Acme/app#7:review:55', kind:'review', head:'要求修改', label:'#7', title:'PR 7', text:'<img src=x onerror="window.__pwned=1">請改',
     author:'max', link:'https://github.com/Acme/app/pull/7#r55', cats:['aaaa1111'], at:1789108200, read:false, self:false},
    {key:'gh:Acme/app#7:ci:abc:failure', kind:'ci', head:'CI 失敗', label:'#7', title:'PR 7', text:'失敗：lint',
     author:'', link:'javascript:alert(1)', cats:['aaaa1111'], at:1789108100, read:false, self:false},
    {key:'gh:Acme/app#7:comment:9', kind:'comment', head:'新留言', label:'#7', title:'PR 7', text:'worker 留的',
     author:'example-org', link:'https://github.com/Acme/app/pull/7#c9', cats:['aaaa1111'], at:1789108000, read:true, self:true},
    {key:'cu:86eyvaa9k:v1:comments/9:comment', kind:'comment', head:'新留言', label:'CU-86eyvaa9k', title:'CF1038', text:'補綁前的留言',
     author:'alice', link:'https://app.clickup.com/t/86eyvaa9k?comment=9', cats:['dead0000'], at:1789107000, read:false, self:false, backfill:true},
  ]};

(async()=>{
  fs.mkdirSync(output, {recursive:true});
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1440, height:1000}});
    const errors = [], posts = [];
    let current = off;
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/api/state', r => r.fulfill({json:snapshot}));
    await page.route('**/api/tracking', r => r.fulfill({json:current}));
    await page.route('**/api/tasks/progress', r => r.fulfill({json:{enabled:true, tickets:[]}}));
    await page.route('**/api/tracking/*', r => {
      const url = r.request().url(), body = r.request().postDataJSON();
      posts.push({url, body, token:r.request().headers()['x-panel-token']});
      if (/\/pin$/.test(url)){
        if (!/^https:\/\/github\.com\/example-org\//.test(body.url)) return r.fulfill({json:{ok:false, message:'只收這些 org 的 repo：example-org（example-org 不在內）'}});
        current = {...current, watch:{...current.watch, pins:[...current.watch.pins, PIN_ROW]}};
        return r.fulfill({json:{ok:true, message:'已加入追蹤：example-org/example-portal-api#140。'}});
      }
      if (/\/unpin$/.test(url)){
        current = {...current, watch:{...current.watch, pins:current.watch.pins.filter(p => p.id !== body.id)}};
        return r.fulfill({json:{ok:true, message:'已停止追蹤'}});
      }
      /* 單則已讀／復原照伺服器的樣子改掉 read，才驗得到「伺服器已經說已讀了，列還是不跳」 */
      const flip = /\/read$/.test(url) ? true : /\/unread$/.test(url) ? false : null;
      if (flip !== null && current.events && body && Array.isArray(body.keys))
        current = {...current, events: current.events.map(e => body.keys.includes(e.key) ? {...e, read: flip} : e)};
      r.fulfill({json:{ok:true, message:'已標記 1 則為已讀'}});
    });
    await page.goto(origin + '/');
    await page.waitForFunction(() => document.querySelectorAll('#cats .cat').length === 2);
    await page.waitForFunction(() => (document.getElementById('trk-label') || {}).textContent === '追蹤：關');
    assert.equal(await page.locator('.trk-chip').count(), 0, '關閉時貓身上不能有牌子');

    /* 另一個面板握著單一寫者鎖：這個面板唯讀，按鈕不能寫成「關」（那會叫人去按開啟） */
    current = {enabled:false, passive:true, error:'這份追蹤資料由另一個面板（pid 4242）負責輪詢與寫檔；這個面板只唯讀'};
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => document.getElementById('trk-label').textContent === '追蹤：唯讀');
    assert.match(await page.locator('#trk-open').getAttribute('title'), /pid 4242/);

    current = on;
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => document.querySelectorAll('#cats .trk-chip').length === 1, null, {timeout:10000});
    assert.equal(await page.locator('#activity-open-count').textContent(), '3', '頂列動態入口同步未讀數');
    assert.equal(await page.locator('#activity-open').getAttribute('aria-label'), '3 則未讀的新動態（ClickUp／GitHub）');
    const chip = page.locator('#cats .cat[data-id="aaaa1111"] .trk-chip');
    assert.equal(await chip.textContent(), '🔔2', '未讀數（自己帳號的那則不算）');
    assert.equal(await page.locator('#cats .cat[data-id="bbbb2222"] .trk-chip').count(), 0, '沒綁定的貓沒有牌子');
    assert.match(await page.locator('#trk-label').textContent(), /動態\s*3/);
    const postsTo = re => posts.filter(p => re.test(p.url));
    const waitPosts = async n => { for (let i = 0; i < 50 && posts.length < n; i++) await page.waitForTimeout(100); };

    /* ① 貓身上的牌子 → 打開這隻的詳細資訊，捲到「任務動態」（不是另開清單） */
    await chip.click();
    await page.waitForSelector('#detail.on');
    assert.equal(await page.locator('#tracking-dialog[open]').count(), 0, '點牌子開的是 session 詳細資訊');
    assert.equal(await page.locator('#d-name').textContent(), '綁定的貓');
    const det = page.locator('#d-tracking');
    await page.waitForFunction(() => /這隻貓在追/.test(document.querySelector('#d-tracking').textContent));
    assert.equal(await det.locator('.trk-ev').count(), 3, '這隻的 3 則（含自己帳號那則）都在它的詳細資訊裡');
    assert.equal(await det.locator('.trk-ev.unread').count(), 2);
    assert.equal(await det.locator('[role="tablist"]').count(), 0, '詳情頁不做 tab');
    assert.equal(await det.locator(':scope > ul.trk-list > li.trk-ev').count(), 2, '未讀在上、全列');
    assert.equal(await det.locator('details#d-trk-read:not([open]) summary').textContent(), '已讀 1 則', '已讀收合');
    assert.equal(await det.locator('[data-trk-open-cat]').count(), 0, '已經在這隻的詳細資訊裡，不放「打開這隻」');
    assert.deepEqual(await det.locator('.trk-via').allTextContents(), ['派工單號', 'worktree'], '綁定來源要標出來');
    assert.equal(await det.locator('img').count(), 0, '詳細資訊裡的內文也要跳脫');
    await det.scrollIntoViewIfNeeded();
    await page.screenshot({path: output + '/tracking-detail.png'});
    /* 詳細資訊開著時來了新動態：不用關掉重開就要看到 */
    current = {...on, events: [{key:'cu:86abc1234:v2:comments/77:comment', kind:'comment', head:'新留言', label:'CU-86abc1234',
      title:'t', text:'剛剛才出現', author:'pm', link:'https://app.clickup.com/t/86abc1234?comment=77',
      cats:['aaaa1111'], at:1789108300, read:false, self:false}, ...on.events]};
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => /剛剛才出現/.test(document.querySelector('#d-tracking').textContent), null, {timeout:5000});
    current = on;
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => !/剛剛才出現/.test(document.querySelector('#d-tracking').textContent));
    await det.locator('[data-trk-act="readcat"]').click();
    await waitPosts(1);
    assert.deepEqual(postsTo(/\/read$/)[0].body, {cat:'aaaa1111'}, '詳細資訊的「全部已讀」只動這隻');
    assert.ok(posts[0].token && posts[0].token !== '__TOKEN__', 'POST 要帶面板 token');

    /* ② 詳細資訊 →「在動態清單看」→ 篩好這隻的清單 */
    const workGeometry = () => page.evaluate(() => {
      const rect = selector => {
        const r = document.querySelector(selector).getBoundingClientRect();
        return [r.x, r.y, r.width, r.height].map(n => Math.round(n * 100) / 100);
      };
      return {focus:rect('.focus-view'), term:rect('#right-term'), layout:rect('.work-layout')};
    });
    const beforeFeed = await workGeometry();
    await det.locator('[data-trk-act="open-dialog-cat"]').click();
    await page.waitForSelector('#tracking-dialog[open]');
    assert.deepEqual(await workGeometry(), beforeFeed, '動態 overlay 不能改變 Focus Space、terminal 或工作區幾何');
    const body = page.locator('#trk-body');
    const chipF = body.locator('.trk-filterbar .trk-filter');
    assert.equal(await chipF.getAttribute('title'), '綁定的貓');
    assert.equal(await chipF.locator('button[data-trk-act="unfilter"]').getAttribute('aria-label'), '清除篩選，顯示所有貓的動態');
    assert.equal(await body.locator('[role="tablist"] + .trk-filterbar').count(), 1, '篩選 chip 在 tab 列下方');
    assert.match(await body.textContent(), /未設定 ClickUp token/, '缺 token 要明說');
    /* 頂端紅字：只有未恢復／需處理的（ClickUp 缺 token）；已恢復的 GitHub 錯只在來源區塊黃框 */
    const alert = await body.locator('.trk-alert').textContent();
    assert.match(alert, /ClickUp：未設定 ClickUp token/);
    assert.doesNotMatch(alert, /connection reset/, '已恢復的錯誤不能掛在頂端');
    const warn = body.locator('.trk-src pre.warn');
    assert.equal(await warn.count(), 1);
    assert.match(await warn.textContent(), /2026-09-10 21:51:14 失敗過，之後已恢復[\s\S]*connection reset/, '來源區塊保留原文與時間戳');
    assert.equal(await body.locator('.trk-src pre.bad').count(), 1, '未恢復的在來源區塊仍是紅框');
    assert.equal(await page.locator('#trk-open .trk-warn').count(), 1, '按鈕紅點跟頂端同條件');
    assert.equal(await page.evaluate(() => window.__pwned), undefined, '留言內文要跳脫');
    assert.equal(await body.locator('img').count(), 0);
    const hrefs = await body.locator('a').evaluateAll(as => as.map(a => a.getAttribute('href')));
    assert.ok(hrefs.every(h => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(h)), 'javascript: 連結不能出現：' + hrefs);
    assert.equal(await body.locator('.trk-ev.unread').count(), 2);
    const tabText = async () => body.locator('[role="tab"]').allTextContents();
    /* 第三個 tab「任務進度」是 js/progress.js 的（2026-09-15）；數字是單的張數，不跟貓的篩選 */
    assert.deepEqual(await tabText(), ['未讀 (2)', '已讀 (1)', '任務進度 (0)', '變更流向 (0)'], 'tab 數字是套用篩選後的');
    assert.match(await body.locator('.trk-filterbar').textContent(), /全部貓：未讀 3/);
    assert.match(await body.textContent(), /不穩定，差在：task\/description/, '自檢的不穩定路徑要列出來');
    assert.match(await body.textContent(), /約每 3 輪/);
    assert.equal(await body.locator('.trk-hist').count(), 1);
    assert.match(await body.locator('.trk-hist').textContent(), /v2.*串內回覆被刪除/s);

    /* ②b tab：WAI-ARIA 語意、鍵盤、與篩選 AND 互不重置 */
    const sel = async () => body.locator('[role="tab"][aria-selected="true"]').getAttribute('data-trk-tab');
    const focusedTab = () => page.evaluate(() => document.activeElement && document.activeElement.dataset.trkTab);
    assert.equal(await sel(), 'unread', '預設未讀');
    assert.deepEqual(await body.locator('[role="tab"]').evaluateAll(ts => ts.map(t => [t.tabIndex, t.getAttribute('aria-controls')])),
      [[0, 'trk-panel-unread'], [-1, 'trk-panel-read'], [-1, 'trk-panel-progress'], [-1, 'trk-panel-flow']], 'roving tabindex＋aria-controls');
    await body.locator('#trk-tab-unread').focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await sel(), 'read', '→ 自動啟用');
    assert.equal(await focusedTab(), 'read', '焦點跟著移動（重畫後也要在）');
    assert.equal(await body.locator('#trk-panel-read').isVisible(), true);
    assert.equal(await body.locator('#trk-panel-unread').isHidden(), true);
    assert.equal(await body.locator('#trk-tab-read').getAttribute('tabindex'), '0');
    assert.match(await body.locator('#trk-panel-read').textContent(), /只保留最近 200 則已讀/);
    assert.equal(await body.locator('#trk-panel-read li.trk-ev').count(), 1);
    await page.keyboard.press('Home');
    assert.deepEqual([await sel(), await focusedTab()], ['unread', 'unread'], 'Home');
    await page.keyboard.press('End');
    assert.deepEqual([await sel(), await focusedTab()], ['flow', 'flow'], 'End（第四個 tab：變更流向，2026-09-22）');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'progress', '←');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'read', '←');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'unread', '←');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'flow', '← 在頭會繞到尾');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'progress', '←');
    await page.keyboard.press('ArrowLeft');
    assert.equal(await sel(), 'read', '←');
    await page.evaluate(() => Tracking.refresh());                   // 背景刷新不能把 tab 重置
    await page.waitForTimeout(200);
    assert.equal(await sel(), 'read', '對話框開著期間記住選的 tab');
    assert.equal(await focusedTab(), 'read', '背景重畫不丟焦點');

    /* 名字很長的貓：chip 截斷 24 字加 …，title 放全名 */
    await page.evaluate(() => Tracking.open('cccc3333'));
    const longName = on.bindings.cats.cccc3333.name;
    assert.equal(await body.locator('.trk-filter').getAttribute('title'), longName);
    assert.equal(await body.locator('.trk-filter-name').textContent(), '🐾 ' + Array.from(longName).slice(0, 24).join('') + '…');
    assert.equal(await sel(), 'read', '換篩選不重置 tab');
    assert.deepEqual(await tabText(), ['未讀 (0)', '已讀 (0)', '任務進度 (0)', '變更流向 (0)']);

    /* ③ 清單是一列一列的，每列都有「🐾 貓名」→ 打開那隻的 session */
    await body.locator('[data-trk-act="unfilter"]').click();
    assert.equal(await sel(), 'read', '清篩選不換 tab');
    assert.deepEqual(await tabText(), ['未讀 (3)', '已讀 (1)', '任務進度 (0)', '變更流向 (0)'], '清掉篩選數字跟著變');
    await body.locator('#trk-tab-unread').click();
    const heads = await body.locator('h3').allTextContents();
    assert.ok(heads.findIndex(h => /新動態/.test(h)) < heads.indexOf('開關'), '開著時動態清單在最上面：' + heads);
    assert.equal(await body.locator('#trk-panel-unread ul.trk-list > li.trk-ev').count(), 3, '未讀 tab 只有未讀');
    assert.equal(await body.locator('li.trk-ev [data-trk-open-cat]').count(), 3, '每則動態都有連到 session 的按鈕');
    assert.equal(await body.locator('.trk-tag').textContent(), '補列');
    await page.screenshot({path: output + '/tracking-desktop.png'});
    await body.locator('li.trk-ev [data-trk-open-cat="dead0000"]').click();
    await page.waitForFunction(() => /不在面板上/.test(document.querySelector('#trk-msg').textContent));
    assert.equal(await page.locator('#tracking-dialog[open]').count(), 1, '貓不在了就明說，不要沒反應');
    /* 點動態列的「🐾 貓名」：左側詳情與右側動態 overlay 同時保留，關閉彼此獨立。 */
    await body.locator('li.trk-ev [data-trk-open-cat="aaaa1111"]').first().click();
    await page.waitForSelector('#detail.on');
    assert.equal(await page.locator('#d-name').textContent(), '綁定的貓', '清單上的按鈕打開的是那隻的詳細資訊');
    assert.equal(await page.locator('#detail.on').count(), 1);
    assert.equal(await page.locator('#tracking-dialog[open]').count(), 1, '點動態列不關動態面板：左右要能一起看');
    const sideBySide = await page.evaluate(() => {
      const d = document.getElementById('detail').getBoundingClientRect();
      const f = document.getElementById('tracking-dialog').getBoundingClientRect();
      return {dW: d.width, fW: f.width, detailLeftOfFeed: d.right <= f.left + 1, feedRight: f.left > d.left,
        feedZ: getComputedStyle(document.getElementById('tracking-dialog')).zIndex};
    });
    assert.ok(sideBySide.dW > 0 && sideBySide.fW > 0 && sideBySide.detailLeftOfFeed && sideBySide.feedRight
      && Number(sideBySide.feedZ) >= 20, '詳情在左、動態 overlay 在右，兩者都看得到：' + JSON.stringify(sideBySide));
    /* 關掉其中一塊不會把另一塊一起關掉 */
    await page.click('#trk-close');
    await page.waitForFunction(() => !document.querySelector('#tracking-dialog[open]'));
    assert.equal(await page.locator('#detail.on').count(), 1, '關動態不能把詳情一起關掉');
    const beforeTopbarFeed = await workGeometry();
    await page.click('#activity-open');
    await page.waitForSelector('#tracking-dialog[open]');
    assert.equal(await page.locator('#activity-open').getAttribute('aria-expanded'), 'true', '頂列入口可開啟動態');
    assert.deepEqual(await workGeometry(), beforeTopbarFeed, '頂列入口開啟 overlay 也不能推擠 Focus Space 或 terminal');
    await page.evaluate(() => closeDetail());
    assert.equal(await page.locator('#detail.on').count(), 0);
    assert.equal(await page.locator('#tracking-dialog[open]').count(), 1, '關詳情不能把動態一起關掉');

    /* ④ 單則已讀、清單的全部已讀 */
    await page.evaluate(() => { document.getElementById('tracking-dialog').close(); Tracking.open(null); });
    await page.waitForSelector('#tracking-dialog[open]');
    assert.equal(await sel(), 'unread', '關掉重開回到未讀');
    const REV = 'gh:Acme/app#7:review:55';
    const row = body.locator('#trk-panel-unread li.trk-ev', {has: page.locator(`[data-trk-read="${REV}"], [data-trk-undo="${REV}"]`)});
    await body.locator(`[data-trk-read="${REV}"]`).click();
    await waitPosts(2);
    assert.deepEqual(postsTo(/\/read$/)[1].body, {keys:[REV]});
    await page.waitForFunction(() => /未讀 \(2\)/.test(document.getElementById('trk-tab-unread').textContent));  // 伺服器已說已讀、重畫過了
    assert.equal(await row.count(), 1, '點已讀不立即跳列');
    assert.match(await row.getAttribute('class'), /\bpending\b/);
    assert.match(await row.locator('.trk-acts').textContent(), /已讀 · 復原/);
    await row.locator(`[data-trk-undo="${REV}"]`).click();
    for (let i = 0; i < 50 && !postsTo(/\/unread$/).length; i++) await page.waitForTimeout(100);
    assert.deepEqual(postsTo(/\/unread$/)[0].body, {keys:[REV]}, '復原送 unread');
    await page.waitForFunction(() => /未讀 \(3\)/.test(document.getElementById('trk-tab-unread').textContent));
    assert.doesNotMatch(await row.getAttribute('class'), /pending/);
    await body.locator(`[data-trk-read="${REV}"]`).click();
    await page.waitForFunction(() => /未讀 \(2\)/.test(document.getElementById('trk-tab-unread').textContent));
    await page.screenshot({path: output + '/tracking-pending.png'});
    await body.locator('#trk-tab-read').click();                     // 切 tab 才移走
    assert.equal(await body.locator(`#trk-panel-read [data-trk-read="${REV}"], #trk-panel-read [data-trk-undo="${REV}"]`).count(), 0);
    assert.equal(await body.locator('#trk-panel-read li.trk-ev').count(), 2, '移到已讀 tab');
    await body.locator('#trk-tab-unread').click();
    assert.equal(await body.locator('#trk-panel-unread li.trk-ev').count(), 2);
    assert.equal(await body.locator('.trk-ev.pending').count(), 0);
    const nRead = postsTo(/\/read$/).length;
    await body.locator('[data-trk-act="readall"]').click();
    for (let i = 0; i < 50 && postsTo(/\/read$/).length === nRead; i++) await page.waitForTimeout(100);
    assert.deepEqual(postsTo(/\/read$/)[nRead].body, {all:true}, '沒篩選時「全部已讀」是全部');

    /* 未讀 0 則：仍停在未讀（不自動跳），空狀態附切到已讀的連結 */
    current = {...current, unread:0, alerts:[], events: current.events.map(e => ({...e, read:true}))};
    await page.evaluate(() => { document.getElementById('tracking-dialog').close(); Tracking.open(null); });
    await page.waitForFunction(() => /未讀 \(0\)/.test((document.getElementById('trk-tab-unread') || {}).textContent || ''));
    assert.equal(await sel(), 'unread', '0 則不自動跳到已讀');
    assert.equal(await body.locator('.trk-alert').count(), 0, '沒有 alerts 就沒有頂端紅字（即使來源有 last_error）');
    const go = body.locator('#trk-panel-unread [data-trk-tab-go="read"]');
    assert.equal(await go.textContent(), '已讀 4 則 →');
    await go.click();
    assert.deepEqual([await sel(), await focusedTab()], ['read', 'read']);
    current = on;
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => /未讀 \(3\)/.test(document.getElementById('trk-tab-unread').textContent));

    /* ⑤ 釘選 PR／issue ＋ GitHub 通知帶進來的目標（2026-09-15） */
    current = {...on, watch: WATCH};
    await page.evaluate(() => Tracking.refresh());
    await page.waitForSelector('#trk-pin-input');
    const pinPosts = () => posts.filter(p => /\/(pin|unpin)$/.test(p.url));
    const pinMsg = () => page.locator('#trk-pin-msg').textContent();
    const submitPin = async url => {
      await body.locator('#trk-pin-input').fill(url);
      await body.locator('[data-trk-form="pin"] button[type="submit"]').click();
    };
    const BAD = 'https://gitlab.com/example-org/x/issues/1';
    await submitPin(BAD);
    await page.waitForFunction(() => /格式不符/.test(document.getElementById('trk-pin-msg').textContent));
    assert.equal(pinPosts().length, 0, '格式不對的網址不送出');
    assert.equal(await body.locator('#trk-pin-input').inputValue(), BAD, '錯的網址留在框裡讓人改');
    await page.evaluate(() => Tracking.refresh());                   // 背景刷新不能清掉框裡的字
    await page.waitForTimeout(200);
    assert.equal(await body.locator('#trk-pin-input').inputValue(), BAD);
    await submitPin('https://github.com/example-org/moviehop/pull/1');   // 格式對、伺服器拒絕（非 example-org）
    for (let i = 0; i < 50 && pinPosts().length < 1; i++) await page.waitForTimeout(100);
    await page.waitForFunction(() => /只收這些 org/.test(document.getElementById('trk-pin-msg').textContent));
    assert.equal(await body.locator('#trk-pin-input').inputValue(), 'https://github.com/example-org/moviehop/pull/1', '被拒絕也留著');
    await submitPin(PIN_URL);
    for (let i = 0; i < 50 && pinPosts().length < 2; i++) await page.waitForTimeout(100);
    assert.deepEqual(pinPosts()[1].body, {url: PIN_URL});
    assert.ok(pinPosts()[1].token && pinPosts()[1].token !== '__TOKEN__', '釘選 POST 要帶面板 token');
    await page.waitForFunction(id => !!document.querySelector('[data-trk-unpin="' + id + '"]'), PIN_ID);
    assert.equal(await body.locator('#trk-pin-input').inputValue(), '', '加入成功才清空');
    assert.match(await pinMsg(), /已加入追蹤/);
    const pinRow = body.locator('li.trk-pin-row');
    assert.equal(await pinRow.count(), 1, '貼了就出現在清單');
    assert.deepEqual(await pinRow.locator('.trk-via').allTextContents(), ['釘選']);
    /* 有動態時進未讀，列上標來源，沒有綁 session 就不放貓按鈕 */
    current = {...current, events: [...WATCH_EVENTS, ...on.events]};
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => /未讀 \(5\)/.test(document.getElementById('trk-tab-unread').textContent));
    await body.locator('#trk-tab-unread').click();                   // 前一段（0 則→已讀連結）停在「已讀」tab
    const pinEv = body.locator('#trk-panel-unread li.trk-ev', {hasText: 'VCC 可以繼續'});
    assert.deepEqual(await pinEv.locator('.trk-via').allTextContents(), ['釘選']);
    assert.equal(await pinEv.locator('[data-trk-open-cat]').count(), 0, '沒有綁 session 的動態不放「🐾 貓名」');
    const notEv = body.locator('#trk-panel-unread li.trk-ev', {hasText: 'GitHub 通知：被提及'});
    assert.deepEqual(await notEv.locator('.trk-via').allTextContents(), ['GitHub 通知']);
    assert.equal(await notEv.locator('a').count(), 0, 'javascript: 連結不畫');
    /* 通知帶進來的清單：reason、收尾中、已關閉、排隊中 */
    await body.locator('#trk-threads summary').click();
    const threadText = await body.locator('#trk-threads').textContent();
    for (const re of [/example-auth#241/, /被提及/, /收尾中/, /已關閉/, /排隊中/]) assert.match(threadText, re);
    assert.equal(await body.locator('#trk-threads .trk-via').first().textContent(), 'GitHub 通知');
    assert.equal(await body.locator('img').count(), 0, '釘選／通知／動態的外部文字都要跳脫');
    assert.equal(await page.evaluate(() => window.__pwned), undefined);
    assert.match(threadText, /<img src=x onerror/, '跳脫後原文照樣看得到');
    const hrefs2 = await body.locator('a').evaluateAll(as => as.map(a => a.getAttribute('href')));
    assert.ok(hrefs2.every(h => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(h)), 'javascript: 連結不能出現：' + hrefs2);
    await body.locator('.trk-watch').scrollIntoViewIfNeeded();
    await page.screenshot({path: output + '/tracking-pins.png'});
    await body.locator(`[data-trk-unpin="${PIN_ID}"]`).click();
    for (let i = 0; i < 50 && pinPosts().length < 3; i++) await page.waitForTimeout(100);
    assert.deepEqual(pinPosts()[2].body, {id: PIN_ID}, '停止追蹤送 unpin');
    await page.waitForFunction(() => !document.querySelector('li.trk-pin-row'));
    assert.match(await pinMsg(), /已停止追蹤/);
    current = on;
    await page.evaluate(() => Tracking.refresh());
    await page.waitForFunction(() => /未讀 \(3\)/.test(document.getElementById('trk-tab-unread').textContent));

    /* token：打到一半時背景刷新不能清掉；送出後輸入框清空、畫面上不留 token */
    const secret = 'pk_12345678_' + 'A'.repeat(32);
    await body.locator('#trk-token-input').fill(secret);
    await page.evaluate(() => Tracking.refresh());
    await page.waitForTimeout(300);
    assert.equal(await body.locator('#trk-token-input').inputValue(), secret, '背景刷新把打到一半的 token 清掉了');
    await body.locator('[data-trk-form="token"] button[type="submit"]').click();
    for (let i = 0; i < 50 && !posts.some(p => /\/token$/.test(p.url)); i++) await page.waitForTimeout(100);
    const tp = posts.filter(p => /\/token$/.test(p.url));
    assert.equal(tp.length, 1);
    assert.deepEqual(tp[0].body, {token: secret});
    assert.ok(!(await page.content()).includes(secret), 'token 不能留在 DOM 裡');

    await page.setViewportSize({width:390, height:844});
    await page.waitForTimeout(200);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 0, 'mobile 不能水平溢出：' + overflow);
    const mobileFeed = await page.$eval('#tracking-dialog', el => {
      const r = el.getBoundingClientRect();
      return {position:getComputedStyle(el).position, left:r.left, top:r.top, width:r.width, height:r.height};
    });
    assert.ok(mobileFeed.position === 'fixed' && Math.abs(mobileFeed.left) <= 1 && Math.abs(mobileFeed.top) <= 1
      && mobileFeed.width >= 389 && mobileFeed.height >= 843,
      'mobile 動態要全螢幕浮在最上層：' + JSON.stringify(mobileFeed));
    await page.screenshot({path: output + '/tracking-mobile.png'});
    /* Esc：動態面板 2026-09-16 起是 show()（非 modal），瀏覽器不再幫它關——
       關誰改由 panel.html 的 keydown 決定（焦點在哪關哪，都不在就關最後打開的那一塊）。
       這裡焦點不在任何一塊（剛按完一顆被重畫掉的按鈕），最後打開的是動態，所以關動態。 */
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.querySelector('#tracking-dialog[open]'));
    assert.deepEqual(errors, []);
    console.log('PASS: recovered error only in source block (not top), tabs aria+keyboard (arrows/Home/End, focus kept across refresh),',
      'counts follow filter, tab and filter independent, long-name chip clipped, read-in-place + undo then moves on tab switch,',
      'zero-unread stays on unread with link, detail unread-first + collapsed read;',
      'off state, chip only on bound cat, chip opens that session detail with its own activity + binding sources,',
      'detail read-all posts {cat}, detail→filtered list, every row links to its session, missing cat is reported,',
      'escaping, link allowlist, read POST with token, selfcheck + history render,',
      'token survives refresh then is posted once and wiped, mobile, no JS errors;',
      'pin: bad URL blocked client-side and kept, server refusal shown, valid pin listed with badge, pinned/notification events in unread with source badge,',
      'thread list reason/closing/closed/queued, all external text escaped, javascript: links dropped, unpin posts {id}.');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
