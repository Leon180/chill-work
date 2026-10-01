#!/usr/bin/env python3
"""任務池：哪些單算我的、哪些不算。**決策只存本地，不寫回 ClickUp。**

Leon 定的第 1 階段處理順序：
  ① 無人認領 → 分成「給我」（放回池裡）或「與我無關」（移出池）
     移出時**不 assign 人**——那會改動別人的看板，而歸屬本來就未定。
     只在本地記住，下次盤點不再問。
  ② 指派給我的：先看 hotfix / bug
  ③ 指派給我的：看 feature
  ④ 沒有 ClickUp 單號的孤兒 GitHub

分類靠可觀察的訊號，判不出來就標 unknown 讓人決定——不猜。
"""
import json
import os
import re
import time

import config

POOL = os.path.expanduser("~/.claude/example-pool.json")

# 標題前綴是這個團隊實際在用的訊號（實測 2026-08-31）
# 只認 [BUG] 與 [CFxxx]。原本連 [117] 這種純數字也吃，但那是 Product Group
# 的需求編號不是 bug——實測 [117]／[148] 被誤判過。
_BUG = re.compile(r"^\s*\[BUG\]|\[CF\d+\]", re.I)
_BACKEND = re.compile(r"^\s*\[GO\]", re.I)
_FRONTEND = re.compile(r"^\s*\[FE\]", re.I)
_QA_TEST = re.compile(r"^\s*\[測\]", re.I)
_HOTFIX = re.compile(r"hotfix|緊急|urgent fix", re.I)
# 裝置訊號：手機／APP 的單明顯不是後端的（Leon 2026-08-31）。
# 兩個來源：標題標記，以及 ClickUp 的「裝置」自訂欄位
# （選項含 PC/Chrome、Mac/Chrome、iOS/APP、Android/APP、iPad/APP）。
# 平台標記沒有統一欄位——實測 Service type／WEB 這兩個自訂欄位只有零星幾張
# 有填，平台資訊主要靠標題慣例，而且慣例不一致：
#   [Android]-UI實作 ／ iOS_表單預設 wording ／ [Sentry][iOS][...] ／ [FE]差旅申請單
# 所以用寬鬆的標題比對（前後可接底線、連字號、方括號），並在自訂欄位有值時採用。
_MOBILE = re.compile(r"(?:^|[\[\]_\-\s])(iOS|Android|iPad|APP)(?:$|[\[\]_\-\s])", re.I)
_DEVICE_FIELDS = ("裝置", "Service type", "WEB", "Issue type")

# 這些 space 的單預設不是 RD 的工作（PM 規劃／設計／產品需求）
_NON_RD_SPACES = {"43697237": "PM Team", "60112329": "Design Team",
                  "66014205": "Product Group"}

# 前置範圍規則（Leon 2026-08-31）：
#   QA / RD 兩個 space → 看「指派給我」＋「無人認領」
#   其餘（PM／Design／Product Group）→ **只看指派給我的**
# 理由：PM 那邊的無人認領單多半是規劃中的工作，還沒輪到 RD，
# 撈進來只是噪音（實測 120 張無人認領裡有 52 張是 PM 的行政/規劃單）。
_SPACES = config.get("scope.spaces") or {}
_UNASSIGNED_OK_SPACES = {sid: cfg.get("name", sid) for sid, cfg in _SPACES.items()
                         if cfg.get("include_unassigned")}


RECENT_DAYS = config.get("scope.recent_days", 90)


def is_recent(date_updated_ms, now_ms=None):
    """時間窗過濾。更舊的單即使沒關閉也多半是遺留，不進池。"""
    if not date_updated_ms:
        return False
    now_ms = now_ms or time.time() * 1000
    return (now_ms - float(date_updated_ms)) / 86_400_000 <= RECENT_DAYS


def in_scope(space_id, assigned_to_me, unassigned):
    """這張單要不要進池子。回 (bool, 理由)。**不含時間窗**——用 is_recent 另外過濾。"""
    if assigned_to_me:
        return True, "指派給我"
    if unassigned and space_id in _UNASSIGNED_OK_SPACES:
        return True, f"無人認領（{_UNASSIGNED_OK_SPACES[space_id]}）"
    if unassigned:
        return False, "無人認領，但不在 QA/RD space——那邊只看指派給我的"
    return False, "指派給別人"

PHASE_UNASSIGNED = 1
PHASE_BUG = 2
PHASE_FEATURE = 3
PHASE_ORPHAN_GH = 4


# 四種歸屬：
#   mine     我的待辦
#   waiting  是我的單，但**球現在不在我手上**（等 PM 決策／等 QA 驗／等同事）
#            ——不出現在待辦，但也不當成無關的單忘掉；球回來時要能重新浮出
#   not_mine 與我無關，移出池
#   done     已完成
# 全部是本地判定，不改 ClickUp——這些單的平台狀態多半本來就是對的。
def load():
    try:
        with open(POOL) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    for key in ("mine", "waiting", "not_mine", "done"):
        data.setdefault(key, {})
    # GitHub issue 的生命週期可以獨立於 ClickUp 票——票結案了，issue 仍可
    # 各自往下走。這裡記住哪些 issue 已脫離原票獨立追蹤，避免板子又把它們
    # 連回一張已完成的票、讓那張票重新出現在待辦。
    data.setdefault("independent_issues", {})
    # Leon 裁決過的真實狀態。**只存本地**——ClickUp 的寫入延到最後一階段
    # 統一做，中間不逐筆寫平台。
    data.setdefault("resolved", {})
    return data


def save(data):
    try:
        with open(POOL, "w") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def decide(ticket, bucket, reason="", title="", waiting_on=None, platform_status=None):
    """記下歸屬決定。**只寫本地**——不動 ClickUp 的 assignee 或 status。

    bucket ∈ mine / waiting / not_mine / done（也吃舊的布林值）

    waiting 要記 waiting_on——球在誰手上。沒有這個欄位的話，等球回來時
    沒人知道當初在等什麼。
    """
    if isinstance(bucket, bool):
        bucket = "mine" if bucket else "not_mine"
    data = load()
    entry = {"at": time.strftime("%Y-%m-%d"), "at_ms": int(time.time() * 1000),
             "reason": reason, "title": title[:80]}
    if waiting_on:
        entry["waiting_on"] = waiting_on
    if platform_status is not None:
        # 記下裁決當下的平台狀態——狀態被改動就是「球回來了」的訊號之一
        entry["status_then"] = platform_status
    for key in ("mine", "waiting", "not_mine", "done"):
        data[key].pop(ticket, None)
    data[bucket][ticket] = entry
    save(data)
    return data


def detach_issues(ticket, issues, reason=""):
    """把 issue 從原票分離，之後獨立追蹤。"""
    data = load()
    for issue in issues:
        data["independent_issues"][str(issue)] = {
            "from_ticket": ticket, "at": time.strftime("%Y-%m-%d"), "reason": reason}
    save(data)
    return data


def is_detached(issue):
    return str(issue) in load().get("independent_issues", {})


def resolve(ticket, canonical, reason="", title="", platform_status=None):
    """記下 Leon 裁決的真實狀態。

    這是**人的判斷**，不是程式推的。有些證據程式拿不到——例如 ClickUp 的
    GitHub 整合會顯示部署狀態，但公開 API 沒有暴露（/integration、/github
    皆 404），只能由 Leon 告知。
    """
    data = load()
    data["resolved"][ticket] = {
        "state": canonical,
        "at": time.strftime("%Y-%m-%d"),
        "reason": reason,
        "title": title[:80],
        "platform_status_then": platform_status,   # 裁決當下平台的狀態
        "synced": False,                            # 尚未寫回平台
    }
    save(data)
    return data


def pending_sync():
    """已裁決但還沒寫回平台的。最後一階段才批次處理。"""
    data = load()
    return {t: v for t, v in data["resolved"].items() if not v.get("synced")}


def mark_synced(ticket):
    data = load()
    if ticket in data["resolved"]:
        data["resolved"][ticket]["synced"] = True
        save(data)


def status_of(ticket):
    data = load()
    for bucket in ("mine", "waiting", "not_mine", "done"):
        if ticket in data.get(bucket, {}):
            return bucket
    return "undecided"


def waiting_items():
    return load().get("waiting", {})


ME_NAME = "Leon Li"

# QA 驗證的寫法不只一種——實測至少有 in／on 兩種介系詞，環境名也可能是
# TEST／QATEST2／PROD。2026-08-31 因為只認 `in` 而漏掉 86ey7k1pt 的
# 「Verified PASS on PROD」，那張其實已經上線了。
QA_VERIFIED = re.compile(
    r"Verified\s*\[?PASS\]?\s*(?:in|on)\s*\[?(?P<env>[A-Za-z][\w]*)", re.I)


# RD 的單會被拉到 QA space 開一張 [測] 開頭的同名票——同一件事兩張票，
# RD 那張反映開發進度、QA 那張反映測試進度（Leon 2026-08-31）。
# 不配對的話會重複計算，而且會漏掉「QA 那張已上 prod 代表 RD 這張也上了」。
_QA_PREFIX = re.compile(r"^\s*\[測\]\s*")


def normalize_title(title):
    """去掉 [測] 前綴與空白，用來配對 RD 票與 QA 票。"""
    return re.sub(r"\s+", "", _QA_PREFIX.sub("", title or "")).lower()


# 一件事實際上有**兩張**票，不是三張（2026-08-31 實測）：
#   工作票  在 PM Team 或 RD Team space，狀態從 pm in progress 一路走到
#           rd reviewed——pm→rd→qa 是**狀態的流轉**，不是三張票
#   測試票  QA space 的 [測] 同名分身，追蹤測試進度
# 實測 15 條鏈：PM→QA 6 條、RD→QA 9 條、三段完整 0 條，且 PM 與 RD 之間
# 沒有 parent 連結。
#
# 所以階段要**看狀態不看 space**——PM Team space 裡的票可能早就走到
# rd reviewed 了（例如 86ey7k0th）。綁 space 會把它誤標成「還在 PM 階段」。
_PM_STATUSES = {"pm in progress", "pm in review", "pm completed",
                "designer in progress", "designer in review", "designer completed",
                "qa in design", "qa in review", "qa completed"}
_RD_STATUSES = {"ready for development", "rd in progress", "rd in review",
                "rd reviewed", "completed in dev env", "completeded in test env"}


def role_of(space_id=None, title="", status=None):
    """這張票在流程的哪一段。優先序：[測] 前綴 → 狀態 → space。"""
    if _QA_PREFIX.match(title or ""):
        return "QA"
    key = (status or "").strip().lower()
    if key in _RD_STATUSES:
        return "RD"
    if key in _PM_STATUSES:
        return "PM"
    if space_id == "60200315":
        return "QA"
    if space_id == "60112439":
        return "RD"
    return "?"


def explicit_links(ticket):
    """ClickUp 的 linked_tasks（平台上人工建立的關聯）。

    2026-08-31 實測 800 張：143 張有 linked_tasks，但其中 106 張只是**自己
    指自己**（ClickUp 的自我引用，是雜訊要濾掉），真正跨票關聯的有 67 張。

    這比標題配對更準——它連標題不同的承接關係都抓得到，例如
    86eyt97b8「[預算重構] 預計算切換前的未結項目收斂（承 86eygre8q）」
    連到 86eygre8q。標題配對抓不到這種。
    """
    own = ticket.get("id")
    return sorted({l.get("task_id") for l in (ticket.get("linked_tasks") or [])
                   if l.get("task_id") and l.get("task_id") != own})


def find_families(tickets):
    """把同一件事的 PM／RD／QA 票串起來。

    tickets: [{id, name, space_id, status, ...}]
    回 [{"title":…, "PM":[…], "RD":[…], "QA":[…]}]，只回有兩段以上的。
    只在標題正規化後**完全相同**才算——部分相符會把不同的單湊在一起。
    """
    # 先用平台的 linked_tasks 建立連通分量，再用標題配對補上沒連的。
    # 平台關聯優先——那是人工建立的，比字串比對可靠。
    by_id = {t.get("id"): t for t in tickets}
    parent = {tid: tid for tid in by_id}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for t in tickets:
        for other in explicit_links(t):
            if other in parent:
                union(t["id"], other)
    for t in tickets:                       # 標題相同的也併起來
        key = normalize_title(t.get("name"))
        twin = next((o for o in tickets
                     if o["id"] != t["id"] and normalize_title(o.get("name")) == key), None)
        if twin:
            union(t["id"], twin["id"])

    by_title = {}
    for t in tickets:
        by_title.setdefault(find(t["id"]), []).append(t)
    families = []
    for root, group in by_title.items():
        if len(group) < 2:
            continue
        family = {"title": normalize_title(group[0].get("name")),
                  "root": root, "PM": [], "RD": [], "QA": [], "?": []}
        for t in group:
            family[role_of(t.get("space_id"), t.get("name"),
                           t.get("status"))].append(t)
        filled = [k for k in ("PM", "RD", "QA") if family[k]]
        if len(filled) >= 2:
            family["stages"] = filled
            families.append(family)
    return families


def find_pairs(tickets):
    """向後相容：只回 RD↔QA 的配對。"""
    return [(r, q) for f in find_families(tickets)
            for r in f["RD"] for q in f["QA"]]


def family_verdict(family, canonical_of):
    """以**家族**為單位判定，而不是逐張。

    2026-08-31 踩到的問題：86exn0mx1 被單獨標完成，但它是五張家族的一員，
    其中 iOS／Android 兩張沒被處理。那次碰巧沒事（mobile 本來就排除），
    但家族裡若有別的後端單就會漏掉。

    canonical_of: 一個把 ticket dict 轉成 canonical 狀態的函式。
    回 {"verdict":…, "why":…, "members":[…]}，verdict ∈
      all_done      每張的 RD 端都結束了
      mixed         有的完成有的沒有——**這才是要人看的**
      in_progress   都還沒完成
    """
    members = []
    for role in ("PM", "RD", "QA", "?"):
        for ticket in family.get(role) or []:
            canonical = canonical_of(ticket)
            members.append({
                "id": ticket.get("id"), "role": role,
                "status": ticket.get("status"), "canonical": canonical,
                "title": (ticket.get("name") or "")[:50],
                "rd_done": rd_complete(canonical),
                "pool": status_of(ticket.get("id")),
            })
    rd_side = [m for m in members if m["role"] in ("RD", "PM", "?")]
    if not rd_side:
        return {"verdict": "in_progress", "why": "家族裡沒有開發端的票", "members": members}
    done = [m for m in rd_side if m["rd_done"]]
    if len(done) == len(rd_side):
        return {"verdict": "all_done",
                "why": f"開發端 {len(done)} 張全部到 rd reviewed 以上", "members": members}
    if done:
        pending = "、".join(f"{m['id']}[{m['status']}]" for m in rd_side if not m["rd_done"])
        return {"verdict": "mixed",
                "why": f"{len(done)}/{len(rd_side)} 完成，未完成：{pending}", "members": members}
    return {"verdict": "in_progress",
            "why": f"開發端 {len(rd_side)} 張都還沒到 rd reviewed", "members": members}


def rd_complete(canonical):
    """RD 端的完成判定（Leon 2026-08-31）：**rd reviewed 就代表 RD 結束**。

    再往後的 test／stg／prod 是 QA 與發版流程的事，會反映在 QA 那張 [測]
    分身票上。這解釋了為什麼 RD 票常常沒有 QA 驗證留言——驗證留在分身票。
    """
    import state as _st
    return _st.rank(canonical) >= _st.rank(_st.RD_REVIEWED)


def qa_verification(comments, me=None):
    """從留言找 QA 驗證。回最新的一筆（含環境），沒有回 None。"""
    me = me or ME_NAME
    best = None
    for comment in comments or []:
        matched = QA_VERIFIED.search(comment.get("comment_text") or "")
        if not matched:
            continue
        who = (comment.get("user") or {}).get("username")
        if who == me:          # 自己說驗過不算——要別人驗
            continue
        when = float(comment.get("date") or 0)
        if best is None or when > best["at"]:
            best = {"by": who, "env": matched.group("env").upper(), "at": when}
    return best


def ball_returned(ticket, comments, current_status):
    """球是不是回來了。回 (bool, 理由)。

    兩種訊號：
      1. 裁決之後有**別人**留言——不是我自己補充，是對方回應了
      2. 票的狀態被改動——例如 QA 改成 test failed，或 PM 決定了

    兩者都沒有就繼續等。判不出來時傾向「繼續等」——誤判成回來只會讓
    待辦多一筆雜訊，但漏判會讓單永遠沉在 waiting 裡，所以寧可寬鬆一點。
    """
    entry = load().get("waiting", {}).get(ticket)
    if not entry:
        return False, "不在 waiting 裡"
    since = entry.get("at_ms")
    reasons = []
    if since:
        for comment in comments or []:
            who = (comment.get("user") or {}).get("username")
            when = float(comment.get("date") or 0)
            if when > since and who != ME_NAME:
                reasons.append(f"{who} 在裁決後留言")
                break
    was = entry.get("status_then")
    if was and current_status and current_status != was:
        reasons.append(f"狀態從 {was} 改成 {current_status}")
    if reasons:
        return True, "；".join(reasons)
    return False, f"仍在等 {entry.get('waiting_on', '?')}"


def release_returned(ticket, reason=""):
    """球回來了→移回待辦。"""
    entry = load().get("waiting", {}).get(ticket) or {}
    return decide(ticket, "mine", f"球已回到我手上：{reason}", entry.get("title", ""))


# Leon 2026-08-31：**QA 驗證是比 GitHub 產物更強的完成訊號。**
# 有 Verified [PASS] 就視為完成，不必找得到 PR——實測有一批修正是不帶
# 單號合併的（15 張查無 GitHub 產物的單裡，11 張有 QA 驗證）。
def completion_signal(qa_verified, has_merged_pr):
    """回 (是否可視為完成, 依據)。"""
    if qa_verified:
        return True, f"QA 驗證（{qa_verified.get('by')} 在 {qa_verified.get('env')}）"
    if has_merged_pr:
        return False, "只有已合併的 PR——證明有進行，不證明完成"
    return False, "無完成訊號"


def device_of(title, custom_fields=None):
    """判斷裝置。回 mobile / desktop / unknown。自訂欄位優先於標題。"""
    for field in custom_fields or []:
        if field.get("name") not in _DEVICE_FIELDS:
            continue
        value = field.get("value")
        if value in (None, "", [], {}):
            continue
        options = {o.get("id"): (o.get("label") or o.get("name") or "") for o in
                   ((field.get("type_config") or {}).get("options") or [])}
        values = value if isinstance(value, list) else [value]
        labels = [str(options.get(v, v)) for v in values]
        if any(_MOBILE.search(label) for label in labels):
            return "mobile"
        if any("web" in label.lower() or "pc" in label.lower() for label in labels):
            return "desktop"
    return "mobile" if _MOBILE.search(title or "") else "unknown"


def kind_of(title, space_id=None, list_name="", custom_fields=None):
    """bug / feature / frontend / mobile / qa-test / pm-admin。判不出來回 unknown。"""
    title = title or ""
    if device_of(title, custom_fields) == "mobile":
        return "mobile"
    if _FRONTEND.search(title):
        return "frontend"
    if _QA_TEST.search(title):
        return "qa-test"
    if _BUG.search(title) or "bug" in (list_name or "").lower():
        return "bug"
    if _HOTFIX.search(title):
        return "hotfix"
    if _BACKEND.search(title):
        return "feature"
    if space_id in _NON_RD_SPACES:
        return "pm-admin"
    return "unknown"


def guess_mine(title, space_id=None, list_name="", canonical=None, custom_fields=None):
    """無人認領的單是不是我的——**只是建議，最終由 Leon 決定**。

    回 (guess, why)。guess ∈ likely-mine / likely-not / unknown
    """
    kind = kind_of(title, space_id, list_name, custom_fields)
    if kind in ("frontend", "pm-admin", "qa-test", "mobile"):
        return "likely-not", f"看起來是 {kind}"
    if kind in ("bug", "hotfix", "feature"):
        # RD 階段的狀態才算輪到後端
        if canonical in ("developing", "reviewing", "pending rd"):
            return "likely-mine", f"{kind}，且狀態在 RD 階段"
        return "unknown", f"{kind}，但狀態 {canonical} 不在 RD 階段"
    return "unknown", "訊號不足"


if __name__ == "__main__":
    data = load()
    print(f"已判定：我的 {len(data.get('mine') or {})} 張、"
          f"與我無關 {len(data.get('not_mine') or {})} 張")
