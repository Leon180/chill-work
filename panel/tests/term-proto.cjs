const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ctx = vm.createContext({window: {}, Buffer, Promise, setTimeout});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../js/term-proto.js'), 'utf8'), ctx);
const P = ctx.window.TermProto;

test('SSE frames split across chunks are reassembled; comments are ignored', () => {
  const got = [];
  const feed = P.createSseParser((n, d) => got.push([n, d]));
  feed('event: out\nda');
  feed('ta: aGVs\n\n: ping\n\nevent: exit\ndata: "bye"\n\n');
  assert.deepEqual(got, [['out', 'aGVs'], ['exit', '"bye"']]);
});

test('control: a frame without the blank-line terminator is not emitted yet', () => {
  const got = [];
  const feed = P.createSseParser((n, d) => got.push([n, d]));
  feed('event: out\ndata: AAAA\n');
  assert.equal(got.length, 0);
  feed('\n');
  assert.equal(got.length, 1);
});

test('base64 decodes to raw bytes (UTF-8 split across frames stays intact)', () => {
  const bytes = Buffer.from('核可', 'utf8');
  const a = P.b64ToBytes(bytes.subarray(0, 2).toString('base64'));
  const b = P.b64ToBytes(bytes.subarray(2).toString('base64'));
  assert.equal(Buffer.concat([Buffer.from(a), Buffer.from(b)]).toString('utf8'), '核可');
});

function deferred() { let r; const p = new Promise(res => { r = res; }); return {p, r}; }

test('input queue: only one request in flight, later keys batch, seq strictly +1', async () => {
  const calls = [], gates = [];
  const q = P.createInputQueue((seq, text) => { calls.push([seq, text]); const d = deferred(); gates.push(d); return d.p; }, () => {});
  q.push('a'); q.push('b'); q.push('c');
  assert.deepEqual(calls, [[1, 'a']]);                 // b、c 等第一趟回來
  gates[0].r({ok: true}); await new Promise(r => setTimeout(r, 0));
  assert.deepEqual(calls, [[1, 'a'], [2, 'bc']]);
  gates[1].r({ok: true}); await new Promise(r => setTimeout(r, 0));
  assert.equal(q.state().inflight, false);
});

test('input queue: a failure stops the queue (no silent retry of a keystroke)', async () => {
  const calls = []; let failed = '';
  const q = P.createInputQueue((seq, text) => { calls.push(seq); return Promise.resolve({ok: false, message: 'seq'}); }, m => { failed = m; });
  q.push('y'); await new Promise(r => setTimeout(r, 0));
  q.push('y');
  assert.deepEqual(calls, [1]);
  assert.equal(failed, 'seq');
  assert.equal(q.state().broken, true);
});

test('input queue: large paste is chunked and never splits a surrogate pair', async () => {
  const sent = [];
  const q = P.createInputQueue((seq, text) => { sent.push(text); return Promise.resolve({ok: true}); }, () => {});
  const big = 'x'.repeat(P.MAX_CHARS - 1) + '😀' + 'y'.repeat(10);
  q.push(big);
  for (let i = 0; i < 5; i++) await new Promise(r => setTimeout(r, 0));
  assert.equal(sent.join(''), big);
  assert.ok(sent.every(t => t.length <= P.MAX_CHARS));
  assert.ok(sent.every(t => { const c = t.charCodeAt(t.length - 1); return !(c >= 0xD800 && c <= 0xDBFF); }));
});
