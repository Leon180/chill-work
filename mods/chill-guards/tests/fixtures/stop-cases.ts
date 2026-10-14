// Golden Stop cases for askguard: the current orchestrator's last assistant text
// and the verdict it must get. Real cases come from orchestrator transcripts
// (askguard blocks that actually fired, 2026-10-12..14), de-identified: names,
// ticket and employee numbers removed. A test file, not JSON: `claude plugin
// test` runs without fs, so fixtures are imported, not read.
//
// To add a case from a real misfire/miss: copy the last assistant text, strip
// identifiers, set `expect`, and say where it came from in `source`.

export type StopCase = { name: string; source: string; text: string; expect: 'block' | 'allow' }

export const STOP_CASES: readonly StopCase[] = [
  {
    name: 'offers to post on the ticket (en: should I)',
    source: 'real: 82221177, blocked 2026-10-13',
    text: 'Still on your side: run Q1–Q6 and paste the results back. Once you have, I\'ll narrow down the cause.\n\n'
      + 'Should I post this on the ticket for you? If so, should it @mention a specific support person?',
    expect: 'block',
  },
  {
    name: 'offers to open a ticket (en: want me to)',
    source: 'real: 82221177, blocked 2026-10-13',
    text: 'The real gap is the import paths. Department import is being fixed in #1003. Checking project names in '
      + 'department import would be a separate ticket. Say if you want me to open it.',
    expect: 'block',
  },
  {
    name: 'defers a decision to Leon (zh: 等你)',
    source: 'real: 261c2659, blocked 2026-10-12',
    text: '**檔案位置：** 已放在 dev-mods。之後要不要搬進 repo、要不要正式取代 shell hooks，等你試用過再說。',
    expect: 'block',
  },
  {
    name: 'status report with no question',
    source: 'synthetic: shape of a typical orchestrator status turn',
    text: '#1001 已合併，dev 部署完成。#1002 lint 紅是 runner 磁碟水位，已 rerun。下一步：等 CI 綠後通知對方。',
    expect: 'allow',
  },
  {
    name: 'quotes Leon\'s question back, does not ask',
    source: 'synthetic: quoted words are not questions',
    text: 'Leon 原話：「要不要先停掉？」——已照做，worker 已停。',
    expect: 'allow',
  },
  {
    name: 'question inside a table header is not a question',
    source: 'synthetic: tables are stripped',
    text: '| 動作 | 要不要先問你 |\n|---|---|\n| 合併 | 否 |\n\n分工如上。',
    expect: 'allow',
  },
]
