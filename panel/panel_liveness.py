#!/usr/bin/env python3
"""背景喚醒偵測：registry 說「沒動」、實際正在工作的那一群。

## 為什麼 registry 不能信

`dispatch.sh --wake`（以及面板的「喚醒」）走的是
`claude stop <id>` → `claude --resume <uuid> --print <訊息>`。
那個 resume 是**另一個前景行程**，daemon 的 registry 反映不到：
`state.json`、`claude agents`、agent view 全部停在 `stopped`，面板於是畫一隻睡著的貓。
2026-09-07 當場抓到：`c5b76a07` 顯示 💤，而它的 transcript 0.0 分鐘前還在寫、
resume 行程已經跑了 53 分鐘。**面板對畫面上最忙的那一隻說了謊。**

## 兩個活體訊號（任一成立就算）

1. **行程表**：`ps` 裡有 `claude … --resume <uuid>`。這是主訊號——長的工具呼叫
   （跑五分鐘的測試）期間 transcript 不會動，但行程一直在。
2. **transcript 在 registry 安靜之後又被寫過**：`~/.claude/projects/*/<uuid>.jsonl`
   的 mtime 在 `FRESH_S` 秒內，**而且**比 `state.json` 的 `updatedAt` 晚 `QUIET_MARGIN_S` 以上。

   第二個條件是刻意加的。只看「最近有寫」會把**剛交件的那一隻**誤判成在工作：
   它結束前最後幾秒一定寫過 transcript，於是交件後的一兩分鐘內會被畫成「背景喚醒」，
   而那一群正是等人看的。registry 在交件那一刻會更新 `updatedAt`；
   `--resume --print` 期間不會——所以「transcript 比 registry 新很多」才是謊言的形狀。

   transcript 用 glob 找而不是用 `linkScanPath`：`dispatch.sh --wake` 先 `cd` 到
   dispatch skill 目錄才 resume，resume 寫進哪個 `<cwd-key>` 目錄沒有實測過（🔴），
   所以兩邊都看，取最新的那一份。

## 成本

面板每 3 秒輪詢一次。`ps` 掃全機、glob 掃 `~/.claude/projects/*`，
所以兩者都**快取 `TTL_S` 秒**，代價是狀態最多晚 `TTL_S` 秒反映。
`resume_running()` 例外：它給寫入動作用（喚醒前的守門），那裡要的是現在的值，不是快取。

**唯讀。** 這支檔案不寫任何東西。
"""
import datetime
import os
import re
import subprocess
import threading
import time

PROJECTS_DIR = os.path.expanduser(os.environ.get("PANEL_PROJECTS_DIR") or "~/.claude/projects")
# 90 秒：與「全部復原」預覽的「顯示不實」同一條線（panel_restore.DISPLAY_FRESH_S），
# 板子上的 ⏰ 與預覽的分類才不會對同一支講兩種話。2026-09-11 起 --wake 改走 --bg --resume、
# 會登記回 agents，⏰ 只剩舊式 --resume --print 的相容用途，所以只收窄、不擴大。
FRESH_S = float(os.environ.get("PANEL_WAKE_FRESH_S") or 90)
QUIET_MARGIN_S = float(os.environ.get("PANEL_WAKE_MARGIN_S") or 30)
TTL_S = float(os.environ.get("PANEL_WAKE_TTL_S") or 10)

# uuid 會被拼進 glob。**不驗就等於讓 state.json 的內容決定要掃哪些路徑**
# （`*`、`[`、`..` 都是 glob／路徑的特殊字元）。
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_lock = threading.Lock()
_ps_cache = {"at": 0.0, "targets": frozenset(), "error": ""}
# 整個 projects 目錄的 {uuid: 最新 mtime} 索引，掃一次、快取 TTL_S 秒。
# 以前是每個 uuid 各 glob 一次 `projects/*/<uuid>.jsonl`（~430 個 session × ~340 個專案目錄 ≈ 14.7 萬次 lstat），
# 而且逐筆快取在超過 256 筆時整個清空——板子 400+ 支時永遠打不中。
_mtime_index = {"at": 0.0, "map": {}}


def resume_targets(ps_text):
    """從 `ps -Ao args=` 的輸出撈出每一行**第一個** `--resume` 後面的值。純函式。

    只取第一個：`--print` 的訊息內容也會被 ps 攤平成空白分隔的字，
    訊息裡若提到另一支的 `--resume <uuid>`，取第一個才不會把它當成旗標。
    """
    out = set()
    for line in ps_text.splitlines():
        if "claude" not in line or "--resume" not in line:
            continue
        toks = line.split()
        for i, tok in enumerate(toks):
            if tok == "--resume" and i + 1 < len(toks):
                out.add(toks[i + 1])
                break
            if tok.startswith("--resume="):
                out.add(tok.split("=", 1)[1])
                break
    return frozenset(out)


def _read_ps():
    """回 (targets, error)。ps 失敗要講出來，不能讀成「沒有人在喚醒」。"""
    try:
        r = subprocess.run(["ps", "-Ao", "args="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return frozenset(), f"ps 執行失敗：{exc}"
    if r.returncode != 0:
        return frozenset(), f"ps rc={r.returncode}：{r.stderr.strip()[:200]}"
    return resume_targets(r.stdout), ""


def read_resume_targets():
    """**不走快取**的一次行程表掃描。回 (targets, 錯誤訊息)。給「全部復原」的預覽用。"""
    return _read_ps()


def _targets_cached(now):
    with _lock:
        if now - _ps_cache["at"] < TTL_S:
            return _ps_cache["targets"], _ps_cache["error"]
    targets, error = _read_ps()
    with _lock:
        _ps_cache.update(at=now, targets=targets, error=error)
    return targets, error


def _scan_transcripts():
    """一次掃完 `<cwd-key>/<uuid>.jsonl`：{uuid: 最新 mtime}。目錄讀不到就略過（不丟）。"""
    newest = {}
    try:
        projects = list(os.scandir(PROJECTS_DIR))
    except OSError:
        return newest
    for project in projects:
        try:
            entries = list(os.scandir(project.path))
        except OSError:
            continue
        for entry in entries:
            if not entry.name.endswith(".jsonl"):
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            key = entry.name[:-len(".jsonl")]
            if mtime > newest.get(key, 0.0):
                newest[key] = mtime
    return newest


def _transcript_mtime(uuid, now):
    """所有 `<cwd-key>/<uuid>.jsonl` 裡最新的 mtime；找不到回 None。整張索引快取 TTL_S 秒。"""
    with _lock:
        if now - _mtime_index["at"] < TTL_S:
            return _mtime_index["map"].get(uuid)
    index = _scan_transcripts()
    with _lock:
        _mtime_index.update(at=now, map=index)
    return index.get(uuid)


def _epoch(iso):
    if not iso:
        return None
    try:
        return datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _targeted(jid, uuid, targets):
    """uuid 完全相符為主；state.json 缺 sessionId 時退回「前 8 碼＝job id」
    （job id 就是 sessionId 的前 8 碼，2026-09-11 以本 session `ddc411c5` 實測）。"""
    if uuid:
        return uuid in targets or jid in targets
    return any(t[:8] == jid for t in targets)


def judge(jid, uuid, updated_at, targets, mtime, now):
    """單一 session 的判定。純函式（給測試用）：回 None 或 {"via", "age_s", "why"}。"""
    if _targeted(jid, uuid, targets):
        return {"via": "ps", "age_s": None,
                "why": "行程表裡有 claude --resume 在跑這一支"}
    if mtime is None:
        return None
    age = now - mtime
    if age > FRESH_S:
        return None
    quiet_since = _epoch(updated_at)
    if quiet_since is not None and mtime - quiet_since < QUIET_MARGIN_S:
        return None          # 這次寫入 registry 自己解釋得了（例如剛交件）
    return {"via": "transcript", "age_s": round(age),
            "why": f"transcript {round(age)} 秒前還在寫，registry 在那之前就沒再更新"}


def probe(sessions, now=None):
    """sessions：[(jid, uuid, updatedAt), …]。回 ({jid: 判定}, ps 的錯誤訊息)。"""
    now = time.time() if now is None else now
    targets, error = _targets_cached(now)
    out = {}
    for jid, uuid, updated_at in sessions:
        uuid = uuid if (uuid and _UUID_RE.match(uuid)) else ""
        mtime = _transcript_mtime(uuid, now) if uuid else None
        hit = judge(jid, uuid, updated_at, targets, mtime, now)
        if hit:
            out[jid] = hit
    return out, error


def resume_running(jid, uuid):
    """**不走快取**的行程表檢查，給寫入動作前的守門用。回 (是否在跑, ps 錯誤訊息)。"""
    targets, error = _read_ps()
    return _targeted(jid, uuid, targets), error
