"""結案盤點的**批次結案**（`POST /api/close-sweep/close`）。

body 只收 `{"items": [{"id": "<8 碼>", "reason": "<理由>"}, ...]}`，其他鍵一律拒絕。
每一支各自驗證、各自回結果：
  - id 格式、不重複
  - orchestrator 一律拒絕
  - 必須在 `claude agents --all` 裡（讀不到 agents 就整批拒絕——無法確認存在就不寫）
  - 必須尚未結案（已結案的不覆寫原本的時間與理由）
  - 理由不可空白，上限 MAX_REASON 字

只寫 `~/.claude/dispatch-closed.json`（透過注入的 mark_closed），不碰 session。
復原：`orch.sh --reopen <id>`（＝inbox.unmark_closed）。
"""
import re

MAX_ITEMS = 50
MAX_REASON = 1000
PREFIX = "結案盤點："
_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def parse(body):
    """回 (items, 錯誤)。items 是 [(id, reason)]。"""
    if not isinstance(body, dict) or set(body) != {"items"}:
        return None, "body 只收 {\"items\": [{\"id\", \"reason\"}]}"
    raw = body["items"]
    if not isinstance(raw, list) or not raw:
        return None, "items 必須是非空清單"
    if len(raw) > MAX_ITEMS:
        return None, f"一次最多 {MAX_ITEMS} 支"
    out, seen = [], set()
    for it in raw:
        if not isinstance(it, dict) or set(it) != {"id", "reason"}:
            return None, "每一項只收 id 與 reason"
        sid, reason = it["id"], it["reason"]
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            return None, "id 格式不符（只接受 8 碼十六進位）"
        if sid in seen:
            return None, f"id 重複：{sid}"
        if not isinstance(reason, str):
            return None, f"{sid} 的理由必須是字串"
        seen.add(sid)
        out.append((sid, reason.strip()))
    return out, ""


def close_batch(body, agents, closed, orch_ids, mark_closed):
    """回 (http 狀態碼, 回應)。agents/closed/orch_ids 是呼叫時才查的函式。"""
    items, err = parse(body)
    if err:
        return 400, {"ok": False, "message": err, "results": []}
    listed = agents()
    if listed is None:
        return 503, {"ok": False, "results": [],
                     "message": "拒絕：claude agents --all 讀不到，無法確認這些 session 存在，一支都不結。"}
    known = {str(a.get("id") or "") for a in listed if isinstance(a, dict)}
    book, orch = closed() or {}, set(orch_ids())
    results = []
    for sid, reason in items:
        if sid in orch:
            results.append({"id": sid, "ok": False, "message": f"拒絕：{sid} 是 orchestrator，不結案。"})
        elif sid not in known:
            results.append({"id": sid, "ok": False, "message": f"拒絕：claude agents --all 查無 {sid}。"})
        elif sid in book:
            results.append({"id": sid, "ok": False, "message": f"略過：{sid} 已經結案了（不覆寫原本的紀錄）。"})
        elif not reason:
            results.append({"id": sid, "ok": False, "message": "拒絕：理由是空的。"})
        else:
            text = reason if reason.startswith(PREFIX) else PREFIX + reason
            try:
                mark_closed(sid, text[:MAX_REASON])
            except OSError as exc:
                results.append({"id": sid, "ok": False, "message": f"寫入結案帳本失敗：{type(exc).__name__}: {exc}"})
                continue
            results.append({"id": sid, "ok": True, "message": f"已結案（復原：orch.sh --reopen {sid}）"})
    done = sum(1 for r in results if r["ok"])
    return 200, {"ok": done == len(results), "closed": done, "results": results,
                 "message": f"結案 {done}／{len(results)} 支"}
