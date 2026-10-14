// Reads hwmon's own state (hwmon stays in launchd; this only displays it).
// `digest` in state.json is what hwmon_digest.py buffered and has not sent yet:
// { <category>: { last_seen, pending: null | { count, first_at, last_at, … } } }.

export type DigestPending = { count: number; first_at: string; last_at: string }

/** Pending digest counts by category, ignoring anything malformed. */
export function pendingOf(stateText: string): Record<string, DigestPending> {
  let data: unknown
  try {
    data = JSON.parse(stateText)
  } catch {
    return {}
  }
  const digest = (data as { digest?: unknown } | null)?.digest
  if (digest === null || typeof digest !== 'object') {
    return {}
  }
  const out: Record<string, DigestPending> = {}
  for (const [category, entry] of Object.entries(digest as Record<string, unknown>)) {
    const pending = (entry as { pending?: unknown } | null)?.pending as Partial<DigestPending> | null | undefined
    if (pending && typeof pending.count === 'number' && pending.count > 0) {
      out[category] = { count: pending.count, first_at: String(pending.first_at ?? ''), last_at: String(pending.last_at ?? '') }
    }
  }
  return out
}

/** `hwmon 待摘要 sleep_wake×4 pressure×2`, or undefined when nothing is buffered. */
export function hwmonText(pending: Record<string, DigestPending>): string | undefined {
  const parts = Object.entries(pending).sort(([a], [b]) => a.localeCompare(b)).map(([cat, p]) => `${cat}×${p.count}`)
  return parts.length === 0 ? undefined : `hwmon 待摘要 ${parts.join(' ')}`
}

/** One status line from the orchestrator's ctx text and hwmon's pending digest. */
export function statusLine(ctx: string | undefined, hwmon: string | undefined): string | undefined {
  const parts = [ctx, hwmon].filter((p): p is string => p !== undefined && p !== '')
  return parts.length === 0 ? undefined : parts.join(' · ')
}
