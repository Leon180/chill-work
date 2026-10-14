// Which registry files name an orchestrator: one per instance in
// ~/.claude/orch-instances.json, with the same defaults as dispatch/instances.py
// (work → ~/.claude/dispatch-orchestrators, <name> → …-<name>; work is always
// present). An unreadable or malformed file falls back to work alone, the
// reason returned so the caller can log it: a guard must never fail closed.

export type Registry = { instance: string; path: string }

const NAME = /^[a-z][a-z0-9-]{0,31}$/

export function defaultRegistry(home: string, name: string): string {
  return name === 'work' ? `${home}/.claude/dispatch-orchestrators` : `${home}/.claude/dispatch-orchestrators-${name}`
}

const expand = (home: string, path: string): string => (path.startsWith('~/') ? `${home}${path.slice(1)}` : path)

/** `text` undefined = the file does not exist (work alone, no error). */
export function registries(home: string, text: string | undefined): { list: Registry[]; error?: string } {
  const work: Registry = { instance: 'work', path: defaultRegistry(home, 'work') }
  if (text === undefined) {
    return { list: [work] }
  }
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch (error) {
    return { list: [work], error: `orch-instances.json 不是 JSON：${error instanceof Error ? error.message : String(error)}` }
  }
  const raw = (data as { instances?: unknown } | null)?.instances
  if (!Array.isArray(raw)) {
    return { list: [work], error: 'orch-instances.json 需要 {"instances": [...]}' }
  }
  const list: Registry[] = [work]
  for (const item of raw) {
    const name = (item as { name?: unknown } | null)?.name
    if (typeof name !== 'string' || !NAME.test(name) || list.some(r => r.instance === name)) {
      continue
    }
    const given = (item as { registry?: unknown }).registry
    list.push({ instance: name, path: typeof given === 'string' ? expand(home, given) : defaultRegistry(home, name) })
  }
  return { list }
}
