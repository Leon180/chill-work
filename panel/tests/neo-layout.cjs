const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const context = vm.createContext({window:{}});
for (const name of ['actions','stage','world']) {
  vm.runInContext(fs.readFileSync(path.join(root,'js',name+'.js'),'utf8'),context);
  Object.assign(context,context.window);
}
const read = file => JSON.parse(fs.readFileSync(path.join(root,file),'utf8'));
const props = read('worlds/props/neo/props.json');
const world = {
  actor:{id:'neo-cat'},
  scene:read('worlds/scenes/neo/scene.json'),
  relations:read('worlds/relations/neo.json'),
  props:{list:props.props,byId:Object.fromEntries(props.props.map(p=>[p.id,p]))}
};
function group(count,pose,group){
  return Array.from({length:count},(_,i)=>({id:'test-'+i,pose,group}));
}
function overlaps(a,b){
  return Math.abs(a.x-b.x)*11 < 35*(a.scale+b.scale)
    && Math.abs(a.y-b.y)*7.2 < 33*(a.scale+b.scale);
}
for (const count of [1,18,19,30,60]) {
  test(count+' delivered tasks remain separate and visible',()=>{
    const state = context.Stage.resolveStage(group(count,'deliver','delivered'),world);
    assert.equal(state.placed.length,count);
    assert.equal(state.hidden.length,0);
    for(const [i,item] of state.placed.entries()){
      assert.equal(item.action,'delivered');
      assert.ok(item.y>=68 && item.y<=81);
      assert.ok(item.x>=8 && item.x<=94);
      for(const other of state.placed.slice(i+1)) assert.equal(overlaps(item,other),false);
    }
  });
}
test('crowded human queue keeps blocked intent and separates actors',()=>{
  const state=context.Stage.resolveStage(group(24,'sign','waiting'),world);
  assert.equal(state.placed.length,24);
  for(const [i,item] of state.placed.entries()){
    assert.equal(item.intent,'blocked');
    for(const other of state.placed.slice(i+1)) assert.equal(overlaps(item,other),false);
  }
});
test('four waiting tasks use three gaps and retain normal size',()=>{
  const state=context.Stage.resolveStage(group(4,'hand','waiting'),world);
  assert.equal(state.placed.length,4);
  for(const item of state.placed) assert.equal(item.scale,1);
  const ys=state.placed.map(item=>item.y);
  assert.ok(Math.max(...ys)-Math.min(...ys)<=38);
});
test('sleeping overflow remains accounted for',()=>{
  const state=context.Stage.resolveStage(group(22,'sleep','stopped'),world);
  assert.equal(state.placed.length,3);
  assert.equal(state.hidden.length,19);
  assert.equal(state.collapse.count,19);
});
test('invalid bounded layout settings are rejected',()=>{
  for(const [key,value] of [['maxRows',0],['maxRows',1.5],['maxSpan',-1],['minGap',0]]){
    const bad=structuredClone(world.relations);
    bad.propGives.find(e=>e.prop==='counter').layout[key]=value;
    assert.throws(()=>context.World.validateRelations(bad,world.props,'test'));
  }
});
