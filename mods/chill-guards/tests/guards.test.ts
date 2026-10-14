// chill-guards 0.2: the watermark for every instance's orchestrator, fail-open
// Stop on any error, the status line (ctx% + hwmon pending digest), and
// /token-audit. Pure helpers first, then through the engine.

import type { On, SessionContextUsage } from 'claude-code'
import { describe, expect, mock, test } from 'claude-code/testing'
import { hwmonText, pendingOf, statusLine } from '../hooks/hwmon-view'
import { registries } from '../hooks/instances'
import { auditArgs, tokenAuditScript } from '../hooks/token-audit'
import { handoverPath } from '../hooks/watermark'

const HOME = '/home/test'
const WORK_ORCH = '261c2659-2a4f-48ca-9d78-f94b8555ab0b'
const PERSONAL_ORCH = '725326cf-0000-4000-8000-000000000000'
const WORKER = '5cc14e87-0000-0000-0000-000000000000'
const NOW = new Date(2026, 9, 14, 12, 0, 0).getTime()
const WINDOW = 1_000_000
const HWMON_STATE = JSON.stringify({ digest: {
  sleep_wake: { last_seen: 1, pending: { count: 4, first: 0, last: 1, first_at: 't0', last_at: 't4', notes: [] } },
  pressure: { last_seen: 1, pending: null },
} })

describe('pure helpers', () => {
  test('registries: work always, others from orch-instances.json, malformed → work + error', () => {
    expect(registries(HOME, undefined).list).toEqual([{ instance: 'work', path: `${HOME}/.claude/dispatch-orchestrators` }])
    const both = registries(HOME, JSON.stringify({ instances: [{ name: 'personal', panel_port: 8790 }, { name: 'BAD' }] }))
    expect(both.list.map(r => r.path)).toEqual([`${HOME}/.claude/dispatch-orchestrators`, `${HOME}/.claude/dispatch-orchestrators-personal`])
    const broken = registries(HOME, '{nope')
    expect(broken.list).toHaveLength(1)
    expect(broken.error).toContain('不是 JSON')
  })
  test('handover path per instance', () => {
    expect(handoverPath(HOME, NOW)).toBe(`${HOME}/orchestrator-HANDOVER-2026-10-14.md`)
    expect(handoverPath(HOME, NOW, 'personal')).toBe(`${HOME}/orchestrator-HANDOVER-personal-2026-10-14.md`)
  })
  test('hwmon pending digest → status text', () => {
    expect(hwmonText(pendingOf(HWMON_STATE))).toBe('hwmon 待摘要 sleep_wake×4')
    expect(hwmonText(pendingOf('{}'))).toBeUndefined()
    expect(hwmonText(pendingOf('not json'))).toBeUndefined()
    expect(statusLine('ctx 55%', 'hwmon 待摘要 x×1')).toBe('ctx 55% · hwmon 待摘要 x×1')
    expect(statusLine(undefined, undefined)).toBeUndefined()
  })
  test('token-audit args: whitelist, --no-log added, no shell words', () => {
    expect(auditArgs('')).toEqual({ argv: ['--no-log'] })
    expect(auditArgs('--days 1 --top 5')).toEqual({ argv: ['--days', '1', '--top', '5', '--no-log'] })
    expect(auditArgs('--session 82221177 --whole')).toEqual({ argv: ['--session', '82221177', '--whole'] })
    expect('error' in auditArgs('--freeze')).toBe(true)
    expect('error' in auditArgs('--session $(rm -rf ~)')).toBe(true)
    expect('error' in auditArgs('--days')).toBe(true)
    expect(tokenAuditScript(HOME, undefined)).toBe(`${HOME}/.claude/skills/dispatch/token_audit.py`)
  })
})

// ── through the engine ───────────────────────────────────────

type World = {
  files: Record<string, string>
  mtimes?: Record<string, number>
  context?: SessionContextUsage
  sessionId?: string
  readFails?: boolean
  run?: { exitCode: number; stdout: string; stderr?: string }
  argv: string[][]
  toasts: string[]
  status: (string | undefined)[]
  below?: { block?: string }
}

const ctx = (percent: number): SessionContextUsage => ({ tokens: percent * 10_000, window: WINDOW, percent })

function world(on: On, w: World): void {
  mock.env(on, { HOME })
  mock.clock(on, { now: NOW })
  on('fs.exists', ($, e) => ({ value: e.path in w.files }))
  on('fs.read', ($, e) => {
    if (w.readFails === true) {
      throw new Error('EACCES')
    }
    const text = w.files[e.path]
    if (text === undefined) {
      throw new Error('ENOENT')
    }
    return { value: text }
  })
  on('fs.stat', ($, e) => {
    const mtimeMs = w.mtimes?.[e.path]
    if (mtimeMs === undefined) {
      throw new Error('ENOENT')
    }
    return { value: { kind: 'file', size: 1, mtimeMs, isLink: false } }
  })
  on('session.usage', () => ({ value: { startedAt: 0, context: w.context ?? { window: WINDOW }, rateLimits: [] } }))
  on('session.id', () => ({ value: w.sessionId ?? WORK_ORCH }))
  on('session.messages', () => ({ value: [{ role: 'user', text: 'x', toolUses: [] }, { role: 'assistant', text: '已派工。', toolUses: [] }] }))
  on('process.run', ($, e) => {
    w.argv.push([...e.argv])
    const r = w.run ?? { exitCode: 0, stdout: '' }
    return { value: { exitCode: r.exitCode, stdout: r.stdout, stderr: r.stderr ?? '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('ui.toast', ($, e) => {
    w.toasts.push(e.text)
    return { value: undefined }
  })
  on('ui.status', ($, e) => {
    w.status.push(e.text)
    return { value: undefined }
  })
  on('ui.log', () => ({ value: undefined }))
  on('classic.Stop', () => (w.below ?? {}))
  on('session.measure', ($, e) => ({ changed: e.changed }))
}

const REGISTRIES = {
  [`${HOME}/.claude/dispatch-orchestrators`]: '# c\n23ba5310  # 前任\n261c2659  # 現任\n',
  [`${HOME}/.claude/dispatch-orchestrators-personal`]: '725326cf  # personal\n',
  [`${HOME}/.claude/orch-instances.json`]: JSON.stringify({ instances: [{ name: 'personal' }] }),
}
const fresh = (extra: Partial<World> = {}): World => ({ files: { ...REGISTRIES }, argv: [], toasts: [], status: [], ...extra })
const stop = (sessionId: string) => ({ stop_hook_active: false, session_id: sessionId, last_assistant_message: '已派工。' }) as const

describe('classic.Stop watermark for every instance', () => {
  test('work orchestrator ≥70 blocks with the work handover path', async ($, on) => {
    world(on, fresh({ context: ctx(72) }))
    expect((await $.classic.Stop(stop(WORK_ORCH))).block).toContain('orchestrator-HANDOVER-2026-10-14.md')
  })
  test('personal orchestrator is guarded too, with its own handover path', async ($, on) => {
    world(on, fresh({ context: ctx(81), sessionId: PERSONAL_ORCH }))
    expect((await $.classic.Stop(stop(PERSONAL_ORCH))).block).toContain('orchestrator-HANDOVER-personal-2026-10-14.md')
  })
  test('a worker and a former orchestrator pass untouched', async ($, on) => {
    const w = fresh({ context: ctx(95), sessionId: WORKER })
    world(on, w)
    expect((await $.classic.Stop(stop(WORKER))).block).toBeUndefined()
    expect((await $.classic.Stop(stop('23ba5310-0000'))).block).toBeUndefined()
    expect(w.toasts).toEqual([])
  })
  test('a broken orch-instances.json still guards work (fallback)', async ($, on) => {
    const w = fresh({ context: ctx(90) })
    w.files[`${HOME}/.claude/orch-instances.json`] = '{broken'
    world(on, w)
    expect((await $.classic.Stop(stop(WORK_ORCH))).block).toContain('90%')
  })
  test('any read failure fails open: no block, nothing thrown', async ($, on) => {
    world(on, fresh({ context: ctx(95), readFails: true }))
    expect((await $.classic.Stop(stop(WORK_ORCH))).block).toBeUndefined()
  })
  test('no registry files at all: nothing to guard, passes', async ($, on) => {
    world(on, { files: {}, argv: [], toasts: [], status: [], context: ctx(95) })
    expect((await $.classic.Stop(stop(WORK_ORCH))).block).toBeUndefined()
  })
  test('a block from beneath (settings askguard) is kept, not doubled', async ($, on) => {
    world(on, fresh({ context: ctx(95), below: { block: 'settings hook said so' } }))
    expect((await $.classic.Stop(stop(WORK_ORCH))).block).toBe('settings hook said so')
  })
})

describe('status line', () => {
  test('orchestrator: ctx% and hwmon pending digest together', async ($, on) => {
    const w = fresh({ context: ctx(55) })
    w.files[`${HOME}/orchestrator/state/hwmon/state.json`] = HWMON_STATE
    world(on, w)
    await $.session.measure({ context: ctx(55), rateLimits: [], changed: ['context'] })
    expect(w.status.at(-1)).toBe('ctx 55% · hwmon 待摘要 sleep_wake×4')
    expect(w.toasts).toEqual(['context 55%：該準備交接'])
  })
  test('worker: hwmon only; nothing buffered: cleared', async ($, on) => {
    const w = fresh({ context: ctx(80), sessionId: WORKER })
    w.files[`${HOME}/orchestrator/state/hwmon/state.json`] = HWMON_STATE
    world(on, w)
    await $.session.measure({ context: ctx(80), rateLimits: [], changed: ['context'] })
    expect(w.status.at(-1)).toBe('hwmon 待摘要 sleep_wake×4')
    w.files[`${HOME}/orchestrator/state/hwmon/state.json`] = '{"digest": {}}'
    await $.session.measure({ context: ctx(80), rateLimits: [], changed: ['context'] })
    expect(w.status.at(-1)).toBeUndefined()
  })
})

const run = (args: string) => ({ command: 'token-audit', args, origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 160 } }) as const
const SCRIPT = `${HOME}/.claude/skills/dispatch/token_audit.py`

describe('/token-audit', () => {
  test('runs token_audit.py with whitelisted argv', async ($, on) => {
    const w = fresh({ run: { exitCode: 0, stdout: 'context 內容來源…' } })
    w.files[SCRIPT] = '#'
    world(on, w)
    const out = await $.command.run(run('--session 82221177 --top 3'))
    expect(w.argv).toEqual([['python3', SCRIPT, '--session', '82221177', '--top', '3']])
    expect(out.text).toContain('context 內容來源')
  })
  test('refuses unknown args without running anything', async ($, on) => {
    const w = fresh()
    w.files[SCRIPT] = '#'
    world(on, w)
    const out = await $.command.run(run('--freeze'))
    expect(w.argv).toEqual([])
    expect(out.text).toContain('不接受的參數')
  })
  test('missing script explains instead of failing', async ($, on) => {
    const w = fresh()
    world(on, w)
    const out = await $.command.run(run(''))
    expect(w.argv).toEqual([])
    expect(out.text).toContain('找不到')
  })
  test('non-zero exit is reported with rc and stderr', async ($, on) => {
    const w = fresh({ run: { exitCode: 2, stdout: '', stderr: '❌ session 找到 0 份' } })
    w.files[SCRIPT] = '#'
    world(on, w)
    const out = await $.command.run(run('--session ffffffff'))
    expect(out.text).toContain('rc=2')
    expect(out.text).toContain('找到 0 份')
  })
})
