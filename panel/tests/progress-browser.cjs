/* 任務進度前端的瀏覽器測試。/api/state、/api/tracking、/api/tasks/progress 都是假的——不會開啟追蹤、不打外部。
 *
 *   PANEL_ORIGIN=http://127.0.0.1:<port> node tests/progress-browser.cjs
 *
 * 驗：任務進度分頁、「只看未上 prod」篩選、徽章、部分 k/n、連結白名單、XSS、貓詳細資訊的精簡版、關閉時的說明。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));
const origin = process.env.PANEL_ORIGIN || 'http://127.0.0.1:8797';
const output = process.env.QA_OUT || '/private/tmp/workroom-progress-qa';
const XSS = '<img src=x onerror="window.__pwned=1">';

const cats = [{id:'aaaa1111', name:'綁定的貓', group:'working', pose:'typing', says:[]},
              {id:'bbbb2222', name:'沒綁定的貓', group:'working', pose:'typing', says:[]}];
const state = {at:'fixture', capacity:{busy:2, load:0.5, awaiting:0}, cats};
const st = (s, done, total, extra) => Object.assign({state:s, done:done || 0, total:total || 0, reason:''}, extra || {});
const prSt = (s, detail, reason) => ({state:s, at:'', detail:detail || '', reason:reason || ''});
const all = s => ({develop:prSt(s), dev:prSt(s), main:prSt(s), release:prSt(s), prod:prSt(s)});
const tracking = {enabled:true, interval_s:600, deep_every_s:1800, deep_every_rounds:3, next_at:'', last_round:{}, alerts:[],
  sources:{clickup:{configured:true, token_from:'~/.cat-cafe-panel/clickup-token', token_warn:''}, github:{configured:true}},
  selfcheck:{results:[]}, watch:{orgs:['example-org'], pin_cap:50, pins:[], threads:[], pins_error:''},
  bindings:{at:'', notes:[], cats:{aaaa1111:{name:'綁定的貓', group:'working', targets:['cu:86zz00015']}},
    targets:[{id:'cu:86zz00015', source:'clickup', kind:'task', label:'CU-86zz00015', url:'https://app.clickup.com/t/86zz00015',
      cats:['aaaa1111'], why:{aaaa1111:['派工單號']}, via:{aaaa1111:['intent']}, version:1, root:'x', history:[]}]},
  unread:3, read_count:0, unread_by_cat:{aaaa1111:1}, events:[
    /* 動態 ↔ 任務（2026-09-15 追加）：通知來的 #7315 掛上單號＋綁定的貓；portal-api#138 的單不在任務進度裡；第三則沒有單號 */
    {key:'gh:example-org/example-repo#7315:v2:ci:ci', kind:'ci', head:'CI 通過', label:'example-repo#7315', title:'fix [CU-86zz00015]',
     text:'', author:'', link:'https://github.com/example-org/example-repo/pull/7315/checks', cats:['aaaa1111'], via:['notification'], source:'github',
     at:1789108400, read:false, self:false, task:{id:'86zz00015', name:'[1445] 供應商匯出' + XSS, url:'javascript:alert(3)'}},
    {key:'gh:example-org/example-portal-api#138:v3:comments/9:comment', kind:'comment', head:'新留言', label:'example-portal-api#138',
     title:'[CU-86zz00017]', text:'x', author:'max', link:'https://github.com/example-org/example-portal-api/pull/138', cats:[], via:['notification'],
     /* url 故意跟單號組出來的不同（仍在白名單內）：第一版兩者相同，「用事件帶來的 url」突變存活 */
     source:'github', at:1789108300, read:false, self:false, task:{id:'86zz00017', url:'https://app.clickup.com/t/SOMETHING-ELSE'}},
    {key:'gh:example-org/example-auth#241:v2:comments/1:comment', kind:'comment', head:'新留言', label:'example-auth#241', title:'沒有單號',
     text:'y', author:'max', link:'https://github.com/example-org/example-auth/issues/241', cats:[], via:['notification'], source:'github',
     at:1789108200, read:false, self:false, task:{id:'<b>bad</b>', url:'javascript:alert(4)'}}]};
const progress = {enabled:true, passive:false, slug:'example-org/example-repo', last_round_at:'2026-09-15T08:05:00Z', last_round_s:47.6, error:'',
  env:{develop:'13dddd43cf', main:'313f4204bc', prod_version:'2.46.4', prod_from:'kubectl：example-server-ap-* 的 image tag', prod_error:'',
       dev_last:{sha:'72b073e499', at:'2026-09-15T06:14:18Z'}, dev_error:''},
  more:29, notes:[], cadence:{round_s:300, clickup_s:600, ticket_cap:60},
  sources:{kubectl:{error:'', last_ok_at:'x'}, github:{error:'GitHub HTTP 502 ' + XSS, error_at:'x'}},
  tickets:[
    {id:'86zz00015', name:'[1445] 供應商匯出' + XSS, status:'fixing', url:'https://app.clickup.com/t/86zz00015', assignees:[], origins:['assigned','session'], cats:['aaaa1111'],
     stages:{develop:st('done',2,2), dev:st('partial',1,2), main:st('done',2,2), release:st('partial',1,2), prod:st('partial',1,2)},
     prs:[{number:7080, title:'舊的', state:'closed', merged:true, base:'main', url:'https://github.com/example-org/example-repo/pull/7080', ci:{verdict:'success', failed:[]}, stages:all('done'), sha:'aaa'},
          {number:7315, title:'繁中' + XSS, state:'closed', merged:true, base:'main', url:'javascript:alert(1)', ci:{verdict:'failure', failed:['unit-test' + XSS]},
           stages:{develop:prSt('done','內容已含（非祖先）'), dev:prSt('pending','', 'develop 已含，但之後還沒有成功的 dev 部署'), main:prSt('done'), release:prSt('pending'), prod:prSt('pending')}, sha:'43b3eecc45'}]},
    {id:'86zz00013', name:'[CF1017]表單內匯出附件', status:'ready to prod', url:'https://app.clickup.com/t/86zz00013', assignees:[], origins:['assigned'], cats:[],
     stages:{develop:st('done',5,5), dev:st('done',5,5), main:st('done',5,5), release:st('done',6,6), prod:st('done',6,6)},
     prs:[{number:7308, title:'hotfix', state:'closed', merged:true, base:'hotfix/v2.46.3', url:'https://github.com/example-org/example-repo/pull/7308', ci:{verdict:'success', failed:[]}, stages:all('done'), sha:'62ffcf5ad5'}]},
    {id:'86zz00002', name:'勞報 M1', status:'rd reviewed', url:'javascript:alert(2)', assignees:[], origins:['assigned'], cats:[],
     stages:{develop:st('done',3,3), dev:st('done',3,3), main:st('unknown',0,3,{reason:'#7300：合併模擬有衝突' + XSS}), release:st('pending',0,3), prod:st('unknown',0,3)},
     prs:[]},
  ]};

(async()=>{
  fs.mkdirSync(output, {recursive:true});
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless:true});
  let failures = 0;
  const check = async (name, fn) => { try { await fn(); console.log('ok   ' + name); } catch (e) { failures++; console.log('FAIL ' + name + '：' + e.message); } };
  try {
    const page = await browser.newPage({viewport:{width:1440, height:1000}});
    const errors = [], posts = [];
    let current = progress;
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/api/state', r => r.fulfill({json:state}));
    await page.route('**/api/tracking', r => r.fulfill({json:tracking}));
    await page.route('**/api/tasks/progress', r => r.fulfill({json:current}));
    const trkPosts = [];
    await page.route('**/api/tracking/*', r => { trkPosts.push({url:r.request().url(), body:r.request().postDataJSON()}); r.fulfill({json:{ok:true, message:'ok'}}); });
    page.on('request', r => { if (r.method() === 'POST' && /tasks\/progress/.test(r.url())) posts.push(r.url()); });
    await page.goto(origin + '/');
    await page.waitForFunction(() => document.querySelectorAll('#cats .cat').length === 2);
    await page.waitForFunction(() => window.TaskProgress && TaskProgress.count() === 3, null, {timeout:10000});

    await page.locator('#trk-open').click();
    await page.waitForSelector('#tracking-dialog[open]');
    const body = page.locator('#trk-body');

    await check('分頁存在、數字是單的張數、切過去才顯示', async () => {
      assert.deepEqual(await body.locator('[role="tab"]').allTextContents(), ['未讀 (3)', '已讀 (0)', '任務進度 (3)', '變更流向 (0)']);
      assert.equal(await body.locator('#trk-panel-progress').isHidden(), true);
      await body.locator('#trk-tab-progress').click();
      assert.equal(await body.locator('#trk-panel-progress').isVisible(), true);
      assert.equal(await body.locator('#trk-tab-progress').getAttribute('aria-selected'), 'true');
    });
    const panel = body.locator('#trk-panel-progress');
    await check('每張單一列、還有 N 張沒列、環境說明', async () => {
      assert.equal(await panel.locator('tbody tr').count(), 3);
      assert.match(await panel.locator('.tp-more').textContent(), /還有 29 張沒列/);
      assert.match(await panel.locator('.tp-env').textContent(), /prod 跑 2\.46\.4/);
    });
    await check('徽章：✅／⏳（部分 k/n）／?', async () => {
      const row = panel.locator('tr[data-tp-ticket="86zz00015"]');
      assert.equal(await row.locator('[data-tp-stage="develop"] .tp-badge').textContent(), '✅');
      assert.equal(await row.locator('[data-tp-stage="prod"] .tp-badge').getAttribute('data-tp-state'), 'partial');
      assert.equal(await row.locator('[data-tp-stage="prod"] .tp-badge').textContent(), '⏳');
      assert.equal(await row.locator('[data-tp-stage="prod"] .tp-frac').textContent(), '1/2');
      const unk = panel.locator('tr[data-tp-ticket="86zz00002"] [data-tp-stage="main"] .tp-badge');
      assert.equal(await unk.textContent(), '❔');
      assert.match(await unk.getAttribute('title'), /判定不出.*合併模擬有衝突/);
      assert.match(await panel.locator('tr[data-tp-ticket="86zz00002"]').textContent(), /還沒發 PR/);
      assert.match(await panel.locator('tr[data-tp-ticket="86zz00015"]').textContent(), /CI❌/);
    });
    await check('連結白名單：單號開 ClickUp、PR 開 GitHub、javascript: 不畫', async () => {
      const hrefs = await panel.locator('a').evaluateAll(as => as.map(a => a.getAttribute('href')));
      assert.ok(hrefs.length >= 4);
      assert.ok(hrefs.every(h => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(h)), hrefs.join(' '));
      assert.equal(await panel.locator('a[href="https://app.clickup.com/t/86zz00015"]').textContent(), 'CU-86zz00015');
      assert.equal(await panel.locator('a[href$="/pull/7080"]').textContent(), '#7080');
      assert.equal(await panel.locator('tr[data-tp-ticket="86zz00015"] .tp-pr').nth(1).locator('a').count(), 0, '#7315 的 javascript: 網址不成連結');
      assert.equal(await panel.locator('tr[data-tp-ticket="86zz00002"] a').count(), 0);
    });
    await check('XSS：外部文字全部跳脫', async () => {
      assert.equal(await page.locator('#tracking-dialog img').count(), 0);
      assert.equal(await page.evaluate(() => window.__pwned), undefined);
      assert.match(await panel.locator('.trk-note.bad').first().textContent(), /GitHub PR：GitHub HTTP 502 <img/);
    });
    await check('只看未上 prod', async () => {
      await panel.locator('[data-tp-filter]').check();
      await page.waitForFunction(() => document.querySelectorAll('#trk-panel-progress tbody tr').length === 2);
      assert.equal(await body.locator('#trk-panel-progress tr[data-tp-ticket="86zz00013"]').count(), 0, 'prod 全到的那張不列');
      assert.equal(await body.locator('#trk-panel-progress [data-tp-filter]').isChecked(), true, '重畫後勾選狀態留著');
      await page.screenshot({path: output + '/progress-tab.png'});
      await body.locator('#trk-panel-progress [data-tp-filter]').uncheck();
      await page.waitForFunction(() => document.querySelectorAll('#trk-panel-progress tbody tr').length === 3);
    });
    await check('分頁鍵盤：從已讀按 → 到任務進度', async () => {
      await body.locator('#trk-tab-read').click();
      await body.locator('#trk-tab-read').focus();
      await page.keyboard.press('ArrowRight');
      assert.equal(await body.locator('[role="tab"][aria-selected="true"]').getAttribute('data-trk-tab'), 'progress');
    });
    await check('動態列的單號牌：任務進度有的是按鈕、沒有的連 ClickUp、格式不對的不畫、跳脫', async () => {
      await body.locator('#trk-tab-unread').click();
      const rows = body.locator('#trk-panel-unread li.trk-ev');
      assert.equal(await rows.count(), 3);
      const chip1 = rows.nth(0).locator('.trk-task');
      assert.equal(await chip1.evaluate(el => el.tagName), 'BUTTON');
      assert.equal(await chip1.getAttribute('data-trk-task'), '86zz00015');
      assert.match(await chip1.textContent(), /^86zz00015 \[1445\] 供應商匯出<img/);
      const chip2 = rows.nth(1).locator('a.trk-task');
      assert.equal(await chip2.getAttribute('href'), 'https://app.clickup.com/t/86zz00017', '網址用單號組，不用事件帶來的 url');
      assert.equal(await rows.nth(2).locator('.trk-task').count(), 0, '單號格式不對：不畫');
      /* 來源區塊本來就有 <b>（面板自己的標題），只看動態列裡有沒有被外部文字注入的元素 */
      assert.equal(await body.locator('li.trk-ev img, li.trk-ev b').count(), 0);
      const hrefs = await body.locator('a').evaluateAll(as => as.map(a => a.getAttribute('href')));
      assert.ok(hrefs.every(h => /^https:\/\/(app\.clickup\.com|github\.com)\//.test(h)), hrefs.join(' '));
      assert.equal(await page.evaluate(() => window.__pwned), undefined);
    });
    await check('點單號牌 → 任務進度那一列', async () => {
      await body.locator('#trk-panel-unread [data-trk-task="86zz00015"]').click();
      assert.equal(await body.locator('[role="tab"][aria-selected="true"]').getAttribute('data-trk-tab'), 'progress');
      assert.equal(await body.locator('#trk-panel-progress tr[data-tp-ticket="86zz00015"].tp-hl').count(), 1);
      assert.equal(await body.locator('#trk-panel-progress tr.tp-hl').count(), 1);
    });
    await check('依單號篩動態（看動態 → chip ✕），篩選下全部已讀只送篩出來的鍵', async () => {
      await body.locator('#trk-panel-progress [data-trk-task-filter="86zz00015"]').click();
      assert.equal(await body.locator('[role="tab"][aria-selected="true"]').getAttribute('data-trk-tab'), 'unread');
      assert.equal(await body.locator('#trk-panel-unread li.trk-ev').count(), 1);
      assert.match(await body.locator('.trk-filter-task').textContent(), /單 86zz00015/);
      assert.deepEqual(await body.locator('[role="tab"]').allTextContents(), ['未讀 (1)', '已讀 (0)', '任務進度 (3)', '變更流向 (0)']);
      await body.locator('#trk-panel-unread [data-trk-act="readall"]').click();
      for (let i = 0; i < 50 && !trkPosts.length; i++) await page.waitForTimeout(100);
      assert.deepEqual(trkPosts[0].body, {keys:['gh:example-org/example-repo#7315:v2:ci:ci']});
      await body.locator('[data-trk-act="untask"]').click();
      assert.equal(await body.locator('#trk-panel-unread li.trk-ev').count(), 3);
      assert.equal(await body.locator('.trk-filter-task').count(), 0);
    });
    await page.locator('#trk-close').click();

    await check('貓詳細資訊：綁定的單有精簡版，沒綁的沒有', async () => {
      await page.evaluate(() => Tracking.openSession('aaaa1111'));   // 場景的 SVG 會蓋住貓，直接走牌子用的同一條路
      await page.waitForSelector('#detail.on');
      await page.waitForFunction(() => document.querySelector('#d-tracking .tp-compact'));
      const box = page.locator('#d-tracking .tp-compact');
      assert.equal(await box.count(), 1);
      assert.equal(await box.getAttribute('data-tp-ticket'), '86zz00015');
      const order = await page.evaluate(() => {
        const sec = document.getElementById('d-tracking'), compact = sec.querySelector('.tp-compact');
        const muted = Array.from(sec.querySelectorAll('.muted')).find(m => /這隻貓在追/.test(m.textContent));
        return !!(compact.compareDocumentPosition(muted) & Node.DOCUMENT_POSITION_FOLLOWING);
      });
      assert.ok(order, '精簡版在「這隻貓在追」上方');
      assert.equal(await box.locator('img').count(), 0);
      assert.equal(await box.locator('[data-tp-stage="prod"] .tp-badge').textContent(), '⏳');
      await page.screenshot({path: output + '/progress-detail.png'});
      await page.evaluate(() => Tracking.openSession('bbbb2222'));
      await page.waitForFunction(() => /沒綁定的貓/.test(document.getElementById('d-name').textContent));
      assert.equal(await page.locator('#d-tracking .tp-compact').count(), 0);
    });

    await check('關閉時說明零呼叫；唯讀時顯示原因', async () => {
      current = {enabled:false, passive:false, tickets:[]};
      await page.evaluate(() => Tracking.refresh());
      await page.evaluate(() => Tracking.open(null));
      await page.locator('#trk-tab-progress').click();
      assert.match(await page.locator('#trk-panel-progress').textContent(), /零對外呼叫/);
      current = {enabled:false, passive:true, error:'這份追蹤資料由另一個面板（pid 4242）負責', tickets:[]};
      await page.evaluate(() => Tracking.refresh());
      assert.match(await page.locator('#trk-panel-progress').textContent(), /pid 4242/);
    });
    await check('不發任何 POST、沒有 JS 錯誤', async () => {
      assert.deepEqual(posts, []);
      assert.deepEqual(errors, []);
    });
  } finally {
    await browser.close();
  }
  console.log(failures ? `${failures} 項失敗` : '全部通過');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error('例外', e); process.exit(2); });
