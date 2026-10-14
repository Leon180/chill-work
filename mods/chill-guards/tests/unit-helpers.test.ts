// Unit: the pure helpers behind the watermark, status line and /token-audit
// (no `$`). The engine path is in engine-guards.test.ts.

import { describe, expect, test } from 'claude-code/testing'
import { hwmonText, pendingOf, statusLine } from '../hooks/hwmon-view'
import { registries } from '../hooks/instances'
import { auditArgs, tokenAuditScript } from '../hooks/token-audit'
import { handoverPath, planStop, EMPTY_WATERMARK } from '../hooks/watermark'

const HOME = '/home/test'
const NOW = new Date(2026, 9, 14, 12, 0, 0).getTime()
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
  test('watermark plan: none below 70, block at a band, toast with a fresh handover', () => {
    const path = handoverPath(HOME, NOW)
    expect(planStop({ percent: 65, mark: EMPTY_WATERMARK, handoverFresh: false, path }).action).toBe('none')
    expect(planStop({ percent: 72, mark: EMPTY_WATERMARK, handoverFresh: false, path }).action).toBe('block')
    expect(planStop({ percent: 72, mark: EMPTY_WATERMARK, handoverFresh: true, path }).action).toBe('toast')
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
