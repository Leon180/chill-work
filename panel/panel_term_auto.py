"""右欄 worker 分頁「第一次打開就自動連線」的判定：這支 session **此刻有行程在跑**嗎？

Leon 2026-09-15 追加（取代「只有權限 chip＋等權限才自動連線」，TERMINAL.md §2.7 C'）：
worker 分頁第一次打開（任何入口）時，伺服器判定行程在跑就自動連線；已停下／已結束／資料不足一律要人按「連線」。

判準：它有**活著的** claude 行程——`~/.claude/sessions/<pid>.json` 的 pid 在行程表裡、啟動時間相同、是 claude，
或唯一的前景 `--resume` 行程。規則直接用 `panel_proctree.find_roots`（`/api/resources` 同一套）。

為什麼一定要看行程：attach 會把停下的 session 叫回來。自動 attach 一支停下的 session 等於替人喚醒它。

回 `(True | False | None, 理由)`。**None＝資料不足，呼叫端一律當成「不自動連線」。**
放行清單、orchestrator 排除由呼叫端（panel.py `_term_process_live`）負責。
"""
import panel_proctree


def judge(sid, session, ps_text, ps_error):
    """純函式。`session`：find_roots 要的那一筆 {id, uuid, registry:[{pid, proc_start}]}。"""
    if ps_error:
        return None, "讀不到行程表，無法確認它的行程還在跑"
    procs, _ = panel_proctree.parse_ps(ps_text)
    roots, reasons = panel_proctree.find_roots(procs, [session])
    if sid in roots:
        return True, "行程在跑"
    why = reasons.get(sid) or panel_proctree.REASON_NOT_RUNNING
    return False, f"它的行程沒在跑（{why}），自動連線會把它叫醒"


def process_live(sid, sources):
    """真的去讀。sources：`registry()` → {id: {uuid, registry}}、`job(sid)` → {sessionId?}、`ps()` → (text, 錯誤訊息)。"""
    entry = sources.registry().get(sid) or {}
    uuid = entry.get("uuid") or (sources.job(sid) or {}).get("sessionId") or ""
    text, err = sources.ps()
    return judge(sid, {"id": sid, "uuid": uuid, "registry": entry.get("registry") or []}, text, err)
