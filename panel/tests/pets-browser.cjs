/* Browser smoke tests for the OS-level worker-pets page. Uses its own temporary panel
 * server and mocked state/decision APIs; no real agents or inboxes are contacted. */
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.env.PANEL_PLAYWRIGHT || path.join(os.homedir(), '.cache', 'cat-cafe-panel', 'node', 'node_modules', 'playwright'));

const ROOT = path.dirname(__dirname);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'worker-pets-browser-'));
let PORT = process.env.PANEL_TEST_PORT || '', origin = '';
let decisionStatus = 'open';
const sent = [];
const state = {at:1,cats:[
  {id:'abcd1234',name:'Worker A <img src=x onerror=alert(1)>',group:'working',pose:'typing',says:['CI 通過，準備部署。']},
  {id:'1111aaaa',name:'Worker B',group:'waiting',pose:'question',says:['需要你確認付款逾時的處理方式。']},
  {id:'eeee0001',name:'Worker C',group:'stopped',pose:'sleep',says:[]}
],groups:{hidden:[{id:'2222bbbb',name:'Worker D',stale_h:2}],missing:[{name:'untracked'}]}};
const decision = {id:'0597f8f533ae',session:'1111aaaa',title:'付款逾時工具權限',question:'是否核可這次受限工具呼叫？',urgency:'urgent',status:'open',options:[{key:'allow',text:'核可這次操作'},{key:'details',text:'先補充細節'}]};
const results=[];
function check(name,ok,detail){results.push({name,ok:!!ok});console.log((ok?'PASS ':'FAIL ')+name+(ok||detail==null?'':' ← '+JSON.stringify(detail)));}
function freePort(){return new Promise((resolve,reject)=>{const s=net.createServer();s.once('error',reject);s.listen(0,'127.0.0.1',()=>{const p=s.address().port;s.close(()=>resolve(String(p)));});});}
function startServer(){
  const dispatchDir=path.join(ROOT,'..','dispatch'), configPath=path.join(dispatchDir,'config.json'), madeConfig=!fs.existsSync(configPath);
  if(madeConfig)fs.copyFileSync(path.join(dispatchDir,'config.example.json'),configPath);
  const env=Object.assign({},process.env,{PANEL_PORT:PORT,PANEL_HEADLESS:'1',PANEL_TERMINAL:'0',CHILL_STATE_PREFIX:'worker-pets-test-'+process.pid,PANEL_NOTES_PATH:path.join(tmp,'notes.json'),PANEL_DECISIONS_PATH:path.join(tmp,'decisions.json'),PANEL_TRACKING_DIR:path.join(tmp,'tracking'),PANEL_ORCH_REGISTRY:path.join(tmp,'reg'),PANEL_JOBS_DIR:path.join(tmp,'jobs'),PANEL_VERIFY_DIR:path.join(tmp,'verify'),PANEL_PROJECTS_DIR:path.join(tmp,'projects'),PANEL_CLOSED_PATH:path.join(tmp,'closed.json'),PANEL_ORCH_SH:path.join(tmp,'no-orch.sh')});
  const child=spawn('python3',[path.join(ROOT,'panel.py')],{env,stdio:['ignore','pipe','pipe']});let log='';child.stdout.on('data',d=>log+=d);child.stderr.on('data',d=>log+=d);return {child,log:()=>log,configPath,configCreated:madeConfig};
}
async function waitUp(server){for(let i=0;i<60;i++){if(server.child.exitCode!==null)throw new Error('Panel failed to start:\n'+server.log());try{const r=await fetch(origin+'/pets.html');if(r.ok)return;}catch(e){}await new Promise(r=>setTimeout(r,250));}throw new Error('Panel did not start:\n'+server.log());}
async function newPage(browser){
  const page=await browser.newPage({viewport:{width:1440,height:900}}), errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/state',r=>r.fulfill({json:state}));
  await page.route('**/api/decisions',r=>r.fulfill({json:{decisions:decisionStatus==='open'?[decision]:[]}}));
  await page.route('**/api/orch/primary',r=>r.fulfill({json:{primary:'3333cccc',current:'3333cccc',presence:'alive',label:'總管'}}));
  await page.route('**/api/world',r=>r.fulfill({status:500,body:'use fallback stage'}));
  await page.route('**/api/token',r=>r.fulfill({json:{token:'test-token'}}));
  await page.route('**/api/tell',async r=>{sent.push({url:'/api/tell',body:r.request().postDataJSON(),token:r.request().headers()['x-panel-token']});await r.fulfill({json:{ok:true,message:'worker inbox accepted'}});});
  await page.route('**/api/orch/tell',async r=>{sent.push({url:'/api/orch/tell',body:r.request().postDataJSON(),token:r.request().headers()['x-panel-token']});await r.fulfill({json:{ok:true,message:'orchestrator inbox accepted'}});});
  await page.route('**/api/decisions/*/answer',async r=>{sent.push({url:r.request().url().replace(origin,''),body:r.request().postDataJSON(),token:r.request().headers()['x-panel-token']});decisionStatus='answered';await r.fulfill({json:{ok:true,message:'decision answer accepted',decision:{...decision,status:'answered'}}});});
  await page.goto(origin+'/pets.html');await page.waitForSelector('.pet[data-ref="abcd1234"]');return {page,errors};
}
async function run(browser){
  const cfg=await(await fetch(origin+'/pets.json')).json();check('v2 fleet configuration',cfg.version===2&&cfg.showAllTrackedWorkers===true);
  const {page,errors}=await newPage(browser);
  const refs=await page.$$eval('.pet',ps=>ps.map(p=>p.dataset.ref));
  check('all tracked sessions plus two role pets render',refs.length===6&&refs.includes('role:orchestrator')&&refs.includes('role:decision-inbox')&&refs.includes('2222bbbb'),refs);
  check('untrusted session title stays text',await page.locator('.pet[data-ref="abcd1234"]').getAttribute('title').then(t=>t.includes('<img'))&&await page.evaluate(()=>document.querySelector('.pet[data-ref="abcd1234"] img')===null));
  check('pending decision stays prominent with an answer choice',await page.locator('.bubble.needs-human').isVisible()&&await page.locator('[data-decision-choice="allow"]').isVisible());
  check('bubble stays above every pet layer',Number(await page.locator('#bubble').evaluate(e=>getComputedStyle(e).zIndex))>=Number(await page.locator('.pet').first().evaluate(e=>getComputedStyle(e).zIndex)));

  await page.locator('.pet[data-ref="abcd1234"]').click();await page.waitForSelector('#pet-chat:not([hidden])');
  await page.locator('#pet-chat-input').fill('請先整理部署檢查清單');await page.locator('#pet-chat-form button[type="submit"]').click();
  await page.waitForFunction(()=>document.querySelector('#pet-chat-feedback').textContent.includes('worker inbox accepted'));
  check('worker input goes to its session inbox with token',sent.some(m=>m.url==='/api/tell'&&m.body.id==='abcd1234'&&m.body.text==='請先整理部署檢查清單'&&m.token==='test-token'));

  await page.locator('[data-pet-chat-close]').click();await page.locator('.pet[data-role="orchestrator"]').click();
  await page.locator('#pet-chat-input').fill('請彙整 worker 的進度');await page.locator('#pet-chat-form button[type="submit"]').click();
  await page.waitForFunction(()=>document.querySelector('#pet-chat-feedback').textContent.includes('orchestrator inbox accepted'));
  check('orchestrator pet routes input through its dedicated inbox',sent.some(m=>m.url==='/api/orch/tell'&&m.body.id==='3333cccc'&&m.body.text==='請彙整 worker 的進度'));

  await page.locator('[data-pet-chat-close]').click();await page.locator('.pet[data-role="decision-inbox"]').click();
  await page.locator('#pet-chat-input').fill('請先縮小操作範圍');await page.locator('#pet-chat-form button[type="submit"]').click();
  await page.waitForFunction(()=>document.querySelector('#pet-chat-feedback').textContent.includes('decision answer accepted'));
  check('decision inbox free text answers the pending decision',sent.some(m=>m.url==='/api/decisions/0597f8f533ae/answer'&&m.body.choice===''&&m.body.text==='請先縮小操作範圍'));

  await page.locator('[data-pet-chat-close]').click();await page.waitForTimeout(cfg.longPressMs+80);
  const pet=page.locator('.pet[data-ref="eeee0001"]'), before=await pet.boundingBox();
  await page.mouse.move(before.x+before.width/2,before.y+before.height/2);await page.mouse.down();await page.waitForTimeout(cfg.longPressMs+80);await page.mouse.move(before.x+before.width/2+150,before.y+before.height/2+90,{steps:6});await page.mouse.up();
  const after=await pet.boundingBox();check('long press then drag moves pet',after&&Math.abs(after.x-before.x-150)<7&&Math.abs(after.y-before.y-90)<7,{before,after});
  check('drag position persists in localStorage',await page.evaluate(()=>!!JSON.parse(localStorage.getItem('chill-pets-position-v1:eeee0001')||'null')));
  check('drag does not open its session',!sent.some(m=>m.url==='/api/tell'&&m.body.id==='eeee0001'));
  await page.reload();await page.waitForSelector('.pet[data-ref="eeee0001"]');
  const restored=await page.locator('.pet[data-ref="eeee0001"]').boundingBox();check('dragged position restores after reload',restored&&Math.abs(restored.x-after.x)<3&&Math.abs(restored.y-after.y)<3,{restored,after});
  check('no JavaScript exceptions',errors.length===0,errors);
  await page.close();
}
(async()=>{
  if(!PORT)PORT=await freePort();origin='http://127.0.0.1:'+PORT;const server=startServer();let browser;
  try{await waitUp(server);browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});await run(browser);}
  catch(e){check('test run completed',false,String(e&&e.stack||e));}
  finally{if(browser)await browser.close();server.child.kill();if(server.configCreated)fs.rmSync(server.configPath,{force:true});fs.rmSync(tmp,{recursive:true,force:true});}
  const failed=results.filter(r=>!r.ok).length;console.log('\n'+(results.length-failed)+'/'+results.length+' passed');process.exit(failed?1:0);
})();
