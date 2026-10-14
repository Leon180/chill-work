// Pure half of the context watermark for the current orchestrator session.
// The figures come from $.session.usage().context (the status line's
// context_window: `tokens` = last response's input side, `window` = the
// model's context window); I/O and $ live in register.tsx.

import type { ChillGuardsWatermark } from '../types'

export const TOAST_LEVELS: readonly number[] = [50, 60]
export const BLOCK_BANDS: readonly number[] = [70, 75, 80, 85, 90, 95]
export const HANDOVER_FRESH_MS = 2 * 60 * 60 * 1000
export const EMPTY_WATERMARK: ChillGuardsWatermark = { toasted: [], blocked: [] }

export type ContextFigures = { tokens?: number; window: number; percent?: number }

export type StopPlan =
  | { action: 'none' }
  | { action: 'toast'; band: number; text: string }
  | { action: 'block'; band: number; reason: string }

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0

/** Whole % of the window in use: floor(tokens / window); the engine's `percent` when tokens are absent. */
export function contextPercent(context: ContextFigures | undefined): number | undefined {
  if (context === undefined) {
    return undefined
  }
  if (isCount(context.tokens) && isCount(context.window) && context.window > 0) {
    return Math.floor((context.tokens * 100) / context.window)
  }
  return isCount(context.percent) ? Math.floor(context.percent) : undefined
}

export const statusText = (percent: number): string => `ctx ${percent}%`

/** A compacted or cleared window (< 50%) starts the watermark over. */
export const afterReading = (percent: number, mark: ChillGuardsWatermark): ChillGuardsWatermark =>
  (percent < TOAST_LEVELS[0]! && (mark.toasted.length > 0 || mark.blocked.length > 0) ? EMPTY_WATERMARK : mark)

const highestAtOrBelow = (levels: readonly number[], percent: number): number | undefined =>
  levels.filter(level => level <= percent).at(-1)

/** The 50/60 level to toast now (below the first block band), or undefined when none is new. */
export function toastLevel(percent: number, mark: ChillGuardsWatermark): number | undefined {
  if (percent >= BLOCK_BANDS[0]!) {
    return undefined
  }
  const level = highestAtOrBelow(TOAST_LEVELS, percent)
  return level === undefined || mark.toasted.includes(level) ? undefined : level
}

/** Marks `level` and every lower toast level as toasted (a jump 45→65 toasts once). */
export const withToasted = (mark: ChillGuardsWatermark, level: number): ChillGuardsWatermark => ({
  ...mark,
  toasted: [...new Set([...mark.toasted, ...TOAST_LEVELS.filter(l => l <= level), level])].sort((a, b) => a - b),
})

export const withBlocked = (mark: ChillGuardsWatermark, band: number): ChillGuardsWatermark => ({
  ...mark,
  blocked: [...new Set([...mark.blocked, band])].sort((a, b) => a - b),
})

export const currentBand = (percent: number): number | undefined => highestAtOrBelow(BLOCK_BANDS, percent)

const pad = (n: number): string => String(n).padStart(2, '0')

/**
 * work: `<home>/orchestrator-HANDOVER-YYYY-MM-DD.md` (the existing convention);
 * any other instance: `<home>/orchestrator-HANDOVER-<instance>-YYYY-MM-DD.md`. Local date of `nowMs`.
 */
export function handoverPath(home: string, nowMs: number, instance = 'work'): string {
  const d = new Date(nowMs)
  const tag = instance === 'work' ? '' : `${instance}-`
  return `${home}/orchestrator-HANDOVER-${tag}${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}.md`
}

export const isFresh = (mtimeMs: number, nowMs: number): boolean => nowMs - mtimeMs <= HANDOVER_FRESH_MS

export const toastText = (percent: number): string => `context ${percent}%：該準備交接`

export function blockReason(percent: number, path: string): string {
  return `context watermark（chill-guards mod）：本 session（現任 orchestrator）context 已用 ${percent}%。`
    + `請現在寫好或更新交接文件 ${path}（進行中的派工、待決策 id、未完成事項、下一步），`
    + '寫完後在回覆裡告訴 Leon：context 將滿，請開一支接班 orchestrator session 讀這份交接文件接手。'
    + '本段（每 5 個百分點）只提醒這一次。'
}

export type StopInputs = { percent: number; mark: ChillGuardsWatermark; handoverFresh: boolean; path: string }

/** At Stop: block once per 5-point band ≥70, or only toast while today's handover is fresh. */
export function planStop(input: StopInputs): StopPlan {
  const band = currentBand(input.percent)
  if (band === undefined || input.mark.blocked.includes(band)) {
    return { action: 'none' }
  }
  if (input.handoverFresh) {
    return input.mark.toasted.includes(band)
      ? { action: 'none' }
      : { action: 'toast', band, text: `${toastText(input.percent)}（今天的交接文件 2 小時內更新過，不擋）` }
  }
  return { action: 'block', band, reason: blockReason(input.percent, input.path) }
}
