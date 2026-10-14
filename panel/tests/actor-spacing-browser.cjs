const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || require('node:path').join(require('node:os').homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));
const output = '/private/tmp/workroom-spacing-qa';
const cats = Array.from({length:45},(_,i)=>({id:(0xac000000+i).toString(16),name:'Spacing test '+i,group:'working',pose:'typing',says:[]}));
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
  try {
    const page = await browser.newPage();
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/api/state',r=>r.fulfill({json:{at:'Spacing test fixture',capacity:{busy:45,load:0.5,awaiting:0},cats}}));
    for(const [name,width,height] of [['desktop',1440,1000],['mobile',390,844]]) {
      await page.setViewportSize({width,height});
      await page.goto('http://127.0.0.1:8797/?actorMode=mixed&view=focus');
      await page.waitForFunction(()=>document.querySelectorAll('#cats .actor-img').length===45 && [...document.querySelectorAll('#cats .actor-img')].every(i=>i.complete&&i.naturalWidth===256));
      for(let sample=0;sample<8;sample++) {
        await page.waitForTimeout(700);
        const result=await page.evaluate(()=>{
          const boxes=[...document.querySelectorAll('#cats .actor-img')].map(img=>img.getBoundingClientRect());
          let maxOverlap=0;
          for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++) {
            const a=boxes[i],b=boxes[j];
            const intersection=Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
            maxOverlap=Math.max(maxOverlap,intersection/Math.min(a.width*a.height,b.width*b.height));
          }
          const room=document.getElementById('cafe').getBoundingClientRect();
          return {maxOverlap,inside:boxes.every(b=>b.left>=room.left-1&&b.right<=room.right+1&&b.top>=room.top-1&&b.bottom<=room.bottom+1)};
        });
        assert.ok(result.maxOverlap<=0.05+1e-5,JSON.stringify({name,sample,...result}));
        assert.ok(result.inside,'Sprite clipped by room');
        console.log(name+' sample '+sample+': max overlap '+(result.maxOverlap*100).toFixed(2)+'%');
      }
      await page.screenshot({path:output+'/'+name+'.png'});
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
