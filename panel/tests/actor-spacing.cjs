const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const context = vm.createContext({window:{}});
for (const name of ['actions','stage']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../js',name+'.js'),'utf8'),context);
  Object.assign(context,context.window);
}
const bounds = {x:[8,94],y:[9,94]};
function spots(count, x=50, y=50) {
  return Array.from({length:count},(_,i)=>({session:{id:'actor-'+String(i).padStart(4,'0')},
    actor:{size:{w:[80,84,100][i%3],h:[80,84,100][i%3]}},
    x,y,scale:1,action:'eating',intent:'working',propId:'food-bowl'}));
}
function verify(items) {
  const boxes=items.map(s=>{
    const w=(s.actor.size.w+8)*s.scale,h=(s.actor.size.h+8)*s.scale;
    return {x:s.x*11-w/2,y:s.y*7.2-h/2,w,h};
  });
  for(const [i,a] of boxes.entries()) {
    assert.ok(a.x>=-1e-8 && a.x+a.w<=1100+1e-8);
    assert.ok(a.y>=-1e-8 && a.y+a.h<=720+1e-8);
    for(const b of boxes.slice(i+1)) {
      const area=Math.max(0,Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x))
        *Math.max(0,Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y));
      assert.ok(area/Math.min(a.w*a.h,b.w*b.h)<=0.05+1e-8,'Overlap exceeds five percent');
    }
  }
}
for(const count of [2,12,45,100]) {
  test(count+' coincident mixed-size actors stay within overlap budget',()=>{
    const input=spots(count), original=JSON.stringify(input);
    const result=context.Stage.separateActors(input,bounds);
    assert.equal(result.placed.length,count);
    verify(result.placed);
    assert.equal(JSON.stringify(input),original);
    for(const s of result.placed) {
      assert.equal(s.action,'eating'); assert.equal(s.propId,'food-bowl');
      if(count<=12) assert.equal(s.scale,1,'Normal groups must not shrink');
    }
  });
}
test('boundary clusters and already scaled actors remain inside room',()=>{
  for(const [x,y] of [[8,9],[94,9],[8,94],[94,94]]) {
    const input=spots(12,x,y);
    input.forEach((s,i)=>{s.scale=i%2?0.65:1;});
    verify(context.Stage.separateActors(input,bounds).placed);
  }
});
test('sorting and polling do not shuffle collision solutions',()=>{
  const input=spots(20);
  const summarize=result=>Object.fromEntries(result.placed.map(s=>[s.session.id,[s.x,s.y,s.scale]]).sort());
  const first=summarize(context.Stage.separateActors(input,bounds));
  assert.deepEqual(summarize(context.Stage.separateActors(input.slice().reverse(),bounds)),first);
  assert.deepEqual(summarize(context.Stage.separateActors(input,bounds)),first);
});
test('uncrowded anchors are unchanged and tiny scenes use uniform packing',()=>{
  const input=spots(3);
  input.forEach((s,i)=>{s.x=20+i*25;});
  const result=context.Stage.separateActors(input,bounds);
  for(const [i,s] of result.placed.entries()) {
    assert.equal(s.x,input[i].x); assert.equal(s.y,input[i].y);
  }
  const packed=context.Stage.separateActors(spots(12),{x:[45,55],y:[45,55]});
  assert.equal(packed.packed,true);
  assert.equal(new Set(packed.placed.map(s=>s.scale)).size,1);
  verify(packed.placed);
});
