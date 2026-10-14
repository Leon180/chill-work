// Pure half of the askguard port (~/orchestrator/askguard.py). Same rule
// table, same stripping (code fences, inline code, quote/table rows, quoted
// text), same decision: the current orchestrator's last assistant text asks
// Leon something and no decision id that exists in the panel appears in the
// turn → block. I/O (registry file, panel list, transcript) is in register.

export type Rule = { label: string; pattern: RegExp }
export type TurnMessage = { role: 'user' | 'assistant'; text: string; toolResults?: readonly unknown[] }
export type Verdict = { decision: 'allow' | 'block'; why: string }

// Python's \b is Unicode-aware (CJK letters are word characters); JS's is
// ASCII-only. This spells Python's \b so mixed CJK/English text behaves alike.
const W = '[\\p{L}\\p{N}_]'
const PY_BOUNDARY = `(?:(?<=${W})(?!${W})|(?<!${W})(?=${W}))`

const rule = (label: string, source: string, ignoreCase = false): Rule => ({
  label,
  pattern: new RegExp(source.replaceAll('\\b', PY_BOUNDARY), ignoreCase ? 'iu' : 'u'),
})

export const RULES: readonly Rule[] = [
  rule('要嗎', '要嗎\\s*[？?]'),
  rule('要我…嗎', '要我[^。！!\\n]{0,40}?嗎'),
  rule('要不要', '要不要'),
  rule('你決定', '(你|您|Leon)\\s*(來)?決定'),
  rule('等你', '等(你|您|Leon)(的)?(回覆|決定|確認|裁示|答覆|回)?'),
  rule('哪一個', '哪一(個|種|條|支|項|案)'),
  rule('選哪', '選哪'),
  rule('可以嗎／好嗎', '(可以|好|行|OK|ok)嗎\\s*[？?]'),
  rule('是否要', '是否(要|需要|同意|可以)[^。\\n]{0,40}[？?]'),
  rule('請確認／請決定', '請(你|您)?(確認|決定|選擇|裁示|回覆|指示)'),
  rule('你覺得', '(你|您)(覺得|認為|傾向|偏好)[^。\\n]{0,40}[？?]'),
  rule('en: should I', '\\bshould\\s+I\\b', true),
  rule('en: want me to', '\\b(do\\s+you\\s+)?want\\s+me\\s+to\\b', true),
  rule('en: would you like', '\\bwould\\s+you\\s+(like|prefer)\\b', true),
  rule('en: which one', '\\bwhich\\s+(one|option|approach|of\\s+(these|the))\\b', true),
  rule('en: your call', '\\b(your\\s+call|up\\s+to\\s+you|let\\s+me\\s+know)\\b', true),
  rule('en: waiting for you', '\\bwaiting\\s+(for|on)\\s+(you|your)\\b', true),
  rule('en: shall I', '\\bshall\\s+I\\b', true),
]

const DECISION_ID = /(?<![0-9a-fA-F])[0-9a-f]{12}(?![0-9a-fA-F])/g
const FENCE = /```[\s\S]*?(?:```|$)/g
const INLINE_CODE = /`[^`\n]*`/g
const QUOTED = /「[^」]*」|『[^』]*』|“[^”]*”|"[^"\n]*"/g
const QUOTE_OR_TABLE_ROW = /^\s*[>|].*$/gm

export function stripNonProse(text: string): string {
  return text
    .replace(FENCE, ' ')
    .replace(INLINE_CODE, ' ')
    .replace(QUOTE_OR_TABLE_ROW, ' ')
    .replace(QUOTED, ' ')
}

export function findQuestions(text: string, rules: readonly Rule[] = RULES): string[] {
  const prose = stripNonProse(text)
  return rules.filter(r => r.pattern.test(prose)).map(r => r.label)
}

export function findIds(texts: readonly string[]): string[] {
  const seen: string[] = []
  for (const text of texts) {
    for (const match of text.matchAll(DECISION_ID)) {
      if (!seen.includes(match[0])) {
        seen.push(match[0])
      }
    }
  }
  return seen
}

/** First token (8 chars) of the registry's last non-comment line; '' when none. */
export function currentOrchestrator(registry: string): string {
  let current = ''
  for (const raw of registry.split('\n')) {
    const line = raw.trim()
    if (line !== '' && !line.startsWith('#')) {
      current = (line.split(/\s+/)[0] ?? '').slice(0, 8)
    }
  }
  return current
}

/**
 * A turn boundary: a user row with text of its own that is not a tool result.
 * The engine's rows carry no isMeta flag, so a row that opens with an engine
 * tag (`<system-reminder>`, `<task-notification>`, `<command-name>`) is read
 * as injected, not as Leon speaking.
 */
function isRealUser(message: TurnMessage): boolean {
  if (message.role !== 'user' || message.text.trim() === '') {
    return false
  }
  if ((message.toolResults?.length ?? 0) > 0) {
    return false
  }
  return !/^\s*<[a-z][a-z-]*>/.test(message.text)
}

/** The assistant texts after the last real user message, in order. */
export function turnTexts(messages: readonly TurnMessage[]): string[] {
  let start = 0
  messages.forEach((message, index) => {
    if (isRealUser(message)) {
      start = index + 1
    }
  })
  return messages
    .slice(start)
    .filter(m => m.role === 'assistant' && m.text.trim() !== '')
    .map(m => m.text)
}

export function blockReason(labels: readonly string[], missingIds: readonly string[]): string {
  const hint = missingIds.length > 0 ? `文中的 id ${missingIds.join(', ')} 不在決策收件匣裡（編的或打錯？）。` : ''
  return 'askguard（chill-guards mod）：這則回覆向 Leon 提問（命中：' + labels.join('、') + '），但本回合沒有附上'
    + '決策收件匣裡存在的決策 id。' + hint
    + '請先 `python3 ~/cat-cafe-panel/panel_decisions.py add …`，拿到回傳的 12 碼 id 後，'
    + '在回覆裡附上 id 再結束（規則見 memory decisions-in-orchestrator-window）。'
    + '若這則其實不是在問 Leon，改寫成陳述句即可。'
}

export type EvaluateInput = {
  sessionId: string
  texts: readonly string[]
  registry: string
  listIds: () => Promise<ReadonlySet<string>>
  rules?: readonly Rule[]
}

/** The decision for one turn end. listIds is called only when ids appear; it may reject. */
export async function evaluate(input: EvaluateInput): Promise<Verdict> {
  const orchestrator = currentOrchestrator(input.registry)
  if (orchestrator === '' || input.sessionId.slice(0, 8) !== orchestrator) {
    return { decision: 'allow', why: `非現任 orchestrator（session=${input.sessionId.slice(0, 8)} orch=${orchestrator || '無'}）` }
  }
  const last = input.texts.at(-1)
  if (last === undefined) {
    return { decision: 'allow', why: '本回合沒有 assistant 文字' }
  }
  const labels = findQuestions(last, input.rules)
  if (labels.length === 0) {
    return { decision: 'allow', why: '最後一則不是提問' }
  }
  const ids = findIds(input.texts)
  if (ids.length === 0) {
    return { decision: 'block', why: blockReason(labels, []) }
  }
  const known = await input.listIds()
  if (ids.some(id => known.has(id))) {
    return { decision: 'allow', why: '已附存在的決策 id' }
  }
  return { decision: 'block', why: blockReason(labels, ids) }
}
