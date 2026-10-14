// /token-audit wraps dispatch's token_audit.py. Arguments are split on
// whitespace and handed over as argv (no shell); only flags token_audit knows
// pass, so the command cannot be turned into anything else.

export const TOKEN_AUDIT_TIMEOUT_MS = 5 * 60 * 1000
const FLAGS_WITH_VALUE = new Set(['--days', '--since', '--until', '--top', '--session'])
const FLAGS_BARE = new Set(['--no-log', '--whole', '--with-snapshots', '--verify'])
const VALUE = /^[0-9A-Za-z][0-9A-Za-z._:-]{0,63}$/

export function tokenAuditScript(home: string, override: string | undefined): string {
  return override !== undefined && override !== '' ? override : `${home}/.claude/skills/dispatch/token_audit.py`
}

/** argv after `python3 <script>`, or an error naming the first argument it refused. */
export function auditArgs(args: string): { argv: string[] } | { error: string } {
  const words = args.trim() === '' ? [] : args.trim().split(/\s+/)
  const argv: string[] = []
  for (let i = 0; i < words.length; i += 1) {
    const word = words[i]!
    if (FLAGS_BARE.has(word)) {
      argv.push(word)
      continue
    }
    const value = words[i + 1]
    if (!FLAGS_WITH_VALUE.has(word) || value === undefined || !VALUE.test(value)) {
      return { error: `不接受的參數：${word}${value !== undefined && FLAGS_WITH_VALUE.has(word) ? ` ${value}` : ''}` }
    }
    argv.push(word, value)
    i += 1
  }
  // 預設不寫 cost log：slash command 是隨手看，不該改動 token_audit 的歷史比較基準。
  return { argv: argv.includes('--no-log') || argv.includes('--session') ? argv : [...argv, '--no-log'] }
}

export const USAGE = '用法：/token-audit [--days N | --since D --until D] [--top N] | --session <id> [--whole] [--with-snapshots]'
