/* 右欄「誰留、誰淘汰」的純函式測試（js/right-term.js）。跑法：node --test tests/right-term.cjs
 * 突變（淘汰到 orchestrator、淘汰最早開的、上限寫死）在 tests/right_term_mutants.py，它會對這一支檔案跑。 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.dirname(__dirname);
const ctx = vm.createContext({window: {}});
vm.runInContext(fs.readFileSync(path.join(ROOT, 'js', 'right-term.js'), 'utf8'), ctx);
const R = ctx.window.RightTerm;
const plain = v => JSON.parse(JSON.stringify(v));
const ORCH = {id: 'aaaa0001', kind: 'orch', label: 'orch', openedAt: 1, usedAt: 1};
const W = (id, t) => ({id, kind: 'worker', label: 'L' + id, openedAt: t, usedAt: t});

test('worker tab limit is derived from the server terminal limit (orchestrator takes one)', () => {
  assert.equal(R.maxWorkersFor(4), 3, 'PANEL_TERM_MAX=4 → orchestrator 1 + worker 3');
  assert.equal(R.maxWorkersFor(3), 2);
  assert.equal(R.maxWorkersFor(2), 1);
  for (const bad of [undefined, null, '', 'x', NaN, 0, -1, 2.5]) {
    assert.equal(R.maxWorkersFor(bad), 1, 'unreadable limit falls back to the smaller side: ' + String(bad));
  }
});

test('control: workers up to the limit open next to the orchestrator without evicting', () => {
  let tabs = [ORCH];
  for (const [i, id] of ['bbbb0002', 'cccc0003', 'dddd0004'].entries()) {
    const p = plain(R.planOpen(tabs, {id, label: 'X'}, 10 + i, 3));
    assert.deepEqual(p.evict, [], id);
    assert.equal(p.active, id);
    tabs = p.tabs;
  }
  assert.deepEqual(tabs.map(t => t.id), ['aaaa0001', 'bbbb0002', 'cccc0003', 'dddd0004']);
});

test('fourth worker evicts the least recently used worker, not the first opened, never the orchestrator', () => {
  const tabs = [ORCH, W('bbbb0002', 10), W('cccc0003', 20), W('dddd0004', 30)];
  // 對照組：沒有人被用過 → 最久沒用的剛好也是最早開的那支
  const plainOpen = plain(R.planOpen(tabs, {id: 'eeee0005'}, 50, 3));
  assert.deepEqual(plainOpen.evict, ['bbbb0002']);
  // 切回最早開的那支（用到它）→ 淘汰的換成最久沒用的 cccc0003
  const touched = R.planTouch(tabs, 'bbbb0002', 40);
  const p = plain(R.planOpen(touched, {id: 'eeee0005'}, 50, 3));
  assert.deepEqual(p.evict, ['cccc0003']);
  assert.deepEqual(p.tabs.map(t => [t.id, t.kind]),
    [['aaaa0001', 'orch'], ['bbbb0002', 'worker'], ['dddd0004', 'worker'], ['eeee0005', 'worker']]);
  assert.equal(p.active, 'eeee0005');
});

test('the limit passed in is the limit used (not a constant in the file)', () => {
  const tabs = [ORCH, W('bbbb0002', 10)];
  assert.deepEqual(plain(R.planOpen(tabs, {id: 'cccc0003'}, 20, 1)).evict, ['bbbb0002'], 'limit 1');
  assert.deepEqual(plain(R.planOpen(tabs, {id: 'cccc0003'}, 20, 2)).evict, [], 'limit 2 (control)');
});

test('switching to a tab that is already open marks it used and does not evict or duplicate', () => {
  const tabs = [ORCH, W('bbbb0002', 10)];
  for (const id of ['aaaa0001', 'bbbb0002']) {
    const p = plain(R.planOpen(tabs, {id}, 30, 3));
    assert.deepEqual(p.evict, []);
    assert.deepEqual(p.tabs.map(t => t.id), ['aaaa0001', 'bbbb0002']);
    assert.equal(p.active, id);
    assert.equal(p.tabs.find(t => t.id === id).usedAt, 30);
  }
  assert.equal(tabs[1].usedAt, 10, 'planning does not mutate the input');
});

test('ids that are not 8 hex are refused (they end up in an iframe src)', () => {
  for (const id of ['feedbeef&autoconnect=1', 'FEEDBEEF', 'feedbee', '', '../term', null, 12345678]) {
    assert.equal(R.planOpen([ORCH], {id}, 1, 3), null, String(id));
  }
  assert.notEqual(R.planOpen([ORCH], {id: 'feedbeef'}, 1, 3), null, 'control');
});

test('the orchestrator tab cannot be closed; closing the active worker falls back to it', () => {
  const tabs = [ORCH, W('bbbb0002', 10)];
  assert.equal(R.planClose(tabs, 'aaaa0001', 'aaaa0001'), null);
  const p = plain(R.planClose(tabs, 'bbbb0002', 'bbbb0002'));
  assert.deepEqual(p.evict, ['bbbb0002']);
  assert.equal(p.active, 'aaaa0001');
});

test('orchestrator handoff replaces the old one, keeps the workers, stays first', () => {
  const tabs = [ORCH, W('bbbb0002', 10)];
  const same = plain(R.planOrchestrator(tabs, {id: 'aaaa0001'}, 40));
  assert.deepEqual(same.evict, [], 'control: same orchestrator is a no-op');
  const p = plain(R.planOrchestrator(tabs, {id: 'dddd0004', label: 'v3'}, 40));
  assert.deepEqual(p.evict, ['aaaa0001']);
  assert.deepEqual(p.tabs.map(t => [t.id, t.kind]), [['dddd0004', 'orch'], ['bbbb0002', 'worker']]);
  const gone = plain(R.planOrchestrator(tabs, null, 40));
  assert.deepEqual(gone.tabs.map(t => t.id), ['bbbb0002'], 'no live orchestrator → orchestrator tab removed');
});

// ── 2026-09-15 淘汰規則：不動等權限的分頁；全部都在等 → 要人確認；可以復原 ──
const WW = (id, t) => Object.assign(W(id, t), {waiting: true});

test('full: skips waiting tabs and evicts the least recently used non-waiting worker', () => {
  // bbbb0002 最久沒用但在等權限 → 略過；cccc0003 是非 waiting 裡最久沒用的
  const tabs = [ORCH, WW('bbbb0002', 10), W('cccc0003', 20), W('dddd0004', 30)];
  const p = plain(R.planOpen(tabs, {id: 'eeee0005'}, 50, 3));
  assert.equal(!!p.needsConfirm, false);
  assert.deepEqual(p.evict, ['cccc0003']);
  assert.deepEqual(p.tabs.map(t => t.id), ['aaaa0001', 'bbbb0002', 'dddd0004', 'eeee0005']);
  // 對照組：同樣的 usedAt、沒有人在等 → 淘汰的是 bbbb0002（證明上面是 waiting 造成的差別）
  const ctrl = plain(R.planOpen([ORCH, W('bbbb0002', 10), W('cccc0003', 20), W('dddd0004', 30)], {id: 'eeee0005'}, 50, 3));
  assert.deepEqual(ctrl.evict, ['bbbb0002']);
});

test('full and every worker is waiting: needs confirmation, evicts nothing, opens nothing', () => {
  const tabs = [ORCH, WW('bbbb0002', 20), WW('cccc0003', 10), WW('dddd0004', 30)];
  const p = plain(R.planOpen(tabs, {id: 'eeee0005', waiting: true}, 50, 3));
  assert.equal(p.needsConfirm, true);
  assert.equal(p.candidate, 'cccc0003', 'candidate is the least recently used one');
  assert.deepEqual(p.evict, []);
  assert.deepEqual(p.tabs.map(t => t.id), tabs.map(t => t.id), 'tabs unchanged');
  assert.equal(p.active, null);
  // 對照組：其中一支不在等 → 不用確認，直接淘汰那一支
  const ctrl = plain(R.planOpen([ORCH, WW('bbbb0002', 20), W('cccc0003', 10), WW('dddd0004', 30)], {id: 'eeee0005'}, 50, 3));
  assert.equal(!!ctrl.needsConfirm, false);
  assert.deepEqual(ctrl.evict, ['cccc0003']);
});

test('confirmed open (allowWaiting) uses the waiting flags as they are now', () => {
  const tabs = [ORCH, WW('bbbb0002', 20), WW('cccc0003', 10), WW('dddd0004', 30)];
  const forced = plain(R.planOpen(tabs, {id: 'eeee0005'}, 50, 3, true));
  assert.equal(!!forced.needsConfirm, false);
  assert.deepEqual(forced.evict, ['cccc0003'], 'all waiting → least recently used waiting one');
  assert.deepEqual(forced.tabs.map(t => t.id), ['aaaa0001', 'bbbb0002', 'dddd0004', 'eeee0005']);
  // 確認框開著時 state 更新：dddd0004 不再等權限 → 確認時淘汰它，不是當初提示的 cccc0003
  const fresh = R.planMeta(tabs, {dddd0004: {waiting: false}});
  assert.deepEqual(plain(R.planOpen(fresh, {id: 'eeee0005'}, 50, 3, true)).evict, ['dddd0004']);
  // 對照組：allowWaiting 只放寬「全部都在等」的情況，不影響一般淘汰
  assert.deepEqual(plain(R.planOpen([ORCH, WW('bbbb0002', 10), W('cccc0003', 20)], {id: 'eeee0005'}, 50, 2, true)).evict,
    ['cccc0003']);
});

test('already open id only switches (even when full and all waiting); below the limit never evicts', () => {
  const full = [ORCH, WW('bbbb0002', 20), WW('cccc0003', 10), WW('dddd0004', 30)];
  const p = plain(R.planOpen(full, {id: 'cccc0003'}, 50, 3));
  assert.equal(!!p.needsConfirm, false);
  assert.deepEqual(p.evict, []);
  assert.equal(p.active, 'cccc0003');
  const room = plain(R.planOpen([ORCH, WW('bbbb0002', 20), WW('cccc0003', 10)], {id: 'eeee0005'}, 50, 3));
  assert.equal(!!room.needsConfirm, false);
  assert.deepEqual(room.evict, []);
  assert.deepEqual(room.tabs.map(t => t.id), ['aaaa0001', 'bbbb0002', 'cccc0003', 'eeee0005']);
});

test('undo puts the evicted tab back at its old position and closes the tab that was just opened', () => {
  const before = [ORCH, W('bbbb0002', 10), WW('cccc0003', 20), W('dddd0004', 30)];
  const opened = plain(R.planOpen(before, {id: 'eeee0005'}, 50, 3));
  assert.deepEqual(opened.evict, ['bbbb0002']);
  const undo = {tab: before[1], index: 1, opened: 'eeee0005'};
  const u = plain(R.planUndo(opened.tabs, undo, 60, 3));
  assert.deepEqual(u.tabs.map(t => t.id), before.map(t => t.id), 'back to the tabs before the chip was clicked');
  assert.deepEqual(u.evict, ['eeee0005']);
  assert.equal(u.active, 'bbbb0002');
  assert.equal(u.tabs[1].usedAt, 60);
  assert.equal(u.tabs[1].label, 'Lbbbb0002');
  // 對照組：期間已經有一格被關、還有空位 → 剛開的那格保留
  const roomy = opened.tabs.filter(t => t.id !== 'dddd0004');
  const k = plain(R.planUndo(roomy, undo, 60, 3));
  assert.deepEqual(k.evict, []);
  assert.deepEqual(k.tabs.map(t => t.id), ['aaaa0001', 'bbbb0002', 'cccc0003', 'eeee0005']);
});

test('undo is refused when it cannot make room, and is a no-op when the tab is already back', () => {
  const tabs = [ORCH, WW('cccc0003', 20), W('dddd0004', 30), W('ffff0006', 40)];
  const undo = {tab: W('bbbb0002', 10), index: 1, opened: 'eeee0005'};   // 剛開的那格已經不在了
  assert.equal(R.planUndo(tabs, undo, 60, 3), null);
  assert.equal(R.planUndo([ORCH, W('bbbb0002', 10)], undo, 60, 3), null, 'already open');
  assert.equal(R.planUndo(tabs, {tab: {id: 'bad'}, index: 1, opened: 'eeee0005'}, 60, 3), null, 'invalid id');
  assert.notEqual(R.planUndo(tabs.slice(0, 3), undo, 60, 3), null, 'control: room available');
});

// ── 2026-09-15 雙向跳轉：任務 → 分頁「有分頁才切、沒分頁不動、算用到」 ──
test('reveal: an open tab is switched to and counts as used; no tab → null (nothing opens, nothing evicted)', () => {
  const tabs = [ORCH, W('bbbb0002', 10), W('cccc0003', 20)];
  const p = plain(R.planReveal(tabs, 'bbbb0002', 99));
  assert.equal(p.active, 'bbbb0002');
  assert.deepEqual(p.evict, []);
  assert.deepEqual(p.tabs.map(t => t.id), tabs.map(t => t.id), 'same tabs, same order');
  assert.equal(p.tabs.find(t => t.id === 'bbbb0002').usedAt, 99, 'switching counts as used');
  assert.equal(tabs[1].usedAt, 10, 'planning does not mutate the input');
  assert.equal(R.planReveal(tabs, 'dddd0004', 99), null, 'no tab for that session → do nothing');
  assert.equal(R.planReveal([ORCH, W('bbbb0002', 10), W('cccc0003', 20), W('eeee0005', 30)], 'dddd0004', 99), null,
    'even when full: no tab → no eviction');
});

test('reveal counts as used: the revealed tab is no longer the eviction candidate', () => {
  const tabs = [ORCH, W('bbbb0002', 10), W('cccc0003', 20), W('dddd0004', 30)];
  assert.deepEqual(plain(R.planOpen(tabs, {id: 'eeee0005'}, 50, 3)).evict, ['bbbb0002'], 'control');
  const used = R.planReveal(tabs, 'bbbb0002', 40).tabs;
  assert.deepEqual(plain(R.planOpen(used, {id: 'eeee0005'}, 50, 3)).evict, ['cccc0003']);
});

// ── 2026-09-15 SHELL 分組：上限獨立、不佔 worker、不淘汰 worker ──
const S = (id, t) => ({id, kind: 'shell', label: 'T', openedAt: t, usedAt: t});

test('shell limit comes from the server value; unreadable falls back to 1', () => {
  assert.equal(R.maxShellsFor(2), 2);
  assert.equal(R.maxShellsFor(4), 4);
  for (const bad of [undefined, null, '', 'x', NaN, 0, -1, 1.5]) assert.equal(R.maxShellsFor(bad), 1, String(bad));
});

test('shell tabs open up to their own limit, then report full without touching anything', () => {
  let tabs = [ORCH, W('bbbb0002', 10), W('cccc0003', 20), W('dddd0004', 30)];     // workers already full
  const a = plain(R.planShell(tabs, 40, 2));
  assert.equal(a.active, 'shell-1');
  assert.deepEqual(a.evict, [], 'opening a shell never evicts a worker');
  tabs = a.tabs;
  const b = plain(R.planShell(tabs, 41, 2));
  assert.equal(b.active, 'shell-2');
  tabs = b.tabs;
  const c = plain(R.planShell(tabs, 42, 2));
  assert.equal(c.full, true);
  assert.deepEqual(c.evict, []);
  assert.deepEqual(c.tabs.map(t => t.id), tabs.map(t => t.id), 'full → tabs unchanged');
  assert.equal(plain(R.planShell(tabs, 42, 3)).full, undefined, 'control: a bigger server limit allows a third');
});

test('shells do not count against the worker limit (and are never picked for eviction)', () => {
  const tabs = [ORCH, W('bbbb0002', 10), W('cccc0003', 20), S('shell-1', 1), S('shell-2', 2)];
  const p = plain(R.planOpen(tabs, {id: 'dddd0004'}, 50, 3));
  assert.deepEqual(p.evict, [], 'two workers + two shells, limit 3 → third worker opens without eviction');
  const full = plain(R.planOpen(p.tabs, {id: 'eeee0005'}, 60, 3));
  assert.deepEqual(full.evict, ['bbbb0002'], 'fourth worker evicts a worker, not a (older) shell');
  assert.ok(full.tabs.some(t => t.id === 'shell-1') && full.tabs.some(t => t.id === 'shell-2'));
});

test('shell tabs can be closed; orchestrator handoff keeps them; a closed number is reused only when free', () => {
  const tabs = [ORCH, S('shell-1', 1), S('shell-2', 2)];
  const c = plain(R.planClose(tabs, 'shell-1', 'shell-1'));
  assert.deepEqual(c.evict, ['shell-1']);
  assert.equal(plain(R.planShell(c.tabs, 3, 2)).active, 'shell-3', 'next number is after the highest open one');
  const h = plain(R.planOrchestrator(tabs, {id: 'dddd0004'}, 5));
  assert.deepEqual(h.tabs.map(t => t.id), ['dddd0004', 'shell-1', 'shell-2']);
});

test('tab meta follows state: title and waiting flag update, orchestrator never marked waiting', () => {
  const tabs = [ORCH, W('bbbb0002', 10)];
  assert.equal(R.planMeta(tabs, {cccc0003: {label: 'x'}}), tabs, 'unrelated ids → same array (no re-render)');
  const p = plain(R.planMeta(tabs, {bbbb0002: {label: '新標題', waiting: true}, aaaa0001: {label: 'o', waiting: true}}));
  assert.deepEqual(p.map(t => [t.id, t.label, !!t.waiting]),
    [['aaaa0001', 'o', false], ['bbbb0002', '新標題', true]]);
});
