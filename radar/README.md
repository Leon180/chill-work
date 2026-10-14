# radar — 外部技術雷達

<!-- version: 1.0.0（2026-10-07 自 live 同步；live 版建於 2026-10-05） -->

每週抓一手來源（`sources.json`：changelog、release notes、官方 engineering 文章、arXiv），
hash diff 出新內容（fail-closed：抓不到的來源狀態不前進），對照本機的「痛點」
（`painpoints.py` 讀撤回紀錄／缺口清單等），粗篩 → LLM 初篩 → 深入，產出候選提案與週報。

```bash
python3 radar.py --llm none --dry-run          # 只抓與比對，不呼叫模型、不寫狀態
python3 radar.py --llm file --judgments j.json # 用預先寫好的判讀（測試、試跑）
python3 radar.py --llm anthropic               # 正式（每週排程）
python3 test_radar.py                          # 全用 fixtures/，不連網
```

- 模型：排程預設 `--llm claude-cli`（`claude -p` headless，沿用 Claude Code 登入，**不需要金鑰**）。
  找 claude：`RADAR_CLAUDE_BIN` → PATH → `~/.local/bin/claude`。子行程會拿掉 `ANTHROPIC_API_KEY`（-p 模式有 key 會優先走 API 計費）。
  隔離：`--tools ""`、`--disallowedTools mcp__*`、`--strict-mcp-config`、`--setting-sources project,local`、`--max-turns 1`、
  `--no-session-persistence`，在空暫存目錄跑。不用 `--bare`（它不讀 OAuth 登入）。
- 切回 API：`RADAR_LLM=anthropic`，金鑰由 `RADAR_ENV_FILE`（預設 `~/.config/tech-radar/env`，600）提供，不進 repo。
- 排程：`install-radar.sh` 依 `com.leon.tech-radar.plist.template` 產 launchd plist（只寫檔，載入由人做）。
- 候選提案輸出到 `RADAR_PROPOSALS_DIR`（預設沿用安裝位置 `~/lab/orch-tools/…/proposals`）。
- 試跑產物（`trial/`、`out/`）屬執行紀錄，不進 repo。
