#!/usr/bin/env python3
"""產生「回寫 replica」的草稿。**只產草稿，絕不自動寫入。**

方向永遠 master → replica。三類草稿：
  1. replica 落後（CF1009 型）→ 改狀態 + 留言說明依據
  2. 該交接未交接（ClickUp 規格已談完但無對應 issue）→ 代擬 issue
  3. 盲區（feature flag / 非程式解法）→ 只提問，不宣告狀態

冪等：留言內嵌 `<!-- dispatch-sync:<key>:<state>:<evidence-hash> -->`。
同一份證據不重複留言；證據變了才產新留言。

`build_drafts()` 是唯讀的。寫入只有 `apply()`，且必須由呼叫端在取得
Leon 逐項核可後才呼叫——它不會自己被觸發。
"""
import hashlib
import json
import re
import subprocess
import urllib.error
import urllib.request

import clickup
import config
import state as state_mod

MARKER = re.compile(r"<!--\s*dispatch-sync:(?P<key>[^:]+):(?P<state>[^:]+):(?P<hash>\w+)\s*-->")
REPO = config.REPO


def _evidence_hash(item):
    """證據指紋。證據變了就該重新留言，沒變就不要吵。"""
    blob = json.dumps({
        "observed": item.get("observed"),
        "claim": item.get("clickup_claim"),
        "branches": sorted(item.get("branches") or []),
        "envs": sorted(item.get("deployed_envs") or []),
        "verdict": (item.get("p0_assessment") or {}).get("verdict"),
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


def existing_markers(ticket):
    """該單既有留言裡的 dispatch-sync 標記。取不到就回 None（不是空集合）
    ——區分「查過沒有」與「查不到」，後者不該被當成可以留言。"""
    token = clickup._token()
    if not token:
        return None
    request = urllib.request.Request(
        f"{clickup.API}/task/{ticket}/comment", headers={"Authorization": token})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, TimeoutError):
        return None
    found = set()
    for comment in data.get("comments") or []:
        for matched in MARKER.finditer(comment.get("comment_text") or ""):
            found.add(matched.group("hash"))
    return found


def _render_replica_behind(item, ticket_info):
    checks = (item.get("p0_assessment") or {}).get("checks") or []
    lines = [
        "**狀態與程式碼不符**", "",
        f"ClickUp 標記為「{ticket_info.get('status')}」，但依據下列檢查，"
        f"這個修正的程式碼並不在 `main` 上。", "",
        "檢查結果（四項皆不依賴命名，避免因換個寫法就誤判）：",
    ]
    for check in checks:
        detail = check["detail"]
        if isinstance(detail, list):
            detail = f"{len(detail)} 筆（脈絡，不參與判定）"
        lines.append(f"- **{check['name']}**：`{check['verdict']}` — {detail}")
        for match in (check.get("matches") or [])[:3]:
            lines.append(f"    - {match[:150]}")
    lines += ["", f"分支：{', '.join(f'`{b}`' for b in item['branches'])}"]
    for pr in item.get("prs") or []:
        lines.append(f"PR #{pr['number']}：{pr['state']}"
                     + ("（未合併）" if pr["state"] != "MERGED" else ""))
    proposed = state_mod.to_clickup(item["observed"],
                                    list_id=ticket_info.get("list_id"),
                                    space_id=ticket_info.get("space_id"))
    if proposed:
        lines += ["", f"**建議狀態**：`{proposed}`（依證據推得，請確認是否符合實際情況）"]
    verdict = (item.get("p0_assessment") or {}).get("verdict")
    if verdict != "p0":
        lines += ["", "⚠️ 四項檢查未全數指向「行為不存在」，**這則是待確認而非結論**"
                      "——可能有人用不同命名實作、修在別處，或用設定／資料解掉。"]
    return "\n".join(lines), proposed


def build_drafts(board_data, ticket_info_by_id):
    """唯讀。回傳待核可的草稿清單，每筆標明是否已存在（冪等）。"""
    drafts = []
    for item in board_data.get("items") or []:
        ticket = item.get("ticket")
        if not ticket or item.get("divergence") != state_mod.AHEAD:
            continue
        info = ticket_info_by_id.get(ticket) or {}
        body, proposed = _render_replica_behind(item, info)
        digest = _evidence_hash(item)
        seen = existing_markers(ticket)
        body_with_marker = (f"{body}\n\n<!-- dispatch-sync:{ticket}:"
                            f"{item['observed']}:{digest} -->")
        drafts.append({
            "kind": "replica_behind",
            "target": {"platform": "clickup", "ticket": ticket, "url": info.get("url")},
            "title": info.get("name"),
            "current_status": info.get("status"),
            "proposed_status": proposed,
            "severity": "P0" if (item.get("p0_assessment") or {}).get("verdict") == "p0"
                        else "需人工確認",
            "comment": body_with_marker,
            "evidence_hash": digest,
            # None = 查不到既有留言，不能當作「可以留言」
            "already_posted": (digest in seen) if seen is not None else None,
        })
    return drafts


# 「該交接」的語意是「規格談完、該讓 RD 開工了，但還沒開 issue」。
# 已經 ready on * 的單早就過了那個點，替它們開 issue 是荒謬的。
_HANDOFF_CLAIMS = (state_mod.PENDING_RD, state_mod.DEVELOPING)


def handoff_drafts(board_data, ticket_info_by_id):
    """該交接未交接：ClickUp 說該開工了但查無對應 issue。"""
    drafts = []
    for item in board_data.get("items") or []:
        ticket = item.get("ticket")
        if not ticket or item.get("issues"):
            continue
        if item.get("clickup_claim") not in _HANDOFF_CLAIMS:
            continue
        info = ticket_info_by_id.get(ticket) or {}
        drafts.append({
            "kind": "handoff",
            "target": {"platform": "github", "repo": config.get("repo.slug")},
            "ticket": ticket,
            "title": f"{info.get('name') or ticket} [CU-{ticket}]",
            "body": "\n".join([
                f"對應 ClickUp：{info.get('url') or ticket}（狀態 `{info.get('status')}`）", "",
                "## 背景", "（待補：從 ClickUp 討論摘出根因與已定案的規則）", "",
                "## 驗收條件", "（待補：可機械驗證的條件，不要寫「應該正常」）", "",
                f"分支：{', '.join(f'`{b}`' for b in item.get('branches') or []) or '（尚無）'}",
            ]),
            "note": "開了 issue 之後事實來源即從 ClickUp 移交 GitHub",
        })
    return drafts


# 兩個所有平台都查不到的盲區。這類只提問，不宣告狀態——
# 讓自動化去猜「是不是旗標沒開」只會製造錯誤結論。
_BLIND_SPOT_QUESTION = """**需要你確認一件程式面查不到的事**

這張單的程式碼已經在 `main` 上{deployed}，但下列兩種情況從 git 與 GitHub 都看不出來：

1. **feature flag** —— 功能可能藏在沒開的 `config.Settings.Feature` 旗標後（那是部署期設定）
2. **非程式解法** —— 若這張單其實是靠改設定或補資料解掉的，程式面不會留下痕跡

麻煩確認實際是否已對客戶生效，再決定狀態。

{marker}"""


def blindspot_drafts(board_data, ticket_info_by_id):
    """程式已落地但無法證明「對使用者生效」的單，只提問。"""
    drafts = []
    for item in board_data.get("items") or []:
        ticket = item.get("ticket")
        if not ticket or item.get("divergence") != state_mod.NONE:
            continue
        if state_mod.rank(item.get("observed")) < state_mod.rank(state_mod.READY_TEST):
            continue
        info = ticket_info_by_id.get(ticket) or {}
        digest = _evidence_hash(item)
        envs = item.get("deployed_envs") or []
        drafts.append({
            "kind": "blind_spot",
            "target": {"platform": "clickup", "ticket": ticket, "url": info.get("url")},
            "title": info.get("name"),
            "severity": "提問",
            "proposed_status": None,          # 刻意不提議狀態
            "comment": _BLIND_SPOT_QUESTION.format(
                deployed=f"、且已部署到 {'/'.join(envs)}" if envs else "",
                marker=f"<!-- dispatch-sync:{ticket}:blindspot:{digest} -->"),
            "evidence_hash": digest,
            "already_posted": None,
        })
    return drafts


def apply(draft):
    """實際寫入。**只有在 Leon 逐項核可後才可呼叫。**"""
    if draft.get("already_posted"):
        return {"ok": False, "reason": "同一份證據已留言過，跳過（冪等）"}
    target = draft["target"]
    if target["platform"] == "clickup":
        token = clickup._token()
        if not token:
            return {"ok": False, "reason": "讀不到 ClickUp token"}
        payload = json.dumps({"comment_text": draft["comment"]}).encode("utf-8")
        request = urllib.request.Request(
            f"{clickup.API}/task/{target['ticket']}/comment", data=payload,
            headers={"Authorization": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return {"ok": response.status < 300, "status": response.status}
        except (urllib.error.URLError, TimeoutError) as error:
            return {"ok": False, "reason": str(error)}
    if target["platform"] == "github":
        out = subprocess.run(
            ["gh", "issue", "create", "--title", draft["title"], "--body", draft["body"]],
            cwd=REPO, capture_output=True, text=True, timeout=90)
        return {"ok": out.returncode == 0, "output": (out.stdout or out.stderr).strip()}
    return {"ok": False, "reason": f"不認得的平台 {target['platform']}"}


if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    import board as board_mod

    data = board_mod.build()
    tickets = sorted({i["ticket"] for i in data["items"] if i.get("ticket")})
    info = clickup.statuses_for(tickets)
    print("=== 回寫草稿（唯讀，未寫入任何平台）===")
    for draft in build_drafts(data, info):
        posted = {True: "已留言過", False: "未留言", None: "查不到留言"}[draft["already_posted"]]
        print(f"\n[{draft['severity']}] {draft['target']['ticket']} {draft['title']}")
        print(f"  現況 {draft['current_status']!r} → 建議 {draft['proposed_status']!r}  ({posted})")
        print("  " + "\n  ".join(draft["comment"].splitlines()[:6]))
    print("\n=== 交接草稿 ===")
    for draft in handoff_drafts(data, info):
        print(f"  {draft['ticket']}  {draft['title'][:60]}")
