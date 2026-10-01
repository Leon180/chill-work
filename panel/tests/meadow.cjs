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
const props = read('worlds/props/meadow/props.json');
const world = {
  actor:{id:'chiikawa-motion-v1',size:{w:80,h:80}},
  scene:read('worlds/scenes/meadow/scene.json'),
  relations:read('worlds/relations/meadow.json'),
  props:{list:props.props,byId:Object.fromEntries(props.props.map(p=>[p.id,p]))}
};
test('meadow assets and relations are complete',()=>{
  context.World.validateRelations(world.relations,world.props,'test');
  assert.ok(fs.existsSync(path.join(root,'worlds/scenes/meadow',world.scene.background.image)));
  assert.equal(props.props.length,4);
  for(const prop of props.props) assert.ok(fs.existsSync(path.join(root,'worlds/props/meadow',prop.art.image)));
});
test('multipurpose table retains asking and blocked intent',()=>{
  const sessions=[{id:'asking',group:'waiting',pose:'hand'},{id:'blocked',group:'waiting',pose:'sign'}];
  const {placed}=context.Stage.resolveStage(sessions,world);
  assert.equal(placed.length,2);
  for(const item of placed){assert.equal(item.propId,'table');assert.equal(item.action,item.session.id);}
});
test('working table does not misrepresent a working task as delivered',()=>{
  const sessions=Array.from({length:90},(_,i)=>({id:'busy-'+i,group:'working',pose:'typing'}));
  const {placed}=context.Stage.resolveStage(sessions,world);
  const seated=placed.filter(p=>p.propId==='table');
  assert.ok(seated.length>0);
  for(const item of seated) assert.equal(item.action,'working');
  assert.ok(placed.every(p=>p.action!=='delivered'));
});
test('explicit actor action overrides matching table intent',()=>{
  const custom=structuredClone(world);
  custom.relations.actorUses.push({actor:'chiikawa-motion-v1',prop:'table',does:'playing',can:true});
  const {placed}=context.Stage.resolveStage([{id:'asking',group:'waiting',pose:'hand'}],custom);
  assert.equal(placed[0].action,'playing');
  assert.equal(placed[0].intent,'asking');
});
