const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ctx = vm.createContext({window:{}});
for (const name of ['actions','world','stage']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../js',name+'.js'),'utf8'), ctx);
  Object.assign(ctx,ctx.window);
}
const pool = ['chiikawa','hachiware','usagi'];
const tasks = Array.from({length:9},(_,i)=>({id:'task-'+i,group:'waiting',pose:'hand'}));
const plain = value => JSON.parse(JSON.stringify(value));
test('balanced assignment is stable under sorting, reload and newcomers',()=>{
  const initial = ctx.World.assignActors(tasks,pool,{});
  for(const actor of pool) assert.equal(Object.values(initial).filter(a=>a===actor).length,3);
  assert.deepEqual(plain(ctx.World.assignActors([...tasks].reverse(),pool,{})),plain(initial));
  assert.deepEqual(plain(ctx.World.assignActors(tasks,pool,plain(initial))),plain(initial));
  const next = ctx.World.assignActors([...tasks,{id:'new-task'}],pool,initial);
  for(const task of tasks) assert.equal(next[task.id],initial[task.id]);
  assert.equal(Object.keys(initial).length,9);
});
test('three new tasks include all three actors',()=>{
  assert.equal(new Set(Object.values(ctx.World.assignActors(tasks.slice(0,3),pool,{}))).size,3);
});
test('removed actors are reassigned; absent tasks are retained; empty pool is safe',()=>{
  const initial = ctx.World.assignActors(tasks,pool,{});
  const next = ctx.World.assignActors(tasks.slice(0,5),pool.slice(0,2),initial);
  for(const task of tasks.slice(0,5)) assert.ok(pool.slice(0,2).includes(next[task.id]));
  for(const task of tasks.slice(5)) assert.equal(next[task.id],initial[task.id]);
  assert.deepEqual(plain(ctx.World.assignActors(tasks,[],initial)),plain(initial));
});
test('per-task actor controls interaction rules and render definition',()=>{
  const world = {actor:{id:'default'},scene:{population:['waiting'],bounds:{x:[0,100],y:[0,100]},roam:[{x:10,y:10}]},
    props:{byId:{desk:{id:'desk',x:50,y:50}}},
    relations:{propGives:[{prop:'desk',gives:['asking']}],actorUses:[
      {actor:'usagi',prop:'desk',can:false}, {actor:'hachiware',prop:'desk',does:'working'}]}};
  const state = ctx.Stage.resolveStage(tasks.slice(0,3),world,{actorForSession:s=>({id:pool[Number(s.id.slice(-1))]})});
  const by = Object.fromEntries(state.placed.map(s=>[s.actor.id,s]));
  assert.equal(by.usagi.propId,null);
  assert.equal(by.hachiware.action,'working');
  assert.equal(by.chiikawa.action,'asking');
  const single = ctx.Stage.resolveStage(tasks.slice(0,3),world);
  assert.ok(single.placed.every(s=>s.actor.id==='default' && s.action==='asking'));
});
