/* 字級四段切換與深色模式（ADR-0019）的瀏覽器測試。
 *
 * 跑法：
 *   python3 tests/run-browser-engines.py -k fontsize     # Chromium 與 WebKit 各一輪（正式）
 *   node tests/fontsize-darkmode-browser.cjs             # 直接跑，截圖寫進 docs/shots/
 *
 * 自己起一份面板（系統給的空 port），三條隔離跟 panel-controls-browser.cjs 一樣：
 * PANEL_NOTES_PATH／PANEL_TRACKING_DIR 指到暫存目錄、/api/state 用固定假資料。
 * **不碰 Leon 的 8787，也不碰真的 ~/.cat-cafe-panel。**
 *
 * 這一支要釘住的東西，以及為什麼每一條都需要對照組：
 *
 *   1. 字級：四段切換 → 重新整理仍在 → localStorage 丟例外時退回預設。
 *      對照組是 100%——沒有它，「倍率有生效」跟「量到的是別的東西」分不出來。
 *   2. zoom 底下的座標：舞台的貓點得到、分隔線拖曳跟著游標、抽屜位置正確、整頁不長捲軸。
 *      這幾條是 CSS zoom 真正的代價（getBoundingClientRect 含 zoom、clientWidth 不含），
 *      而它們**只在 130% 下會壞**，所以每一條都跑兩個倍率。
 *   3. 深色：三態 → 跟隨系統時模擬系統換色 → 對比度（WCAG 相對亮度）→ 舞台只降亮度不變色。
 *   4. 終端：倍率與配色跨 origin 送進去、白名單擋掉非法值、來源不符的訊息被忽略。
 *      這一段用一個**同 origin 的假終端頁**（/js/term.js 本人）跑不了，
 *      所以改成直接對 js/term.js 的兩道檢查做黑箱：見 termMessage()。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';
const shots = path.join(ROOT, 'docs', 'shots');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-appearance-'));
const notesPath = path.join(tmp, 'panel-notes.json');

const cat = (id, name, group, pose, extra) => Object.assign(
  {id, name, group, pose, says: [], tokens: 1200, note: '', detail: '', stale_h: 2, risk: null,
   proc: [], respawnable: false, waking: null}, extra);
const snapshot = {at: '外觀測試 fixture', capacity: {busy: 2, load: 0.4, awaiting: 1, max_awaiting: 4},
  groups: {counts: {}, window_h: 48, hidden: [], missing: []}, liveness_error: '',
  cats: [
    cat('aaaa0001', '等你回話的那支', 'waiting', 'hand', {proc: ['pid=4242']}),
    cat('bbbb0001', '工作中的那支', 'working', 'typing', {proc: ['pid=101']}),
    cat('cccc0001', '交件待看', 'delivered', 'deliver'),
    cat('dddd0001', '停掉了', 'stopped', 'sleep', {respawnable: true}),
  ]};

/* 四段倍率的白名單。**跟 js/prefs.js 的 SCALES 是同一組**；這裡再寫一次是為了讓
   「有人偷偷改了白名單」這件事在測試裡被讀出來，而不是測試跟著改。 */
const SCALES = [0.9, 1, 1.15, 1.3];

function freePort(){
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(String(p))); });
  });
}
function startServer(){
  const env = Object.assign({}, process.env, {PANEL_PORT: PORT, PANEL_HEADLESS: '1',
    PANEL_NOTES_PATH: notesPath, PANEL_TERMINAL: '0',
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

/* ── WCAG 對比度 ─────────────────────────────────────────────────
 * 相對亮度 L = 0.2126R + 0.7152G + 0.0722B（各通道先做 sRGB 反伽瑪），
 * 對比 = (L亮 + .05) / (L暗 + .05)。
 * **底色要往上找**：大部分文字元素自己的 background 是 transparent，
 * 只看它自己會把「白字在白底上」算成 21:1（實測踩過：第一版全綠但畫面是白的）。
 */
const CONTRAST_FN = `(function(){
  function parse(c){
    var m = String(c).match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    var p = m[1].split(',').map(function(x){ return parseFloat(x); });
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  }
  function lum(c){
    var f = [c.r, c.g, c.b].map(function(v){
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2];
  }
  function over(fg, bg){          // fg 有 alpha 時先合成到 bg 上
    var a = fg.a;
    return {r: fg.r * a + bg.r * (1 - a), g: fg.g * a + bg.g * (1 - a), b: fg.b * a + bg.b * (1 - a), a: 1};
  }
  /* 往上找第一個不透明的底。找不到就用白（瀏覽器的預設畫布）。 */
  function backdrop(el){
    var acc = null;
    for (var n = el; n && n.nodeType === 1; n = n.parentElement){
      var c = parse(getComputedStyle(n).backgroundColor);
      if (!c || c.a === 0) continue;
      acc = acc ? over(acc, c) : c;
      if (acc.a >= 1 || c.a >= 1) return acc.a >= 1 ? acc : over(acc, {r:255,g:255,b:255,a:1});
    }
    return acc ? over(acc, {r:255,g:255,b:255,a:1}) : {r:255,g:255,b:255,a:1};
  }
  window.__contrast = function(sel){
    var el = document.querySelector(sel);
    if (!el) return null;
    var cs = getComputedStyle(el);
    var fg = parse(cs.color), bg = backdrop(el);
    if (!fg) return null;
    // opacity 會讓字真的變淡（.muted 那一批就是這樣做的），要算進去
    var op = 1;
    for (var n = el; n && n.nodeType === 1; n = n.parentElement) op *= parseFloat(getComputedStyle(n).opacity || '1');
    fg = over({r: fg.r, g: fg.g, b: fg.b, a: fg.a * op}, bg);
    var a = lum(fg), b = lum(bg);
    return Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100;
  };
})()`;

/* 正文 ≥ 4.5:1、次要文字 ≥ 3:1。兩種模式、每個 skin 都要過。 */
/* 這一支用 PANEL_TERMINAL=0 起面板（不開真的 PTY），所以 .rt-empty／.rt-lane-label
   那幾個屬於終端的元素**根本不在 DOM 裡**。挑的是兩種設定下都畫得出來的元素；
   終端那一格自己的配色另外用 --term-fg／--term-bg 直接算（見 termContrast）。 */
const PRIMARY = ['body', '.brand h1', '.view-heading h2', '.queue-title', '.status-value strong',
                 '.work-table td', '#rt-remote-why', '#detail h2'];
const SECONDARY = ['.status-label', '.queue-meta', '.theme-label', '.qsummary', '.stage-footer',
                   '.queue-label'];

async function contrastReport(page){
  return page.evaluate(({PRIMARY, SECONDARY}) => {
    const out = {};
    for (const sel of PRIMARY.concat(SECONDARY)) out[sel] = window.__contrast(sel);
    return out;
  }, {PRIMARY, SECONDARY});
}

/* 舞台在深色下「只降亮度不變色」：抓 #cafe 的 filter，並比對截圖裡同一個像素的
   **色相比例**。只斷言 filter 字串不夠——有人把它改成 grayscale() 照樣是「有 filter」。 */
async function stageSample(page){
  const box = await page.locator('#stage-viewport').boundingBox();
  const buf = await page.screenshot({clip: {x: box.x + box.width * 0.35, y: box.y + box.height * 0.5, width: 6, height: 6}});
  return buf;
}
async function clickAppearance(page, selector){
  await page.$eval('#appearance-menu', el => { el.open = true; });
  await page.click(selector);
}

(async () => {
  PORT = PORT || await freePort();
  origin = 'http://127.0.0.1:' + PORT;
  const server = startServer();
  let browser = null;
  fs.mkdirSync(shots, {recursive: true});
  try {
    await waitUp(server);
    browser = await chromium.launch({executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true});

    // ══ 1. 字級：四段、保留、非白名單被忽略 ═══════════════════════════
    {
      const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/api/state', r => r.fulfill({json: snapshot}));
      await page.goto(origin + '/?view=focus');
      await page.waitForFunction(() => window.__last && window.__last.cats.length === 4);
      await page.click('#appearance-menu > summary');

      const zoomNow = () => page.evaluate(() => ({
        varValue: getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom').trim(),
        applied: document.body.currentCSSZoom,
        pressed: [...document.querySelectorAll('[data-font-scale]')]
          .filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.fontScale),
        stored: (() => { try { return localStorage.getItem('panel.fontScale'); } catch (e) { return 'THREW'; } })(),
      }));

      let z = await zoomNow();
      assert.deepEqual(z.pressed, ['1'], '對照組：預設是 100%');
      assert.equal(z.varValue, '1');

      for (const s of SCALES) {
        await clickAppearance(page, `[data-font-scale="${s}"]`);
        await page.waitForTimeout(80);
        z = await zoomNow();
        assert.equal(z.varValue, String(s), `--ui-zoom 應為 ${s}`);
        assert.ok(Math.abs(z.applied - s) < 0.001, `body 真的被縮放到 ${s}（量到 ${z.applied}）`);
        assert.deepEqual(z.pressed, [String(s)], `只有 ${s} 那一顆是按下的`);
        assert.equal(z.stored, String(s), 'localStorage 記下來了');
      }

      // 重新整理仍在
      await clickAppearance(page, '[data-font-scale="1.3"]');
      await page.reload();
      await page.waitForFunction(() => window.__last);
      z = await zoomNow();
      assert.equal(z.varValue, '1.3', '重新整理後仍是 130%');
      assert.deepEqual(z.pressed, ['1.3']);

      // 白名單：非法值一律忽略（PanelPrefs.setScale 回 false，且什麼都不動）
      const bad = await page.evaluate(() => {
        const before = getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom').trim();
        const results = [1.2, 0, -1, 9, 1e9, NaN, 'big', null].map(v => PREFS.setScale(v));
        return {before, results, after: getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom').trim()};
      });
      assert.ok(bad.results.every(r => r === false), '非白名單倍率必須全部回 false：' + JSON.stringify(bad.results));
      assert.equal(bad.after, bad.before, '被拒絕的那幾次不能動到目前的倍率');

      // localStorage 丟例外 → 用預設，而且畫面照樣切得動
      const page2 = await browser.newPage({viewport: {width: 1440, height: 1000}});
      await page2.addInitScript(() => {
        Object.defineProperty(window, 'localStorage', {
          get() { throw new Error('SecurityError: storage blocked'); }
        });
      });
      await page2.route('**/api/state', r => r.fulfill({json: snapshot}));
      const err2 = []; page2.on('pageerror', e => err2.push(e.message));
      await page2.goto(origin + '/?view=focus');
      /* 沒等到 __last 的意思是**整個面板沒起來**——js/prefs.js 的 localStorage 一丟例外，
         內嵌 script 就整段死掉。那確實是紅的，但 30 秒的 TimeoutError 讀起來像測試壞了，
         所以在這裡換成講得出原因的斷言（tests/appearance_mutants.py 靠這句話認這一條）。 */
      await page2.waitForFunction(() => window.__last, null, {timeout: 8000}).catch(() => {
        throw new assert.AssertionError({
          message: 'localStorage 丟例外時面板整個沒起來——讀寫沒包 try/catch'});
      });
      assert.equal(await page2.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom').trim()),
        '1', 'localStorage 丟例外 → 退回 100%');
      await page2.click('#appearance-menu > summary');
      await clickAppearance(page2, '[data-font-scale="1.15"]');
      await page2.waitForTimeout(80);
      assert.equal(await page2.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom').trim()),
        '1.15', '記不住也要照樣生效');
      assert.deepEqual(err2, [], 'localStorage 丟例外不該冒出未捕捉的錯誤');
      await page2.close();

      assert.deepEqual(errors, [], 'pageerror');
      await page.close();
    }

    // ══ 2. zoom 底下的座標：貓、分隔線、抽屜、捲軸 ════════════════════
    {
      const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/api/state', r => r.fulfill({json: snapshot}));
      await page.goto(origin + '/?view=focus');
      await page.waitForFunction(() => window.__last && window.__last.cats.length === 4);
      await page.click('#appearance-menu > summary');

      for (const scale of [1, 1.3]) {
        await clickAppearance(page, `[data-font-scale="${scale}"]`);
        await page.waitForTimeout(150);
        await page.dblclick('#rt-split');
        await page.waitForTimeout(80);
        const tag = scale === 1 ? '100%' : '130%';

        // 整頁不長捲軸（100dvh 沒被乘兩次）
        const overflow = await page.evaluate(() => ({
          h: document.documentElement.scrollWidth > window.innerWidth,
          v: document.documentElement.scrollHeight > window.innerHeight + 1,
          shell: Math.round(document.getElementById('app-shell').getBoundingClientRect().height),
          inner: window.innerHeight,
        }));
        assert.equal(overflow.h, false, tag + '：不該有橫向捲軸');
        assert.equal(overflow.v, false, tag + '：不該有縱向捲軸');
        assert.ok(Math.abs(overflow.shell - overflow.inner) <= 2,
          tag + `：#app-shell 高度應等於視窗高（量到 ${overflow.shell} vs ${overflow.inner}）`);

        // 分隔線：拖 100 **視覺** px，右欄視覺寬就要多 100（版面 px 只多 100/倍率）
        const before = await page.evaluate(() => ({
          layout: parseFloat(getComputedStyle(document.querySelector('.work-layout')).getPropertyValue('--rt-w')),
          visual: document.getElementById('right-term').getBoundingClientRect().width}));
        const h = await page.locator('#rt-split').boundingBox();
        await page.mouse.move(h.x + h.width / 2, h.y + 200);
        await page.mouse.down();
        await page.mouse.move(h.x + h.width / 2 - 100, h.y + 200, {steps: 5});
        await page.mouse.up();
        const after = await page.evaluate(() => ({
          layout: parseFloat(getComputedStyle(document.querySelector('.work-layout')).getPropertyValue('--rt-w')),
          visual: document.getElementById('right-term').getBoundingClientRect().width}));
        assert.ok(Math.abs((after.visual - before.visual) - 100) <= 3,
          tag + `：分隔線要跟著游標 1:1（視覺 Δ=${(after.visual - before.visual).toFixed(1)}，期望 100）`);
        assert.ok(Math.abs((after.layout - before.layout) - 100 / scale) <= 3,
          tag + `：--rt-w 是版面 px（Δ=${(after.layout - before.layout).toFixed(1)}，期望 ${(100 / scale).toFixed(1)}）`);

        // 舞台的貓點得到，而且開出來的是那一隻
        await page.click('#cats [data-id="aaaa0001"]');
        await page.waitForTimeout(280);
        const d = await page.evaluate(() => {
          const el = document.getElementById('detail'), r = el.getBoundingClientRect();
          return {on: el.classList.contains('on'), name: document.getElementById('d-name').textContent,
                  left: Math.round(r.left), width: Math.round(r.width),
                  inViewport: r.left >= -1 && r.right <= window.innerWidth + 1};
        });
        assert.equal(d.on, true, tag + '：點舞台上的貓要開詳情');
        assert.equal(d.name, '等你回話的那支', tag + '：開的要是點到的那一隻');
        assert.equal(d.inViewport, true, tag + '：詳情抽屜不能被縮到畫面外');
        assert.ok(Math.abs(d.width - 430 * scale) <= 3,
          tag + `：抽屜寬度要跟著倍率（量到 ${d.width}，期望 ${Math.round(430 * scale)}）`);
        await page.keyboard.press('Escape');
        await page.waitForTimeout(220);
      }
      assert.deepEqual(errors, [], 'pageerror');
      await page.close();
    }

    // ══ 3. 深色：三態、跟隨系統、對比度、舞台只降亮度 ═══════════════════
    const contrastTable = [];
    for (const skin of [{q: '?view=focus', name: 'pocket'}, {q: '?view=focus&scene=neo&props=neo&relations=neo', name: 'neo'},
                        {q: '?view=focus&scene=meadow&props=meadow&relations=meadow', name: 'meadow'}]) {
      const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/api/state', r => r.fulfill({json: snapshot}));
      await page.goto(origin + '/' + skin.q);
      await page.waitForFunction(() => window.__last && window.__last.cats.length === 4);
      await page.click('#appearance-menu > summary');
      await page.addScriptTag({content: CONTRAST_FN});

      for (const mode of ['light', 'dark']) {
        await clickAppearance(page, `#scheme-${mode}`);
        await page.waitForTimeout(120);
        await page.addScriptTag({content: CONTRAST_FN});
        const state = await page.evaluate(() => ({
          attr: document.documentElement.dataset.colorScheme,
          pref: document.documentElement.dataset.colorSchemePref,
          pressed: [...document.querySelectorAll('[data-scheme]')]
            .filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.scheme),
          stored: localStorage.getItem('panel.colorScheme'),
          bodyBg: getComputedStyle(document.body).backgroundColor,
        }));
        assert.equal(state.attr, mode, `${skin.name}/${mode}：<html data-color-scheme>`);
        assert.deepEqual(state.pressed, [mode], `${skin.name}/${mode}：按鈕標對了`);
        assert.equal(state.stored, mode, `${skin.name}/${mode}：存進 localStorage`);

        /* **深色真的要是深的。** 光靠對比度抓不到「這個 skin 忘了給深色色票」：
           整個 skin 留在淺色時，淺字配淺底仍然是合格的對比——畫面是錯的，數字是對的。
           所以直接量 body 的底色亮度（WCAG 相對亮度，0=黑 1=白）。 */
        const bodyLum = await page.evaluate(() => {
          const m = getComputedStyle(document.body).backgroundColor.match(/[\d.]+/g).map(Number);
          const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
          return 0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]);
        });
        if (mode === 'dark') {
          assert.ok(bodyLum < 0.12,
            `${skin.name}/dark：底色不夠暗（相對亮度 ${bodyLum.toFixed(3)}，應 < 0.12）——這個 skin 的深色色票沒套上`);
        } else {
          assert.ok(bodyLum > 0.6,
            `${skin.name}/light 對照組：底色應該是亮的（相對亮度 ${bodyLum.toFixed(3)}，應 > 0.6）`);
        }

        /* 終端那一格：它的底與字**刻意不跟著配色翻**（xterm 本來就是深的），
           所以兩種模式下都要自己過對比。元素不在（PANEL_TERMINAL=0）就直接算變數。 */
        const term = await page.evaluate(() => {
          const cs = getComputedStyle(document.documentElement);
          const probe = document.createElement('div');
          probe.style.color = cs.getPropertyValue('--term-fg').trim();
          probe.style.background = cs.getPropertyValue('--term-bg').trim();
          document.body.append(probe);
          const v = window.__contrast('body > div:last-child');
          probe.remove();
          return v;
        });
        assert.ok(term !== null && term >= 4.5,
          `${skin.name}/${mode}：終端那一格的字對比不足（--term-fg on --term-bg = ${term}）`);

        const c = await contrastReport(page);
        for (const sel of PRIMARY) {
          assert.ok(c[sel] !== null && c[sel] >= 4.5,
            `${skin.name}/${mode} 正文對比不足：${sel} = ${c[sel]}（需 ≥ 4.5）`);
        }
        for (const sel of SECONDARY) {
          if (c[sel] === null) continue;            // 這個 skin 沒有這個元素
          assert.ok(c[sel] >= 3,
            `${skin.name}/${mode} 次要文字對比不足：${sel} = ${c[sel]}（需 ≥ 3）`);
        }
        contrastTable.push({skin: skin.name, mode, values: c});

        /* 焦點外框在兩種模式下都要看得見。
           **一定要用鍵盤移動焦點**：面板的規則是 :focus-visible，而
           page.focus()／element.focus() 是程式設的焦點，Chromium 不會套 :focus-visible，
           量到的 outline-style 會是 none——那不是外框不見了，是量錯了（實測踩過）。 */
        await page.evaluate(() => { if (document.activeElement) document.activeElement.blur(); });
        await page.keyboard.press('Tab');
        const focus = await page.evaluate(() => {
          const el = document.activeElement, cs = getComputedStyle(el);
          const probe = document.createElement('div');
          probe.style.color = cs.outlineColor;
          // 外框畫在元素外面，所以拿它父層的底當對照
          probe.style.background = getComputedStyle(el.parentElement || document.body).backgroundColor;
          document.body.append(probe);
          const ratio = window.__contrast('body > div:last-child');
          probe.remove();
          return {tag: el.tagName, id: el.id, width: parseFloat(cs.outlineWidth),
                  color: cs.outlineColor, style: cs.outlineStyle, ratio};
        });
        assert.ok(focus.width >= 2 && focus.style !== 'none',
          `${skin.name}/${mode}：焦點外框不見了（${JSON.stringify(focus)}）`);
        assert.ok(focus.ratio === null || focus.ratio >= 3,
          `${skin.name}/${mode}：焦點外框跟底色分不出來（${JSON.stringify(focus)}）`);

        await page.screenshot({path: path.join(shots, `appearance-${skin.name}-${mode}.png`), fullPage: false});
      }

      // 舞台：深色只降亮度，不重繪、不換色
      await clickAppearance(page, '#scheme-light');
      await page.waitForTimeout(150);
      const lightPix = await stageSample(page);
      await clickAppearance(page, '#scheme-dark');
      await page.waitForTimeout(150);
      const darkPix = await stageSample(page);
      const filt = await page.evaluate(() => getComputedStyle(document.getElementById('cafe')).filter);
      assert.match(filt, /brightness\(0?\.8\d*\)/, `${skin.name}：舞台要有 brightness 濾鏡（拿到 ${filt}）`);
      assert.ok(!/grayscale|saturate|hue-rotate|invert/.test(filt),
        `${skin.name}：舞台只准降亮度，不准改色相／彩度（拿到 ${filt}）`);
      assert.ok(!lightPix.equals(darkPix), `${skin.name}：深色下舞台應該有變暗（像素完全相同＝濾鏡沒生效）`);

      // 130% ＋ 深色一起開，截一張——兩個功能互相踩到的話這一張會現形
      await clickAppearance(page, '[data-font-scale="1.3"]');
      await page.waitForTimeout(200);
      await page.screenshot({path: path.join(shots, `appearance-${skin.name}-dark-130.png`)});
      await clickAppearance(page, '[data-font-scale="1"]');

      assert.deepEqual(errors, [], `${skin.name}：pageerror`);
      await page.close();
    }

    // ══ 4. 跟隨系統：模擬 prefers-color-scheme 換來換去 ════════════════
    {
      const page = await browser.newPage({viewport: {width: 1200, height: 800}, colorScheme: 'dark'});
      const errors = []; page.on('pageerror', e => errors.push(e.message));
      await page.route('**/api/state', r => r.fulfill({json: snapshot}));
      await page.goto(origin + '/?view=focus');
      await page.waitForFunction(() => window.__last);
      await page.click('#appearance-menu > summary');
      const read = () => page.evaluate(() => ({
        attr: document.documentElement.dataset.colorScheme,
        pref: document.documentElement.dataset.colorSchemePref}));

      assert.deepEqual(await read(), {attr: 'dark', pref: 'system'},
        '預設是「跟隨系統」，系統深色 → 深色');
      await page.emulateMedia({colorScheme: 'light'});
      await page.waitForTimeout(120);
      assert.deepEqual(await read(), {attr: 'light', pref: 'system'}, '系統換淺色 → 跟著換');
      await page.emulateMedia({colorScheme: 'dark'});
      await page.waitForTimeout(120);
      assert.deepEqual(await read(), {attr: 'dark', pref: 'system'}, '再換回去也要跟');

      // 手動選了之後就不再跟系統
      await clickAppearance(page, '#scheme-light');
      await page.emulateMedia({colorScheme: 'dark'});
      await page.waitForTimeout(120);
      assert.deepEqual(await read(), {attr: 'light', pref: 'light'},
        '使用者手動選過之後，系統怎麼變都不動');
      // 回到「跟隨系統」要立刻重新解析
      await clickAppearance(page, '#scheme-system');
      await page.waitForTimeout(120);
      assert.deepEqual(await read(), {attr: 'dark', pref: 'system'}, '切回跟隨系統 → 馬上照系統');

      // 配色的白名單
      const bad = await page.evaluate(() => ['Dark', 'auto', '', 'light dark', null, 1].map(v => PREFS.setScheme(v)));
      assert.ok(bad.every(r => r === false), '非白名單配色必須全部回 false：' + JSON.stringify(bad));
      assert.deepEqual(await read(), {attr: 'dark', pref: 'system'}, '被拒絕的那幾次不能動到目前的配色');

      assert.deepEqual(errors, [], 'pageerror');
      await page.close();
    }

    console.log('對比度（正文需 ≥4.5、次要需 ≥3）：');
    for (const row of contrastTable) {
      const worstPrimary = Math.min(...PRIMARY.map(s => row.values[s]).filter(v => v != null));
      const sec = SECONDARY.map(s => row.values[s]).filter(v => v != null);
      console.log(`  ${row.skin.padEnd(7)} ${row.mode.padEnd(5)} 正文最低 ${worstPrimary.toFixed(2)}  次要最低 ${Math.min(...sec).toFixed(2)}`);
    }
    console.log('截圖：' + shots);
    console.log('fontsize-darkmode-browser: OK');
  } finally {
    if (browser) await browser.close();
    server.child.kill('SIGTERM');
    fs.rmSync(tmp, {recursive: true, force: true});
  }
})().catch(e => { console.error(e); process.exit(1); });
