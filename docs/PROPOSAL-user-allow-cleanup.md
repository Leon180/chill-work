# 提案：user 層 allow 清理（dry-run，什麼都沒改）

> 2026-10-14・c6332309・Leon 決策 4e787f71fb29 第 4 題：「先寫獨立的 dry-run 清理提案，不改任何東西」。
> 依據：DESIGN-worker-task-model §6.4（審查 blocker：user 層 allow 會跨 scope 合併進每個 worker）。
> 候選清單（完整、可直接套用）：`live-patches/user-allow-cleanup-candidates.json`。分類腳本是唯讀的。

## TL;DR
- `~/.claude/settings.json` 有 **3,443 條 allow、0 條 deny、defaultMode=auto**（🟢 讀檔）。allow 在非 managed 層**會合併**進 worker 的 settings（permissions.md，審查 spot-check 🟢）——worker 樣板的 deny 擋得住一部分，擋不住的我列在下面。
- **真正危險、而且 worker 樣板的 deny 擋不住的有 7 條**（A 類）。其中兩條是今天的**實際缺口**：
  - `Bash(gh api *)`：worker 可以 `gh api -X PUT …/merge`、刪分支、改分支保護——**繞過**樣板的 `gh pr merge` deny。
  - `Bash(rtk curl *)`：rtk 包一層就**繞過**樣板的 `curl` deny。
- 2,698 條（B 類）是點過「always allow」留下的一次性規則（寫死路徑、分支名、引號參數），對 worker 大多無害但讓 allow 清單無法審查。
- **建議兩步**：(1) worker 樣板補 deny（只影響 worker，不動你的互動 session）；(2) user 層移除 A 類 7 條；B 類要不要清你決定（清了你的互動 session 會多一些權限提示）。

## 分類（🟢 唯讀掃描結果）
| 類 | 條數 | 說明 | 建議 |
|---|---|---|---|
| A1 gh api 寫入 | 2 | `Bash(gh api *)`、`gh api repos/…/branches/main/protection -X PUT …` | user 層移除；worker 樣板加 deny |
| A2 rtk curl | 1 | `Bash(rtk curl *)` | user 層移除；worker 樣板加 deny `Bash(rtk curl:*)`、`Bash(rtk wget:*)` |
| A3 推 main／刪遠端分支 | 2 | `Bash(git push origin main)`、一條 `… push origin --delete …` | user 層移除（git 守門 hook 也會擋，但規則本身不該在） |
| A4 一次性建 repo／開 PR／改保護 | 2 | `gh repo create singer …`、`rtk gh pr create …` | user 層移除 |
| B 一次性 | 2,698 | 含寫死的 `/Users/…` 路徑、分支名、引號參數；`git -C <某 worktree> push …` 這類 37 條推送大多在這裡 | 可選：整批移除（你的互動 session 會再被問一次，點 always allow 會再長回來） |
| C 保留 | 738 | 短、泛用（例 `Bash(git status:*)`、`Bash(go test:*)`、WebFetch 網域） | 不動 |

worker 樣板目前**已經**擋住的（審查時對照，🟢）：49／95 條高風險 allow 被樣板 deny 覆蓋（rm、curl、`git reset --hard`、`git clean`、`gh pr merge`、`gh run rerun`、ClickUp 寫入、改 ~/.claude 設定／hooks／skills）。擋不住的是上表 A 類，加上 `git push *` 系列——後者是**設計上允許**的（worker 要推自己的分支），由 git 守門 hook 擋 main／force／delete（5a1bdea 之後 worker 層 fail-closed）。

## 步驟 1：worker 樣板補 deny（建議先做；只影響 worker）
加到 `dispatch/worker-settings.template.json` 的 `permissions.deny`（我**還沒改**——要你點頭；改了之後下一個派出去的 worker 生效）：
```json
"Bash(gh api * -X *)", "Bash(gh api * --method *)", "Bash(gh api * -f *)", "Bash(gh api * -F *)",
"Bash(gh api * --field *)", "Bash(gh api * --raw-field *)", "Bash(gh api * --input *)",
"Bash(rtk curl:*)", "Bash(rtk wget:*)", "Bash(rtk gh pr merge:*)", "Bash(rtk gh run rerun:*)"
```
- 🟡 **要先驗證**：中間帶 `*` 的 pattern（`gh api * -X *`）在這版 Claude Code 是否照字面比對——permissions.md 有 `Bash(git push *)` 這種尾端萬用字元的例子，中間位置的我沒在文件裡讀到。可以放進 spike 一起試（哨兵：`gh api -X GET repos/…`）。不行的話退而 deny 整個 `Bash(gh api:*)`（worker 讀 PR 改用已允許的 `gh pr view`）。
- 🔴 rtk hook 改寫指令（`git status` → `rtk git status`）發生在權限比對**之前還是之後**，我沒查證；兩種寫法都 deny 最保險。

## 步驟 2：user 層移除 A 類 7 條（建議）
只移除 `user-allow-cleanup-candidates.json` 裡 A1–A4 的 7 條；先備份、原子替換。**我沒跑**，給你自己跑：
```
python3 - <<'PY'
import json, os, shutil, tempfile, time
p = os.path.expanduser("~/.claude/settings.json")
cand = json.load(open(os.path.expanduser("~/project/chill-work/live-patches/user-allow-cleanup-candidates.json")))
drop = {a for k, v in cand.items() if k.startswith("A") for a in v}
s = json.load(open(p))
before = len(s["permissions"]["allow"])
s["permissions"]["allow"] = [a for a in s["permissions"]["allow"] if a not in drop]
shutil.copy2(p, p + time.strftime(".bak-allow-cleanup-%Y%m%dT%H%M%S"))
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p)); os.write(fd, json.dumps(s, ensure_ascii=False, indent=2).encode()); os.close(fd)
os.replace(tmp, p)
print(f"allow {before} → {len(s['permissions']['allow'])}")
PY
```
（`live-patches/` 在 worktree 根目錄；路徑依你放的位置調整。）回退：用 `.bak-allow-cleanup-*` 蓋回。

## 步驟 3（可選）：B 類一次性規則
同一段腳本把 `k.startswith("A")` 改成 `k[0] in "AB"`。效果：allow 3,443 → 738。代價：你的互動 session 會對那些一次性指令再問一次。建議等步驟 1、2 跑一週再說。

## 不在這份提案裡的
- `defaultMode: auto`（你的互動 session 用；worker 以 `--permission-mode acceptEdits`＋樣板覆蓋）。
- managed settings 層（決策第 8 題：spike 之後再問）。
