/* 變更流向前端的瀏覽器測試。/api/state、/api/tracking、/api/tasks/progress 都是假的——不會開啟追蹤、不打外部。
 *
 *   PANEL_ORIGIN=http://127.0.0.1:<port> node tests/change-flow-browser.cjs
 *   （或 python3 tests/run-browser-engines.py -k change-flow：自己起這份 checkout 的面板，兩個引擎）
 *
 * 驗：第四個分頁、A／停留／C／B（依 tag 摺疊）／判定不出／已排除、⚠️ 超過門檻只跟著伺服器的 over、
 * ❔ 的原因、連結白名單、XSS、**沒有任何按鈕與 POST**、關閉時的說明。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));
const origin = process.env.PANEL_ORIGIN || 'http://127.0.0.1:8797';
const output = process.env.QA_OUT || '/private/tmp/workroom-change-flow-qa';
const XSS = '<img src=x onerror="window.__pwned=1">';
const U = n => 'https://github.com/example-org/example-repo/pull/' + n;

const state = {at:'fixture', capacity:{busy:0, load:0, awaiting:0}, cats:[]};
const tracking = {enabled:true, interval_s:600, deep_every_s:1800, deep_every_rounds:3, next_at:'', last_round:{}, alerts:[],
  sources:{clickup:{configured:true, token_from:'x', token_warn:''}, github:{configured:true}}, selfcheck:{results:[]},
  watch:{orgs:['example-org'], pin_cap:50, pins:[], threads:[], pins_error:''},
  bindings:{at:'', notes:[], cats:{}, targets:[]}, unread:0, read_count:0, unread_by_cat:{}, events:[]};
const s = (state, detail, reason) => ({state, detail:detail || '', reason:reason || ''});
const flow = {days:30, lag_hours:24, at:'2026-09-22T05:00:00Z',
  counts:{merged:418, unmerged_main:48, A:2, slow:2, B:3, C:1, excluded:1, unknown:1},
  A:[{number:7486, title:'累加' + XSS, url:U(7486), merged_at:'2026-09-22T03:29:31Z', develop:s('unknown', '', '合併模擬有衝突，判定不出是否已在 develop'), lag:null, mentioned_by:[7508]},
     {number:7401, title:'沒進 develop', url:'javascript:alert(1)', merged_at:'2026-09-19T00:00:00Z', develop:s('pending'), lag:{lag_s:3 * 86400 + 5 * 3600, kind:'waiting', over:true}},
     {number:7499, title:'剛合', url:U(7499), merged_at:'2026-09-22T03:00:00Z', develop:s('pending'), lag:{lag_s:2 * 3600, kind:'waiting', over:false}}],
  slow:[{number:7113, title:'週末', url:U(7113), merged_at:'2026-09-05T06:18:56Z', arrival:{at:'2026-09-07T01:41:39Z', kind:'commit_time', by:0},
         lag:{lag_s:43 * 3600, kind:'commit_time', over:true}},
        {number:7200, title:'由 PR 帶進', url:U(7200), merged_at:'2026-09-10T00:00:00Z', arrival:{at:'2026-09-11T06:00:00Z', kind:'pr_merged', by:7210},
         lag:{lag_s:30 * 3600, kind:'pr_merged', over:true}}],
  C:[{number:6921, title:'deadlock', url:U(6921), state:'open', head:'fix/LeonLi/batch' + XSS, develop:s('done', '祖先'), main:s('pending')}],
  B:[{number:7431, title:'3.0', url:U(7431), release:'v3.0.0（main 線）', envs:{test:s('done'), stg:s('pending'), prod:s('unknown', '', 'prod 衝突')}},
     {number:7432, title:'3.0b', url:U(7432), release:'v3.0.0（main 線）', envs:{test:s('done'), stg:s('pending'), prod:s('pending')}},
     {number:7520, title:'hotfix', url:U(7520), release:'v2.51.7（hotfix 線）', envs:{test:s('unknown', '', '衝突'), stg:s('done'), prod:s('done')}}],
  unknown:[{number:7493, title:'u', url:U(7493), table:'C', reason:'合併模擬有衝突' + XSS}],
  excluded:[{number:7500, title:'chore(main): release 3.0.0', url:U(7500), table:'A', rule:'release_pr', rule_text:'Release PR（release-please）'}]};
const progress = {enabled:true, passive:false, slug:'example-org/example-repo', last_round_at:'x', last_round_s:1, error:'',
  env:{develop:'4ecc49d688', main:'1a72fc945b', prod_version:'2.51.7', prod_from:'kubectl', prod_error:'', dev_last:null, dev_error:'',
       envs:{test:{version:'3.0.0', from:'cd.yml image_tag', error:''}, stg:{version:'', from:'', error:'讀不到' + XSS}}},
  more:0, notes:[], cadence:{round_s:300, clickup_s:600, ticket_cap:60}, sources:{flow:{error:'', s:12.3}}, tickets:[], flow};

(async()=>{
  fs.mkdirSync(output, {recursive:true});
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless:true});
  let failures = 0;
  const check = async (name, fn) => { try { await fn(); console.log('ok   ' + name); } catch (e) { failures++; console.log('FAIL ' + name + '：' + e.message); } };
  try {
    const page = await browser.newPage({viewport:{width:1440, height:1000}});
    const errors = [], writes = [];
    let current = progress;
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (r.method() !== 'GET') writes.push(r.method() + ' ' + r.url()); });
    await page.route('**/api/state', r => r.fulfill({json:state}));
    await page.route('**/api/tracking', r => r.fulfill({json:tracking}));
    await page.route('**/api/tasks/progress', r => r.fulfill({json:current}));
    await page.goto(origin + '/');
    await page.waitForFunction(() => window.ChangeFlow && ChangeFlow.count() === 4, null, {timeout:10000});
    await page.locator('#trk-open').click();
    await page.waitForSelector('#tracking-dialog[open]');
    const body = page.locator('#trk-body');

    await check('第四個分頁：數字＝A＋C', async () => {
      assert.deepEqual(await body.locator('[role="tab"]').allTextContents(), ['未讀 (0)', '已讀 (0)', '任務進度 (0)', '變更流向 (4)']);
      assert.equal(await body.locator('#trk-panel-flow').isHidden(), true);
      await body.locator('#trk-tab-flow').click();
      assert.equal(await body.locator('#trk-panel-flow').isVisible(), true);
    });
    const panel = body.locator('#trk-panel-flow');
    await check('範圍、門檻、環境版本', async () => {
      const env = await panel.locator('.tp-env').textContent();
      assert.match(env, /最近 30 天合併的 PR（418 支）/);
      assert.match(env, /門檻 24 小時/);
      assert.match(env, /test 跑 3\.0\.0/);
      assert.match(env, /stg 讀不到：讀不到<img/);
      assert.match(env, /prod 跑 2\.51\.7/);
    });
    await check('A：未進 develop、⚠️ 只跟著 over、❔ 帶原因', async () => {
      const rows = panel.locator('[data-cf-section="A"] + .tp-scroll tbody tr');
      assert.equal(await rows.count(), 3);
      const unk = panel.locator('tr[data-cf-pr="7486"] [data-cf-state]');
      assert.equal(await unk.textContent(), '❔');
      assert.match(await unk.getAttribute('title'), /判定不出.*合併模擬有衝突/);
      assert.match(await panel.locator('tr[data-cf-pr="7486"]').textContent(), /判定不出/, '判不出就不算停留');
      assert.equal(await panel.locator('tr[data-cf-pr="7486"] [data-cf-hint]').textContent(), '線索：#7508', '線索照畫，徽章仍是 ❔');
      assert.equal(await panel.locator('tr[data-cf-pr="7401"] [data-cf-hint]').count(), 0);
      const over = panel.locator('tr[data-cf-pr="7401"] [data-cf-over]');
      assert.match(await over.textContent(), /⚠️ 3 天 5 小時/);
      assert.equal(await panel.locator('tr[data-cf-pr="7499"] [data-cf-over]').count(), 0, '沒超過門檻：不標');
      assert.match(await panel.locator('tr[data-cf-pr="7499"]').textContent(), /2 小時 0 分/);
    });
    await check('停留：PR 帶進寫 #號、commit 時間寫 ≥', async () => {
      assert.match(await panel.locator('tr[data-cf-pr="7200"]').textContent(), /由 #7210 合進 develop/);
      const t = await panel.locator('tr[data-cf-pr="7113"]').textContent();
      assert.match(t, /≥ 2026-09-07T01:41:39Z（commit 時間）/);
      assert.match(t, /≥ 1 天 19 小時/);
    });
    await check('C 與 B（依 tag 摺疊、新的在上）', async () => {
      assert.equal(await panel.locator('[data-cf-section="C"] + .tp-scroll tbody tr').count(), 1);
      const tags = await panel.locator('details[data-cf-tag] > summary').allTextContents();
      assert.equal(tags.length, 2);
      assert.match(tags[0], /^v3\.0\.0（main 線） 2 支；test 2\/2・stg 0\/2・prod 0\/2/);
      assert.match(tags[1], /v2\.51\.7（hotfix 線）/);
      await panel.locator('details[data-cf-tag="v3.0.0（main 線）"] > summary').click();
      assert.equal(await panel.locator('tr[data-cf-pr="7431"] [data-cf-env="prod"] .tp-badge').textContent(), '❔');
      assert.equal(await panel.locator('tr[data-cf-pr="7432"] [data-cf-env="stg"] .tp-badge').textContent(), '⏳');
    });
    await check('判定不出與已排除：摺疊、寫原因與規則', async () => {
      assert.match(await panel.locator('details[data-cf-section="unknown"] > summary').textContent(), /判定不出.*（1）/);
      assert.match(await panel.locator('details[data-cf-section="excluded"]').textContent(), /Release PR（release-please）/);
    });
    await check('連結只放行 github.com；javascript: 不成連結', async () => {
      const hrefs = await panel.locator('a').evaluateAll(as => as.map(a => a.getAttribute('href')));
      assert.ok(hrefs.length >= 6);
      assert.ok(hrefs.every(h => /^https:\/\/github\.com\//.test(h)), hrefs.join(' '));
      assert.equal(await panel.locator('tr[data-cf-pr="7401"] a').count(), 0);
    });
    await check('XSS：外部文字全部跳脫', async () => {
      assert.equal(await page.locator('#tracking-dialog img').count(), 0);
      assert.equal(await page.evaluate(() => window.__pwned), undefined);
      assert.match(await panel.locator('tr[data-cf-pr="6921"]').textContent(), /fix\/LeonLi\/batch<img/);
    });
    await check('沒有任何按鈕、沒有任何寫入請求（第 2 步才有）', async () => {
      assert.equal(await panel.locator('button, input, form, [data-trk-act]').count(), 0);
      await page.screenshot({path: output + '/change-flow-tab.png', fullPage:true});
      assert.deepEqual(writes, []);
    });
    await check('關閉時說明零呼叫；還沒跑完第一輪', async () => {
      current = {enabled:false, passive:false, tickets:[]};
      await page.evaluate(() => Tracking.refresh());
      await page.locator('#trk-tab-flow').click();
      assert.match(await page.locator('#trk-panel-flow').textContent(), /零對外呼叫/);
      current = {...progress, flow:null};
      await page.evaluate(() => Tracking.refresh());
      assert.match(await page.locator('#trk-panel-flow').textContent(), /第一輪跑完才有/);
    });
    await check('沒有頁面錯誤', async () => { assert.deepEqual(errors, []); });
  } finally {
    await browser.close();
  }
  console.log(failures ? failures + ' 條失敗' : '全部通過');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.log('例外：' + (e && e.stack || e)); process.exit(1); });
