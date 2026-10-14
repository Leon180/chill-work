/* 跑法：python3 tests/run-browser-engines.py -k meadow
 *
 * ⚠️ 不要 `node tests/meadow-browser.cjs` 直接跑。下面的 8797 跟其他五支一樣，
 * 是留給 tests/run-browser-engines.py 機械改寫用的佔位 origin，runner 會：
 *   ① 用系統給的空 port 起**這一份 checkout** 的 panel.py
 *   ② 把 PANEL_NOTES_PATH / PANEL_TRACKING_DIR 指到暫存目錄
 *      （追蹤目前只允許一個寫者，搶到鎖會讓 Leon 的 8787 變唯讀）
 *   ③ 確認 /api/notes 回報的路徑真的是我們給的，才開始測
 * 2026-09-11 這支逾時就是因為直接打 8797——那是另一支 session 起的舊版面板
 * （9/9 起，沒有 js/notes.js，頁面一開就 PanelNotes is not defined），角色永遠不會出現。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('/private/tmp/workroom-design-qa/node_modules/playwright');
const output='/private/tmp/workroom-meadow-qa';
const origin='http://127.0.0.1:8797';
const url=origin+'/?scene=meadow&props=meadow&relations=meadow&actorMode=mixed&actor=chiikawa-motion-v1&view=focus';
const cats=Array.from({length:15},(_,i)=>({id:(0xabcdef10+i).toString(16),name:'Meadow task '+(i+1),group:i<3?'waiting':i<10?'working':i<12?'stopped':'delivered',pose:i<2?'hand':i<3?'sign':i<10?'typing':i<12?'sleep':'deliver',says:[]}));
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
  try{
    const page=await browser.newPage({deviceScaleFactor:2});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/api/state',r=>r.fulfill({json:{at:'Meadow QA',capacity:{busy:7,load:0.5,awaiting:3},cats}}));
    for(const [name,width,height] of [['desktop',1440,1000],['mobile',390,844]]){
      await page.setViewportSize({width,height});
      await page.goto(url);
      await page.waitForFunction(()=>document.querySelectorAll('#cats .cat').length===15);
      await page.waitForFunction(()=>[...document.querySelectorAll('#cafe img')].every(i=>i.complete&&i.naturalWidth>0));
      assert.equal(await page.locator('#fixtures img').count(),4);
      assert.equal(await page.locator('body').getAttribute('data-world'),'meadow');
      const result=await page.evaluate(()=>{
        const images=[...document.querySelectorAll('#cats .actor-img')];
        const boxes=images.map(i=>i.getBoundingClientRect());
        let maxOverlap=0;
        for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){
          const a=boxes[i],b=boxes[j];
          const overlap=Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
          maxOverlap=Math.max(maxOverlap,overlap/Math.min(a.width*a.height,b.width*b.height));
        }
        return {maxOverlap,actors:new Set(images.map(i=>i.closest('.cat').dataset.actor)).size,overflow:document.documentElement.scrollWidth>innerWidth};
      });
      assert.ok(result.maxOverlap<=.05,JSON.stringify(result));assert.equal(result.actors,3);assert.equal(result.overflow,false);
      await page.screenshot({path:output+'/'+name+'.png'});
      await page.click('#world-toggle');
      assert.equal(await page.locator('.theme-options [value="meadow"]').isChecked(),true);
      await page.screenshot({path:output+'/'+name+'-settings.png'});
      await page.click('#settings-cancel');
      console.log(name,JSON.stringify(result));
    }
    await page.click('#world-toggle');
    await page.check('[name="world-theme"][value="pocket"]');
    await page.click('#settings-cancel');
    assert.equal(await page.locator('body').getAttribute('data-world'),'meadow');
    await page.click('#world-toggle');await page.click('#settings-apply');
    await page.reload();await page.waitForFunction(()=>document.body.dataset.world==='meadow');

    /* 上面全部是「一開始就用網址參數進到 meadow」。使用者真正的路徑是在世界設定裡切主題，
     * 而且切走之後 meadow 的樣式不可以留在別的主題上——以下補這兩段。 */
    const themeProbe = () => page.evaluate(() => ({
      world: document.body.dataset.world,
      cafeTheme: document.getElementById('cafe').dataset.theme,
      // meadow 專屬：#nest 的綠框。切到別的主題就該回到那個主題自己的樣子。
      nestBorder: getComputedStyle(document.getElementById('nest')).borderTopColor,
      fixtures: document.querySelectorAll('#fixtures img').length
    }));
    const onMeadow = await themeProbe();
    assert.deepEqual({world:onMeadow.world,cafeTheme:onMeadow.cafeTheme,fixtures:onMeadow.fixtures},
      {world:'meadow',cafeTheme:'meadow',fixtures:4});
    // panel.html 的 `#cafe[data-theme="meadow"] #nest{...border:1px solid #b9cba9...}`。
    // 寫死顏色是故意的：只比「meadow 跟 pocket 不一樣」驗不出東西——pocket 自己也有 #nest
    // 樣式，把 meadow 那條 CSS 整條刪掉，兩者照樣不一樣，測試照樣會過（實測過）。
    assert.equal(onMeadow.nestBorder,'rgb(185, 203, 169)','meadow 的 #nest 綠框沒生效');

    await page.click('#world-toggle');
    await page.check('[name="world-theme"][value="pocket"]');
    await page.click('#settings-apply');
    await page.waitForFunction(() => document.body.dataset.world === 'pocket');
    const onPocket = await themeProbe();
    assert.equal(onPocket.cafeTheme,'pocket');
    assert.notEqual(onPocket.nestBorder,onMeadow.nestBorder,'切到 pocket 後 #nest 還是 meadow 的綠框');

    await page.click('#world-toggle');
    await page.check('[name="world-theme"][value="meadow"]');
    await page.click('#settings-apply');
    await page.waitForFunction(() => document.body.dataset.world === 'meadow');
    await page.waitForFunction(()=>document.querySelectorAll('#cats .cat').length===15);
    await page.waitForFunction(()=>[...document.querySelectorAll('#cafe img')].every(i=>i.complete&&i.naturalWidth>0));
    assert.deepEqual(await themeProbe(),onMeadow,'從別的主題切回 meadow 沒有還原成原本的樣子');
    console.log('theme switch pocket↔meadow ok');

    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
