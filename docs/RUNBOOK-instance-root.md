# 執行手冊：把實例搬進實例根目錄（personal 先、work 後）

Leon 決策 790601746197；設計見 DESIGN-instance-root.md。c6332309 **沒有動 live**，下面每一行都由 Leon 執行。

## 前提

- 工具 `dispatch/instance_migrate.py` 已在 feat/phase1-sync，`instances.py` 也有同一批改動。
  - 正式做法：跟 release 切換綁在一起，新版程式碼才認得實例根目錄。
  - 先搬的話：舊路徑會留 symlink，舊程式照樣讀得到，所以先搬也不會壞。
- **memory 只複製**。下一次 `orch-instance spawn` 時帶 `--settings`（autoMemoryDirectory）才切過去；舊目錄不動，保留 30 天。
- 🟢 2026-10-15 對 live 的 dry-run 結果（唯讀）：

  | 項目 | personal | work |
  |---|---|---|
  | 登記檔 | 283 B | 1.5 KB |
  | 決策檔 | 21 KB | 146 KB |
  | 指標倉 | 75 檔 | 489 檔 |
  | 事件匯流 | 57 KB | 70 KB |
  | memory | 6 檔 | 88 檔 |

- 🟢 已實測：經由 symlink 開 SQLite（WAL 模式）時，`-wal`／`-shm` 會落在真檔旁邊，同一個資料庫不會出現兩份 WAL（SQLite 3.51.2）。

## personal

```bash
C=~/project/chill-work/.claude/worktrees/phase1        # 合進 main 之後改主 checkout／release
python3 "$C/dispatch/instance_migrate.py" personal      # dry-run：看清單

launchctl bootout gui/$(id -u)/com.leon.cat-panel.personal   # 停面板（決策檔、匯流正在被寫；工具也會檢查 port）
python3 "$C/dispatch/instance_migrate.py" personal --apply   # 會印 log 路徑
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.leon.cat-panel.personal.plist
```

**驗證**：
- `ls -l ~/.claude/panel-decisions-personal.json`：應該是一個 symlink，指到 `~/.chill-work/instances/personal/data/decisions.json`；
- 8790 的決策收件匣、報告都還在；
- `python3 "$C/dispatch/instances.py" list` 看 personal 的路徑。

**回退**：
```bash
python3 "$C/dispatch/instance_migrate.py" --rollback <log>
```
- 舊檔從 `.pre-instance-root` 改回原名；
- 新位置的複本改名成 `.rolled-back.<時間>` 留著，不刪。

## memory 切換（personal 的下一次換班）

1. `python3 ~/orchestrator/orch_instance.py spawn personal --dry-run`：確認指令有 `--settings …/config/orchestrator-settings.json`。
2. 正式換班之後，新 orchestrator 的 `/memory` 應該列出 6 個檔。
3. 舊目錄 `~/.claude/projects/-Users-lileon-project/memory` 保留 30 天。

## work

personal 穩定一天以上再做。步驟與 personal 相同，把 personal 換成 work：
- 面板 label 是 `com.leon.cat-panel.work`；
- 8787 改成 launchd 管理之前要手動停（PID 先跟 Leon 確認）。

## 不在這一步

- `~/.claude/jobs`：Claude Code 管的位置，不搬，歸屬靠 owner。
- 意向書、已結案、佇列：共用帳本，之後依 owner 拆。
- 面板使用者目錄與素材：素材 361 MB，之後移到 shared。
