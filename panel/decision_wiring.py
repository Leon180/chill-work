#!/usr/bin/env python3
"""決策回覆的接線：收件人是誰（現任 orchestrator）、怎麼送（寫 inbox）、誰算 orchestrator。

## 為什麼抽出來（決策 361757281e0c：decision-inbox mod）

回覆決策有兩個入口：面板的 `POST /api/decisions/<id>/answer`（panel.py）與
`panel_decisions.py answer` 子命令（Claude Code 的 decision-inbox mod 呼叫）。
**投遞邏輯只能有一份**——兩邊各寫一套，遲早一邊改了檔名規則、interrupt 或叫醒佇列，另一邊沒跟上。
所以 panel.py 的 `do_tell`／`_deliver`／`_current_orchestrator`／`_orchestrator_ids`
的本體搬到這裡，panel.py 留同名的薄包裝（測試 mock 的是那些名字，語意一個字都沒變）。

這裡**不開任何 port、不碰 TOKEN**：寫的是 `~/.claude/jobs/<id>/inbox/` 的檔案，與面板寫的同一個地方。
"""
import os
import re
import time

import panel_inbox
import panel_instance
import panel_mail
import panel_orch

TAG_RE = re.compile(r"^[a-z0-9-]{1,32}$")


def write_new(box, base, text):
    """寫一個新檔，不蓋掉既有的：同一秒、同一個 tag 再送一次（例：同一份報告連評兩次）就加 -2、-3。
    2026-10-14 決策＋評論一次送出的瀏覽器測試抓到：舊寫法 open(…, "w") 會把前一則評論指標蓋掉。"""
    for n in range(1, 100):
        name = f"{base}-panel.md" if n == 1 else f"{base}-{n}-panel.md"
        try:
            with open(os.path.join(box, name), "x") as fh:
                fh.write(text)
            return name
        except FileExistsError:
            continue
    raise OSError("同一秒內的投遞太多")


def tell(sid, text, tag=""):
    """寫進 session 的 inbox。它的 Stop hook 會在**回合結束時**遞給它；tag 以 `-int` 結尾＝interrupt。

    `tag`（決策收件匣用，例：`dec-<12 hex>`）放進檔名，讓同一秒送給同一支的兩則不會同名互蓋；
    檔名仍以 `-panel.md` 結尾，panel_inbox 的 from_panel 計數與 deliver-inbox.sh 的 glob 都照舊。
    呼叫端只傳固定格式的 tag，這裡再驗一次，不讓它變成路徑的一部分。OSError 往外丟（見 deliver）。
    """
    if tag and not TAG_RE.match(tag):
        return False, "tag 格式不符"
    # PANEL_JOBS_DIR 可覆寫（測試用暫存目錄）；沒設就是 ~/.claude/jobs。
    # 桌面 app 的 orchestrator 沒有 jobs 目錄：信箱是 chill-inbox/<id>/（panel_inbox.box_for）。
    box, parent = panel_inbox.box_for(sid)
    if not os.path.isdir(parent):
        return False, f"查無此 job：{sid}"
    os.makedirs(box, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = write_new(box, f"{stamp}-{tag}" if tag else stamp, text + "\n")
    panel_inbox.invalidate()
    if tag.endswith("-int"):                   # interrupt（§5.7）：工作中下一次工具呼叫就收到；閒置的排進叫醒佇列
        why = panel_mail.request_wake(sid, text, name, jobs_dir=panel_inbox.JOBS_DIR)
        return True, "已投遞（打斷）。工作中的話下一次工具呼叫就會收到；閒置的由 orchestrator 叫醒。" + (f"（{why}）" if why else "")
    return True, "已投遞。它會在**結束目前這一輪**時收到（Stop hook 的觸發點）。"


def deliver(tell_fn, sid, text, tag):
    """tell 的例外轉成 (False, 訊息)：寫 inbox 失敗要讓決策維持未回覆，不是 500。"""
    try:
        return tell_fn(sid, text, tag)
    except OSError as exc:
        return False, f"寫不進 inbox：{type(exc).__name__}"


def current_orchestrator(agents_fn, registry=None):
    """現任 orchestrator（同面板右欄頂列的「現任」：done 也算，只有確定消失才讓位）。回 (id 或 None, 理由)。

    agents_fn()：`claude agents --json --all` 的 background 列，讀不到回 None（＝不知道，不當成消失）。
    登記檔讀不到就不叫它（它會開一支 `claude agents`）。
    registry：登記檔路徑；None＝panel_orch.REGISTRY（面板行程以 PANEL_ORCH_REGISTRY 指定實例）。"""
    recs, err = panel_orch.entries(registry)
    if err and not recs:
        return None, err
    agents = agents_fn()
    presences = {r["id"]: panel_orch.presence(r["id"], agents) for r in recs if r["strict"]}
    cur, _ = panel_orch.pick_current(recs, presences)
    return (cur, "") if cur else (None, "登記檔裡沒有還在的 orchestrator")


def orchestrator_ids():
    """登記檔（寬鬆）＋**所有實例**的 orchestrator。只用在排除與拒絕：多認一個的方向是安全的。"""
    return panel_orch.ids() | panel_instance.all_orchestrator_ids()
