# 執行手冊：合併順序與第一個 release（release-1）

給 Leon 的指令稿。c6332309 **沒有動 live、沒有 push、沒有合併任何 PR**。設計見 DESIGN-release-deploy.md（§6–§8）與 DESIGN-instance-root.md。
證據等級：🟢 本機實測／🟡 讀碼或文件。

## 0. 現況（🟢 2026-10-15）

**PR 狀態**：Leon180/chill-work 的 PR 都開著，`gh` 現在用的是 work 帳號，要用 `GH_TOKEN=$(gh auth token --user Leon180)` 才查得到。

| PR | 分支 | CI |
|---|---|---|
| #3 | fix/ci-green（8833f7e） | **還是紅的**：run 38677700410 |
| #1 | fix/drain-keeps-repo | 紅（同樣兩個原因） |
| #2 | fix/panel-repo-pr-only | 紅（同樣兩個原因） |

#3 紅的兩個原因：
- `hwmon (macOS)`：runner 只有 3 核，`budget_ok()` 判定設定超賣，在硬體閘門之前就拒派。
- `Engine tests`：clickup_watch 的 test_mirror 要 commit，但 runner 沒有 git 身分。

兩個都已修在 **feat/phase1-sync 的 b9f767c**，只改測試。用空的 HOME 模擬 CI 跑過，通過。

**檔案重疊**（相對 main 1a20e98，git diff 唯讀算的）：

| 分支組合 | 重疊的檔 |
|---|---|
| #3 ∩ #1、#3 ∩ #2、#1 ∩ #2 | 只有 ci.yml |
| #1 ∩ phase1 | ci.yml、dispatch/capacity.py、dispatch/dispatch.sh |
| #3 ∩ phase1 | ci.yml、test_wake_stuck、event_bus.py、test_hwmon、test_orch_mail、test_panel_tell_pending |

#2 **沒有**疊在 #1 上，兩個是各自從 main 開的。

## 1. 合併順序：#3 → #1 → #2 → feat/phase1-sync → fix/hook-block-local-main

```bash
R=~/project/chill-work
export GH_TOKEN=$(gh auth token --user Leon180)      # 只在這個 shell 用個人帳號，不切換 gh 的預設帳號

# 1a. #3：把 CI 修正 cherry-pick 上去，等 CI 綠了再合
git -C $R fetch origin
git -C $R worktree add /tmp/ci-green origin/fix/ci-green -b fix/ci-green-local
git -C /tmp/ci-green cherry-pick b9f767c
git -C /tmp/ci-green push origin HEAD:fix/ci-green
gh pr checks 3 -R Leon180/chill-work --watch
gh pr merge 3 -R Leon180/chill-work --squash      # 或照你的習慣 --merge

# 1b. #1、#2：rebase 到新的 main（預期只有 ci.yml 衝突），CI 綠了再合
#    （同樣用 worktree 做，不動主 checkout 的分支——8790 現在跑的就是主 checkout）

# 1c. feat/phase1-sync：#1–#3 進 main 之後，告訴 c6332309。
#     它會把 main 合進 phase1、解衝突（預期在 capacity.py、dispatch.sh、ci.yml）、跑完兩套測試，再交給你 push＋開 PR。
#     它不能 push 這個分支（只能 push fix|feat/LeonLi/*），所以：
#       git -C $R push origin feat/phase1-sync
#       gh pr create -R Leon180/chill-work --base main --head feat/phase1-sync

# 1d. fix/hook-block-local-main（1cd59866，從 #2 開的）：#2 合了以後 rebase 到 main，再開 PR
```

**注意**：
- 主 checkout 不要換分支。8790 直接跑主 checkout（隔離稽核 #1），一換分支，live 的 personal 面板就跟著換。
- 所有合併都在 worktree 裡做。

## 2. 建 release-1（main 合完之後）

```bash
SHA=$(git -C $R rev-parse origin/main)
python3 $R/release/chill_release.py build $SHA --repo $R --version 0.3.0       # → ~/.chill-work/releases/0.3.0+<sha12>
REL=$(python3 $R/release/chill_release.py status --json | python3 -c "import json,sys;print(json.load(sys.stdin)['releases'][-1]['name'])")
python3 $R/release/chill_release.py verify $REL
```

## 3. 共用設定（shared/）

不是 symlink，是**複製**：release 唯讀，設定要放在外面。

```bash
mkdir -p ~/.chill-work/shared/{dispatch,orchestrator}
cp -p ~/.claude/skills/dispatch/config.json ~/.chill-work/shared/dispatch/config.json
cp -p ~/orchestrator/config.json ~/.chill-work/shared/orchestrator/config.json
```

**必加**：在 `~/.chill-work/shared/dispatch/config.json` 加 `"state": {"prefix": "commeet"}`。不加的話，狀態會分叉到 `~/.claude/chill-*`。自我測試的 T1 會抓這個。

hwmon 的本機門檻：live 的 `hwmon-config.json` 有本機改動，repo 那份只放預設值。整份當成覆寫放進 shared（深層合併；release-1 裡的 hwmon.py 才會讀，舊版會忽略它）：

```bash
cp -p ~/orchestrator/hwmon-config.json ~/.chill-work/shared/orchestrator/hwmon-config.local.json
```

release 裡的 `orchestrator/state` 是建置時產生的連結，指向 `~/.chill-work/shared/orchestrator/state`（linked dir）。
所以 hwmon 照舊寫 `~/orchestrator/state/hwmon`，chill-guards 的狀態列也照舊讀得到；5.2 會把現有的 state 複製過去。

`~/.chill-work/shared/release.json`（切換時重啟誰、自我測試看哪個 port）：

```json
{"restart": {"personal": ["com.leon.cat-panel.personal"], "work": ["com.leon.cat-panel.work", "com.leon.hwmon"]},
 "selftest": {"ports": {"personal": 8790, "work": 8787}}, "auto_ui": false, "keep": 5}
```

## 4. 零非預期差異

```bash
cat > ~/.chill-work/shared/scrub-map.json <<'EOF'
[["/Users/me", "/Users/lileon"]]
EOF
python3 $R/release/chill_release.py diff $REL --sub dispatch --against ~/.claude/skills/dispatch \
  --map ~/.chill-work/shared/scrub-map.json > /tmp/rel1-dispatch.diff
python3 $R/release/chill_release.py diff $REL --sub orchestrator --against ~/orchestrator \
  --map ~/.chill-work/shared/scrub-map.json > /tmp/rel1-orchestrator.diff
```

🟢 **預演**：用 feat/phase1-sync 的 b9f767c，建在暫存的 CHILL_HOME，對 live 唯讀比對。

| 子目錄 | 非預期差異 | 只在 release | 只在 live |
|---|---|---|---|
| dispatch | 160 段、34 檔 | 22 檔（新工具與測試） | 3 檔（HANDOFF、舊 plist、fixture） |
| orchestrator | 71 段、20 檔 | 12 檔（delivery、wake_queue 等新檔與測試） | 72 檔 |

orchestrator「只在 live」的 72 檔：
- 67 份單張票的 prompt，是資料，移到 `~/.chill-work/shared/orchestrator/prompts/`；
- 其餘是 HANDOFF、patch 檔與舊 plist。

**大部分差異是 repo 比 live 新**，但每一段都要審一次：

- 決定「這段 live 的改動已經在 repo 裡（或不要了）」，就把 key（`<路徑>#<12 碼>`）寫進 `~/.chill-work/shared/release-1-expected.txt`，一行一個，`#` 後面寫理由。
- 再跑一次 diff，加 `--expected` 那個檔。**非預期要是 0 才往下走。**
- 建議：派一支 worker 先做第一輪分類（repo 比較新、或 live 有、repo 沒有）。personal 的 bbe6aa8b 留下了部分的逐檔表（sync/live-20261015 的 39ff767），可以接著用。
- **「live 有、repo 沒有」的要先補進 repo，再重建 release**，不可以寫進 expected。

## 5. 切換（每一步都有自我測試、都可以單獨回退）

順序照 DESIGN-release-deploy §8 第 4 步。**personal 先**：

```bash
# 5.1 personal 面板 canary：current-personal → release-1
python3 $R/release/chill_release.py switch $REL --target personal --dry-run
python3 $R/release/chill_release.py switch $REL --target personal
# 然後把 8790 的 plist 改指 ~/.chill-work/current-personal/panel/panel.py，再 bootout／bootstrap 一次：
python3 ~/.chill-work/current/orchestrator/orch_instance.py plist personal --kind panel > /tmp/personal.plist
#   比對之後 cp 到 ~/Library/LaunchAgents/，再 bootout／bootstrap

# 5.2 第一次切換時，live 路徑改成連結（只做一次；舊目錄留在 legacy/，至少 2 週）
mkdir -p ~/.chill-work/legacy
mv ~/.claude/skills/dispatch ~/.chill-work/legacy/dispatch
ln -s ~/.chill-work/current/dispatch ~/.claude/skills/dispatch
for f in block-cd.sh block-dangerous-git.sh deliver-inbox.sh; do
  ln -sfn ~/.chill-work/current/hooks/$f ~/.claude/hooks/$f
done
launchctl bootout gui/$(id -u)/com.leon.hwmon              # 唯一的停機點：約 1 分鐘，這段時間派工會被拒
mkdir -p ~/.chill-work/shared/orchestrator && cp -Rp ~/orchestrator/state ~/.chill-work/shared/orchestrator/
mv ~/orchestrator ~/.chill-work/legacy/orchestrator
ln -s ~/.chill-work/current/orchestrator ~/orchestrator
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.leon.hwmon.plist

# 5.3 work：personal 穩定一天以上再切
python3 $R/release/chill_release.py switch $REL --target work
# 8787 改成 launchd 管理（orch_instance.py plist work --kind panel）。什麼時候重啟由你決定，PID 先跟你確認。

# 5.4 marketplace 改指 ~/.chill-work/current/mods，然後 /reload-plugins、/plugin 確認版本
```

**回退**：
- `chill_release.py rollback --target personal|work`：切回上一版。
- 第一次切換（5.2）的回退：把 `~/.chill-work/legacy/*` 移回原位，兩個 symlink 換回原本的實體，hwmon 再 bootout／bootstrap 一次。

## 6. 實例根目錄（跟 release 綁在一起，personal 先）

見 docs/RUNBOOK-instance-root.md。順序：release-1 在 personal 穩定之後，`instance_migrate.py personal --apply`。

## 7. 收尾

- `~/cat-cafe-panel` 改成唯讀歸檔（決策 37d70c8b0072 第 7 點）。
- 8799 試跑停掉。它跑的是 phase1 worktree，release 切完之後就不需要了。
- 一週後：`chill_release.py prune`，先不帶 `--apply` 看清單。
