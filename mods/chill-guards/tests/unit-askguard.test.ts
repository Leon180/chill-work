// Unit: askguard's pure rules (detection + evaluate), no `$`. Ports
// ~/orchestrator/test_askguard.py. Golden cases from real transcripts run here
// too (fixtures/stop-cases.ts); the engine path is in engine-askguard.test.ts.

import { describe, expect, test } from 'claude-code/testing'
import { evaluate, findQuestions, turnTexts, type TurnMessage } from '../hooks/askguard'
import { STOP_CASES } from './fixtures/stop-cases'

const ORCH = '261c2659'
const ORCH_SID = `${ORCH}-2a4f-48ca-9d78-f94b8555ab0b`
const WORKER_SID = '5cc14e87-0000-0000-0000-000000000000'
const REGISTRY = `# 註解\n# 355af22c  # 前任\n8e45a158  # 舊\n${ORCH}  # 現任\n`
const KNOWN = 'ff057160803f'

const user = (text: string): TurnMessage => ({ role: 'user', text })
const toolResult = (): TurnMessage => ({ role: 'user', text: '', toolResults: [{ text: 'x' }] })
const say = (text: string): TurnMessage => ({ role: 'assistant', text })
const toolUse = (): TurnMessage => ({ role: 'assistant', text: '' })
const knownIds = async (): Promise<ReadonlySet<string>> => new Set([KNOWN])

async function decide(entries: TurnMessage[], sessionId = ORCH_SID, listIds = knownIds): Promise<string> {
  const verdict = await evaluate({ sessionId, texts: turnTexts(entries), registry: REGISTRY, listIds })
  return verdict.decision
}

describe('question detection', () => {
  test('positive zh', () => {
    for (const text of ['PR 已綠，要我合併嗎？', '這兩個方案要不要先做 A', '你決定就好', '等你回覆再動',
      'A 或 B，選哪個？', '這樣可以嗎？', '哪一個比較好', '要嗎？']) {
      expect({ text, hit: findQuestions(text).length > 0 }).toEqual({ text, hit: true })
    }
  })
  test('positive en', () => {
    for (const text of ['Should I merge it?', 'Do you want me to rerun CI?', 'Which option do you prefer?',
      'Let me know.', 'Waiting for your answer.']) {
      expect({ text, hit: findQuestions(text).length > 0 }).toEqual({ text, hit: true })
    }
  })
  test('statements are not questions', () => {
    for (const text of ['PR #8077 已合併，CI 全綠。', '已派工給 5cc14e87，預計一小時。', '我已經 rebase 完成。']) {
      expect({ text, labels: findQuestions(text) }).toEqual({ text, labels: [] })
    }
  })
  test('quoted user words ignored', () => {
    expect(findQuestions('Leon 原話：「要不要先停掉？」已照做。')).toEqual([])
    expect(findQuestions('> 要我合併嗎？\n\n已合併。')).toEqual([])
  })
  test('table rows ignored', () => {
    expect(findQuestions('| 動作 | 要不要先問你 |\n|---|---|\n| 合併 | 否 |\n\n分工如上。')).toEqual([])
  })
  test('code ignored', () => {
    expect(findQuestions('改了 prompt：\n```\n要我合併嗎？ should I?\n```\n已提交。另見 `你決定` 字串。')).toEqual([])
  })
  test('word boundary follows Python: CJK letters count as word characters', () => {
    expect(findQuestions('好的should I')).toEqual([])
    expect(findQuestions('好的 should I')).toEqual(['en: should I'])
  })
})

describe('evaluate', () => {
  test('blocks a question without id', async () => {
    expect(await decide([user('進度？'), toolUse(), toolResult(), say('要我合併 #8077 嗎？')])).toBe('block')
  })
  test('allows a statement', async () => {
    expect(await decide([user('進度？'), say('#8077 已合併。')])).toBe('allow')
  })
  test('allows an existing id in the same message', async () => {
    expect(await decide([user('x'), say(`已開決策 ${KNOWN}：要我合併嗎？`)])).toBe('allow')
  })
  test('allows an existing id earlier in the turn', async () => {
    expect(await decide([user('x'), say(`開好決策 \`${KNOWN}\`。`), toolUse(), toolResult(), say('要我先合併嗎？')])).toBe('allow')
  })
  test('an id from the previous turn does not count', async () => {
    expect(await decide([user('x'), say(`決策 ${KNOWN}`), user('好'), say('要我合併嗎？')])).toBe('block')
  })
  test('an unknown id still blocks and is named', async () => {
    const verdict = await evaluate({
      sessionId: ORCH_SID, texts: turnTexts([user('x'), say('決策 0123456789ab：要我合併嗎？')]), registry: REGISTRY, listIds: knownIds,
    })
    expect(verdict.decision).toBe('block')
    expect(verdict.why).toContain('0123456789ab')
  })
  test('only the last message is checked for a question', async () => {
    expect(await decide([user('x'), say('要我合併嗎？'), toolUse(), toolResult(), say('算了，我直接合併了。')])).toBe('allow')
  })
  test('a non-orchestrator session is allowed', async () => {
    expect(await decide([user('x'), say('要我合併嗎？')], WORKER_SID)).toBe('allow')
  })
  test('commented or former orchestrators are allowed', async () => {
    expect(await decide([user('x'), say('要我合併嗎？')], '355af22c-0000')).toBe('allow')
    expect(await decide([user('x'), say('要我合併嗎？')], '8e45a158-0000')).toBe('allow')
  })
  test('an injected engine row is not a turn boundary', async () => {
    expect(await decide([user('x'), say(`決策 ${KNOWN}`), user('<system-reminder>x</system-reminder>'), say('要我合併嗎？')])).toBe('allow')
  })
  test('the panel is not asked when no id appears', async () => {
    const boom = async (): Promise<ReadonlySet<string>> => {
      throw new Error('沒有 id 不該查面板')
    }
    expect(await decide([user('x'), say('要我合併嗎？')], ORCH_SID, boom)).toBe('block')
  })
})

describe('golden: real Stop texts', () => {
  test('every case gets its expected verdict', async () => {
    for (const c of STOP_CASES) {
      expect({ name: c.name, got: await decide([user('x'), say(c.text)]) }).toEqual({ name: c.name, got: c.expect })
    }
  })
  test('the golden set is balanced (both verdicts present)', () => {
    expect(STOP_CASES.some(c => c.expect === 'block')).toBe(true)
    expect(STOP_CASES.some(c => c.expect === 'allow')).toBe(true)
  })
})
