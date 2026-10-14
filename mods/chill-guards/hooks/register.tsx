// chill-guards: askguard + ctxguard (the context watermark) as Stop hooks,
// /token-audit, and hwmon's pending digest on the status line. Replaces the
// settings.json command hooks for askguard/ctxguard: a mod hook has no exit
// code, so a missing file or a bug can never turn into "rc=2 blocks every
// session" (2026-10-14). Every function that takes $ lives in this file (the
// engine follows $ only within one file); the rules are pure modules beside it.
//
// Fail-open everywhere: each guard is wrapped so a throw, a denied read or a
// missing file answers `below` (what the rest of the chain decided) unchanged.

import { atom, read, update } from 'claude-code'
import type { ClassicEventOf, ClassicResultOf, EngineInterface, Register } from 'claude-code'
import { currentOrchestrator, evaluate, turnTexts, type Verdict } from './askguard'
import { hwmonText, pendingOf, statusLine } from './hwmon-view'
import { registries } from './instances'
import { TOKEN_AUDIT_TIMEOUT_MS, USAGE, auditArgs, tokenAuditScript } from './token-audit'
import {
  EMPTY_WATERMARK, afterReading, contextPercent, currentBand, handoverPath, isFresh, planStop, statusText,
  toastLevel, toastText, withBlocked, withToasted,
} from './watermark'

type StopInput = ClassicEventOf['classic.Stop']
type StopResult = ClassicResultOf['classic.Stop']

const PANEL_TIMEOUT_MS = 5000
const watermark = atom({ plugin: 'chill-guards', key: 'watermark' } as const, EMPTY_WATERMARK)

const reasonOf = (error: unknown): string => (error instanceof Error ? error.message : String(error))
const debug = ($: EngineInterface, text: string): void => $.ui.log(`chill-guards ${text}`.slice(0, 500), { to: 'debug' })

async function home($: EngineInterface): Promise<string> {
  const value = await $.env.get('HOME')
  if (value === undefined || value === '') {
    throw new Error('HOME is unset')
  }
  return value
}

/** A file's text, or undefined when it does not exist. Other failures reject. */
async function readIfExists($: EngineInterface, path: string): Promise<string | undefined> {
  return (await $.fs.exists(path)) ? $.fs.read(path) : undefined
}

// ── askguard ────────────────────────────────────────────────

async function panelDecisionIds($: EngineInterface): Promise<ReadonlySet<string>> {
  const override = await $.env.get('ASKGUARD_PANEL_DECISIONS')
  const script = override !== undefined && override !== '' ? override : `${await home($)}/cat-cafe-panel/panel_decisions.py`
  const ran = await $.process.run(['python3', script, 'list'], { timeoutMs: PANEL_TIMEOUT_MS })
  if (ran.exitCode !== 0) {
    throw new Error(`panel list rc=${ran.exitCode}: ${ran.stderr.trim().slice(0, 200)}`)
  }
  const rows: unknown = JSON.parse(ran.stdout)
  if (!Array.isArray(rows)) {
    throw new Error('panel list 輸出不是 JSON 陣列')
  }
  return new Set(rows.map(row => String((row as { id?: unknown } | null)?.id ?? '')))
}

async function askguardVerdict($: EngineInterface, e: StopInput): Promise<Verdict> {
  const registry = await readIfExists($, `${await home($)}/.claude/dispatch-orchestrators`)
  if (registry === undefined) {
    return { decision: 'allow', why: 'fail-open：沒有 dispatch-orchestrators' }
  }
  // 不是現任 orchestrator 就到此為止：連 transcript 都不讀（同 askguard.py 的 run()）。
  // 0.2.0 先讀 messages 才判斷身分，worker 每次結束回合都白讀一次自己的 transcript。
  const sessionId = String(e.session_id ?? '')
  const orchestrator = currentOrchestrator(registry)
  if (orchestrator === '' || sessionId.slice(0, 8) !== orchestrator) {
    return { decision: 'allow', why: `非現任 orchestrator（session=${sessionId.slice(0, 8)}）` }
  }
  const rows = await $.session.messages()
  if ('deny' in rows) {
    return { decision: 'allow', why: 'fail-open：session.messages denied' }
  }
  const texts = turnTexts(rows)
  const last = e.last_assistant_message ?? ''
  const withLast = last.trim() !== '' && texts.at(-1) !== last ? [...texts, last] : texts
  return evaluate({ sessionId, texts: withLast, registry, listIds: () => panelDecisionIds($) })
}

// ── ctxguard（context watermark）────────────────────────────

/** The instance whose registry names `sessionId` as its current orchestrator, or undefined. */
async function orchestratorInstance($: EngineInterface, sessionId: string): Promise<string | undefined> {
  const h = await home($)
  const found = registries(h, await readIfExists($, `${h}/.claude/orch-instances.json`))
  if (found.error !== undefined) {
    debug($, `instances fallback to work: ${found.error}`)
  }
  for (const { instance, path } of found.list) {
    const text = await readIfExists($, path)
    const current = text === undefined ? '' : currentOrchestratorOf(text)
    if (current !== '' && sessionId.slice(0, 8) === current) {
      return instance
    }
  }
  return undefined
}

function currentOrchestratorOf(registry: string): string {
  const lines = registry.split('\n').map(l => l.trim()).filter(l => l !== '' && !l.startsWith('#'))
  return (lines.at(-1)?.split(/\s+/)[0] ?? '').slice(0, 8)
}

/** Reads the context %, toasts 50/60 once each; undefined for non-orchestrators. */
async function observeContext($: EngineInterface, sessionId: string): Promise<{ percent: number; instance: string } | undefined> {
  const instance = await orchestratorInstance($, sessionId)
  if (instance === undefined) {
    return undefined
  }
  const percent = contextPercent((await $.session.usage()).context)
  if (percent === undefined) {
    return undefined
  }
  const mark = afterReading(percent, await read($, watermark))
  const level = toastLevel(percent, mark)
  if (level !== undefined) {
    $.ui.toast(toastText(percent))
  }
  await update($, watermark, () => (level === undefined ? mark : withToasted(mark, level)))
  return { percent, instance }
}

async function handoverIsFresh($: EngineInterface, path: string, nowMs: number): Promise<boolean> {
  return (await $.fs.exists(path)) && isFresh((await $.fs.stat(path)).mtimeMs, nowMs)
}

/** The block reason for the orchestrator's context watermark, or undefined to let it end. */
async function watermarkStop($: EngineInterface, sessionId: string): Promise<string | undefined> {
  const seen = await observeContext($, sessionId)
  if (seen === undefined) {
    return undefined
  }
  const mark = await read($, watermark)
  const band = currentBand(seen.percent)
  if (band === undefined || mark.blocked.includes(band)) {
    return undefined
  }
  const now = await $.clock.now()
  const path = handoverPath(await home($), now, seen.instance)
  const plan = planStop({ percent: seen.percent, mark, handoverFresh: await handoverIsFresh($, path, now), path })
  if (plan.action === 'toast') {
    $.ui.toast(plan.text)
    await update($, watermark, previous => withToasted(previous ?? EMPTY_WATERMARK, plan.band))
    return undefined
  }
  if (plan.action === 'block') {
    $.ui.toast(`context ${seen.percent}%：已要求寫交接文件`)
    await update($, watermark, previous => withBlocked(previous ?? EMPTY_WATERMARK, plan.band))
    return plan.reason
  }
  return undefined
}

// ── status line：ctx%（orchestrator）＋ hwmon 待摘要 ────────

async function hwmonStatus($: EngineInterface): Promise<string | undefined> {
  const override = await $.env.get('CHILL_HWMON_STATE')
  const path = override !== undefined && override !== '' ? override : `${await home($)}/orchestrator/state/hwmon/state.json`
  const text = await readIfExists($, path)
  return text === undefined ? undefined : hwmonText(pendingOf(text))
}

async function refreshStatus($: EngineInterface): Promise<void> {
  const sessionId = await $.session.id()
  const ctx = await observeContext($, sessionId).catch((error: unknown) => {
    debug($, `ctx fail-open: ${reasonOf(error)}`)
    return undefined
  })
  const hwmon = await hwmonStatus($).catch((error: unknown) => {
    debug($, `hwmon fail-open: ${reasonOf(error)}`)
    return undefined
  })
  $.ui.status(statusLine(ctx === undefined ? undefined : statusText(ctx.percent), hwmon))
}

// ── Stop：askguard 先，沒擋才看 watermark；任何錯誤都放行 ────

async function guardStop($: EngineInterface, e: StopInput, below: StopResult): Promise<StopResult> {
  const verdict = await askguardVerdict($, e).catch((error: unknown): Verdict => ({ decision: 'allow', why: `fail-open：${reasonOf(error)}` }))
  debug($, `askguard ${verdict.decision}: ${verdict.why.slice(0, 200)}`)
  if (verdict.decision === 'block') {
    $.ui.toast('askguard：提問沒附決策 id，已要求先 add 再結束')
    return { ...below, block: verdict.why }
  }
  const reason = await watermarkStop($, String(e.session_id ?? '')).catch((error: unknown) => {
    debug($, `ctxguard fail-open: ${reasonOf(error)}`)
    return undefined
  })
  return reason === undefined ? below : { ...below, block: reason }
}

// ── /token-audit ───────────────────────────────────────────

async function runTokenAudit($: EngineInterface, args: string): Promise<string> {
  const parsed = auditArgs(args)
  if ('error' in parsed) {
    return `${parsed.error}\n${USAGE}`
  }
  const script = tokenAuditScript(await home($), await $.env.get('CHILL_TOKEN_AUDIT'))
  if (!(await $.fs.exists(script))) {
    return `找不到 ${script}（設 CHILL_TOKEN_AUDIT 指向 token_audit.py）。`
  }
  const ran = await $.process.run(['python3', script, ...parsed.argv], { timeoutMs: TOKEN_AUDIT_TIMEOUT_MS })
  const body = [ran.stdout.trimEnd(), ran.stderr.trim()].filter(t => t !== '').join('\n\n')
  return ran.exitCode === 0 ? body : `token_audit.py rc=${ran.exitCode}\n${body}`
}

export const register: Register = on => {
  // classic.Stop, not turn.complete: Stop's `block` re-prompts the model, as the
  // settings hooks' decision:block did. Any failure answers `below` unchanged.
  on('classic.Stop', async ($, e, next) => {
    const below = await next(e)
    if (e.stop_hook_active || below.block !== undefined) {
      return below
    }
    return guardStop($, e, below).catch((error: unknown) => {
      debug($, `Stop fail-open: ${reasonOf(error)}`)
      return below
    })
  })

  on('session.measure', async ($, e, next) => {
    if (e.changed.includes('context')) {
      await refreshStatus($).catch((error: unknown) => debug($, `status fail-open: ${reasonOf(error)}`))
    }
    return next(e)
  })

  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'token-audit',
      description: 'token 用量稽核（包 dispatch/token_audit.py）；--session <id> 看單一 session 的 context 來源',
      argumentHint: '[--days N] [--top N] | --session <id> [--whole]',
    })
    await refreshStatus($).catch((error: unknown) => debug($, `status fail-open: ${reasonOf(error)}`))
    return next(e)
  })

  on('command.run', { command: 'token-audit' }, async ($, e) => {
    const text = await runTokenAudit($, e.args).catch((error: unknown) => `token_audit 執行失敗：${reasonOf(error)}`)
    return { text }
  })
}
