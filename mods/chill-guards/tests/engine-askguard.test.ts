// Engine: askguard through classic.Stop, with registry, transcript and panel
// answered by the test. Seven cases per guard (mod-testing-research §4.2):
// block, allow, read failure, process failure, timeout, stop_hook_active,
// a block from beneath. Every stub counts its calls and the tests assert the
// ones that must run did run: a missing stub skips the hook silently and a
// fail-open guard would then "pass" for the wrong reason.

import type { On, SessionMessage } from 'claude-code'
import { describe, expect, mock, test } from 'claude-code/testing'
import { STOP_CASES } from './fixtures/stop-cases'

const ORCH = '261c2659'
const ORCH_SID = `${ORCH}-2a4f-48ca-9d78-f94b8555ab0b`
const WORKER_SID = '5cc14e87-0000-0000-0000-000000000000'
const REGISTRY = `# 註解\n# 355af22c  # 前任\n8e45a158  # 舊\n${ORCH}  # 現任\n`
const KNOWN = 'ff057160803f'

type Panel = { exitCode: number; stdout: string } | 'throws' | 'timeout'
type World = { below?: { block?: string }; registry?: string; rows: SessionMessage[]; panel?: Panel; calls: Record<string, number> }

const row = (role: 'user' | 'assistant', text: string): SessionMessage => ({ role, text, toolUses: [] })
const count = (w: World, name: string): void => {
  w.calls[name] = (w.calls[name] ?? 0) + 1
}

function world(on: On, w: World): void {
  mock.env(on, { HOME: '/home/test' })
  on('fs.exists', ($, e) => {
    count(w, 'fs.exists')
    return { value: e.path.endsWith('/dispatch-orchestrators') && w.registry !== undefined }
  })
  on('fs.read', () => {
    count(w, 'fs.read')
    if (w.registry === undefined) {
      throw new Error('ENOENT')
    }
    return { value: w.registry }
  })
  on('session.usage', () => ({ value: { startedAt: 0, context: { window: 1_000_000 }, rateLimits: [] } }))
  on('session.messages', () => {
    count(w, 'session.messages')
    return { value: w.rows }
  })
  on('process.run', () => {
    count(w, 'process.run')
    if (w.panel === 'throws') {
      throw new Error('spawn python3 ENOENT')
    }
    if (w.panel === 'timeout') {
      throw new Error('process.run timed out after 5000ms')       // $.process.run rejects past timeoutMs
    }
    const p = w.panel ?? { exitCode: 0, stdout: '[]' }
    return { value: { exitCode: p.exitCode, stdout: p.stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('ui.toast', () => ({ value: undefined }))
  on('ui.log', () => ({ value: undefined }))
  on('classic.Stop', () => {
    count(w, 'below')
    return w.below ?? {}
  })
}

const stop = { stop_hook_active: false, session_id: ORCH_SID } as const
const asking = (extra: Partial<World> = {}): World => ({
  registry: REGISTRY, rows: [row('user', 'x'), row('assistant', '要我合併嗎？')], calls: {}, ...extra,
})
const withId = (panel: Panel): World => asking({
  rows: [row('user', 'x'), row('assistant', `決策 ${KNOWN}：要我合併嗎？`)], panel,
})

describe('classic.Stop: askguard', () => {
  test('block: the orchestrator asks without an id', async ($, on) => {
    const w = asking()
    world(on, w)
    const out = await $.classic.Stop({ ...stop, last_assistant_message: '要我合併嗎？' })
    expect(out.block).toContain('panel_decisions.py add')
    expect(w.calls['session.messages']).toBe(1)
    expect(w.calls['process.run']).toBeUndefined()          // no id → the panel is never asked
  })
  test('allow: the id exists in the panel', async ($, on) => {
    const w = withId({ exitCode: 0, stdout: JSON.stringify([{ id: KNOWN, status: 'open' }]) })
    world(on, w)
    const out = await $.classic.Stop({ ...stop, last_assistant_message: `決策 ${KNOWN}：要我合併嗎？` })
    expect(out.block).toBeUndefined()
    expect(w.calls['process.run']).toBe(1)
  })
  test('allow: a worker session — its transcript is never read', async ($, on) => {
    const w = asking()
    world(on, w)
    expect((await $.classic.Stop({ stop_hook_active: false, session_id: WORKER_SID, last_assistant_message: '要我合併嗎？' })).block)
      .toBeUndefined()
    // 規格（askguard.py）：worker 連 transcript 都不讀。登記檔會被讀（askguard 與 ctxguard 各一次，
    // 兩個 guard 各自判斷身分），所以只斷言「有讀登記檔、沒讀 transcript、沒問面板」，不數登記檔讀幾次。
    // 2026-10-14 第一版寫成 fs.read === 1：Leon 實跑得到 2（兩個 guard 各讀一次），而 0.2.0 其實還讀了 messages。
    expect(w.calls['fs.read']).toBeGreaterThan(0)
    expect(w.calls['session.messages']).toBeUndefined()
    expect(w.calls['process.run']).toBeUndefined()
  })
  test('fail-open: the registry is missing', async ($, on) => {
    const w = asking({ registry: undefined })
    world(on, w)
    expect((await $.classic.Stop({ ...stop, last_assistant_message: '要我合併嗎？' })).block).toBeUndefined()
    expect(w.calls['fs.exists']).toBeGreaterThan(0)
  })
  test('fail-open: the panel list exits non-zero', async ($, on) => {
    const w = withId({ exitCode: 1, stdout: '' })
    world(on, w)
    expect((await $.classic.Stop({ ...stop, last_assistant_message: `決策 ${KNOWN}：要我合併嗎？` })).block).toBeUndefined()
    expect(w.calls['process.run']).toBe(1)
  })
  test('fail-open: the panel process cannot start', async ($, on) => {
    const w = withId('throws')
    world(on, w)
    expect((await $.classic.Stop({ ...stop, last_assistant_message: `決策 ${KNOWN}：要我合併嗎？` })).block).toBeUndefined()
    expect(w.calls['process.run']).toBe(1)
  })
  test('fail-open: the panel list times out (> 5 s)', async ($, on) => {
    const w = withId('timeout')
    world(on, w)
    expect((await $.classic.Stop({ ...stop, last_assistant_message: `決策 ${KNOWN}：要我合併嗎？` })).block).toBeUndefined()
    expect(w.calls['process.run']).toBe(1)
  })
  test('stop_hook_active lets the continuation end without reading anything', async ($, on) => {
    const w = asking()
    world(on, w)
    expect((await $.classic.Stop({ ...stop, stop_hook_active: true, last_assistant_message: '要我合併嗎？' })).block).toBeUndefined()
    expect(w.calls['session.messages']).toBeUndefined()
  })
  test('a block from beneath (settings hook) is kept, not doubled', async ($, on) => {
    const w = asking({ below: { block: 'askguard.py said so' } })
    world(on, w)
    expect((await $.classic.Stop({ ...stop, last_assistant_message: '要我合併嗎？' })).block).toBe('askguard.py said so')
    expect(w.calls.below).toBe(1)
  })
})

describe('classic.Stop: golden real texts through the engine', () => {
  for (const c of STOP_CASES) {
    test(c.name, async ($, on) => {
      const w = asking({ rows: [row('user', 'x'), row('assistant', c.text)] })
      world(on, w)
      const out = await $.classic.Stop({ ...stop, last_assistant_message: c.text })
      expect(out.block === undefined ? 'allow' : 'block').toBe(c.expect)
      expect(w.calls['session.messages']).toBe(1)
    })
  }
})
