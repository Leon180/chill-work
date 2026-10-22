"""報告檢視（指標倉 orch-mail）的後端：列出、讀取、對整份或某一段留評論（Leon 決策 f0e11233ad54）。

一切在本機：倉庫是 `orchestrator/orch_mail.py` 那一份（ORCH_MAIL_DIR），面板只讀它、並把評論**寫成新的一封**
（kind=review、ref=原報告 id；倉庫只寫一次、不改舊信），再把**一行指標**投遞給寫報告的那支 session。

錨點（評論貼在哪一段）用 W3C Web Annotation 的詞彙，**以報告的「區塊」為單位**：
  {"block": 3, "quote": {"type": "TextQuoteSelector", "exact": "…", "prefix": "≤32", "suffix": "≤32"},
   "position": {"type": "TextPositionSelector", "start": 12, "end": 40}}
- block：前端把原文切成的第幾個區塊（空行分段；``` 圍起來的整段算一塊）。切法在 `blocks()`，前後端共用同一套規則。
- position 是**區塊內、以 Unicode code point 計**的位移（W3C §4.2.4–4.2.5）；伺服器驗 `區塊[start:end] == exact`。
- 報告內容以 sha256 定址、永不改變，所以不需要模糊比對（Hypothesis 需要是因為它的文件會變）。
- 所有文字都當**純文字**存與轉送；前端只用 textContent 建 DOM（報告與評論都是不可信內容）。
研究：proposal-panel-progress-evidence/annotation-research.md。
"""
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ORCH_DIR = os.environ.get("ORCH_MAIL_LIB") or os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator"))
if ORCH_DIR not in sys.path:
    sys.path.append(ORCH_DIR)
try:
    import orch_mail as om            # noqa: E402
    IMPORT_ERROR = ""
except ImportError as exc:            # 指標倉不在 → 報告檢視顯示原因，其他面板功能照常
    om = None
    IMPORT_ERROR = f"找不到 orch_mail.py（{ORCH_DIR}）：{exc}"

SESSION_RE = re.compile(r"^[0-9a-f]{8}$")
ID12_RE = re.compile(r"^[0-9a-f]{12}$")              # 決策 id
MAX_COMMENTS, MAX_TEXT, MAX_QUOTE = 50, 4000, 1000
REVIEWER = "leon"


class MailViewError(Exception):
    pass


# ── 純函式 ─────────────────────────────────────────────────
def blocks(body):
    """原文 → 區塊清單（字串）。空行分段；``` 圍起來的整段（含空行）算一塊。前端 js/mail.js 用同一套規則。"""
    out, cur, fence = [], [], False
    for line in body.split("\n"):
        if line.strip().startswith("```"):
            fence = not fence
            cur.append(line)
            continue
        if not fence and not line.strip():
            if cur:
                out.append("\n".join(cur))
                cur = []
            continue
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    return out


def _clip(value, limit):
    return str(value or "")[:limit]


def validate_anchor(raw, block_texts):
    """block_texts：`blocks(報告)`。position（區塊內、以 code point 計）有給就必須和 exact 對得上——
    報告以 sha256 定址、不會變，所以不做模糊比對；對不上＝前端算錯位移，直接拒絕（W3C §4.2.4–4.2.5）。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise MailViewError("anchor 必須是物件")
    block = raw.get("block")
    if not isinstance(block, int) or isinstance(block, bool) or not 0 <= block < len(block_texts):
        raise MailViewError("anchor.block 超出範圍")
    quote = raw.get("quote") or {}
    exact = _clip(quote.get("exact"), MAX_QUOTE)
    if not exact.strip():
        raise MailViewError("anchor.quote.exact 不能是空的")
    pos = raw.get("position") or {}
    start, end = pos.get("start"), pos.get("end")
    position = None
    if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (start, end)) and end > start:
        if block_texts[block][start:end] != exact:
            raise MailViewError("anchor.position 與 quote.exact 對不上（位移算錯）")
        position = {"type": "TextPositionSelector", "start": start, "end": end}
    elif exact not in block_texts[block]:
        raise MailViewError("anchor.quote.exact 不在這個區塊裡")
    anchor = {"block": block, "quote": {"type": "TextQuoteSelector", "exact": exact,
                                        "prefix": _clip(quote.get("prefix"), 32), "suffix": _clip(quote.get("suffix"), 32)}}
    return {**anchor, "position": position} if position else anchor


def validate_review(body, block_texts):
    """回 (overall, comments)。至少要有一則整體回覆或一則段落評論。"""
    if not isinstance(body, dict):
        raise MailViewError("body 必須是物件")
    overall = _clip(body.get("overall"), MAX_TEXT).strip()
    raw = body.get("comments") or []
    if not isinstance(raw, list) or len(raw) > MAX_COMMENTS:
        raise MailViewError(f"comments 必須是最多 {MAX_COMMENTS} 則的陣列")
    comments = []
    for c in raw:
        if not isinstance(c, dict):
            raise MailViewError("每則評論必須是物件")
        text = _clip(c.get("text"), MAX_TEXT).strip()
        if not text:
            raise MailViewError("評論內容不能是空的")
        comments.append({"anchor": validate_anchor(c.get("anchor"), block_texts), "text": text})
    if not overall and not comments:
        raise MailViewError("沒有任何評論")
    return overall, comments


def compose(meta, overall, comments):
    """評論信的內文（Markdown，給寫報告的 session 讀）。引用原文一律放進引用區塊。"""
    lines = [f"# Leon 對報告的評論：{meta.get('description', '')}", "",
             f"- 原報告：`[mail {meta['id']}]`（`get {meta['id']} --section …` 可對照原文）", "",
             "## TL;DR"]
    lines.append(f"- {len(comments)} 則段落評論" + ("、1 則整體回覆" if overall else ""))
    if overall:
        lines.append("- 整體：" + overall.splitlines()[0][:150])
    if overall:
        lines += ["", "## 整體回覆", "", overall]
    for n, c in enumerate(comments, 1):
        a = c["anchor"]
        where = f"第 {a['block'] + 1} 段" if a else "整份"
        quote = a["quote"]["exact"] if a else ""
        lines += ["", f"## 評論 {n}（{where}）"]
        if quote:
            lines += ["> " + q for q in quote.splitlines()]
            lines.append("")
        lines.append(c["text"])
    return "\n".join(lines) + "\n"


# ── 決策 ↔ 報告的連結（Leon 2026-10-14：「報告和決策應該要一起」）────────────
_MAIL_IN_LINK = re.compile(r"(?:orch-mail/|mail:|\[mail )([0-9a-f]{16})(?:\.md|\]|$)")
MAX_IMPORT_BYTES = 1024 * 1024


def _import_path(link, decision):
    """決策的 context-link 是本機 .md 報告路徑 → 放進指標倉（以內容 sha256 定址，重複放不會多一份）。
    只收家目錄底下、真的存在、≤1 MB 的 .md；其他一律不碰。回 mail id 或 None。"""
    raw = os.path.expanduser(link)
    path = os.path.realpath(raw)
    if not path.endswith(".md") or not path.startswith(os.path.realpath(os.path.expanduser("~")) + os.sep):
        return None
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_IMPORT_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as handle:
            body = handle.read()
    except OSError:
        return None
    if not body.strip():
        return None
    sender = decision.get("session") or "decision"
    meta, _path, _created = om.put(body, "report", sender, "leon", os.path.basename(path), ref=decision.get("id", ""))
    return meta["id"]


def link_for(decision, mails=None, import_paths=True):
    """回 (mail id 或 None, 怎麼連上的)。順序：連結裡的 mail id → 連結裡的 .md 路徑（自動放進倉庫）→ 同 session＋ref。"""
    if om is None:
        return None, ""
    for link in decision.get("links") or []:
        m = _MAIL_IN_LINK.search(str(link))
        if m:
            try:
                om.read(m.group(1))
                return m.group(1), "link"
            except om.MailError:
                continue
    for link in (decision.get("links") or []) if import_paths else []:
        try:
            mid = _import_path(str(link), decision)
        except om.MailError:
            mid = None
        if mid:
            return mid, "path"
    session, ref = (decision.get("session") or "")[:8], decision.get("ref") or ""
    if session and ref:
        rows = mails if mails is not None else [m for m, _ in om.listing()]
        hits = [m for m in rows if m.get("from") == session and m.get("ref") == ref and m.get("kind") != "review"]
        if hits:
            return max(hits, key=lambda m: m.get("created_at", ""))["id"], "session+ref"
    return None, ""


def _mark_attached(mid, did):
    """連上決策的報告 → attached（只從 delivered／relayed 升上來；已 attached 給別則、或已 closed 的不動，
    免得兩則決策引用同一份時每次輪詢來回改寫）。寫不進去不擋畫面。"""
    try:
        if om.get_state(mid)["state"] in ("delivered", "relayed") and ID12_RE.match(did or ""):
            om.set_state(mid, "attached", "panel", decision=did)
    except (om.MailError, OSError):
        pass


def link_decisions(decisions):
    """回新的 list：每則決策多 `mail`（id 或 None）與 `mail_how`。倉庫不可用就全部 None。"""
    if om is None:
        return [{**d, "mail": None, "mail_how": ""} for d in decisions]
    mails = [m for m, _ in om.listing()]
    out = []
    for d in decisions:
        mid, how = link_for(d, mails)
        if mid:
            _mark_attached(mid, d.get("id", ""))
        out.append({**d, "mail": mid, "mail_how": how})
    return out


def attach_links(did, links):
    """panel_decisions add 用：context-link 裡的 mail id → attached。回 [(mail id, 結果訊息)]；倉庫不在就空。"""
    if om is None:
        return []
    out = []
    for link in links or []:
        m = _MAIL_IN_LINK.search(str(link))
        if not m:
            continue
        try:
            rec, _wrote = om.set_state(m.group(1), "attached", "decision", decision=did)
            out.append((m.group(1), rec["state"]))
        except (om.MailError, OSError) as exc:
            out.append((m.group(1), f"沒標成 attached：{exc}"))
    return out


PANEL_STATES = ("delivered", "relayed", "closed")   # 面板手動能設的；attached 只由決策引用產生


def set_state(mid, body):
    """POST /api/mail/<id>/state {state}。回 (http 狀態碼, payload)。"""
    _require()
    state = (body or {}).get("state") if isinstance(body, dict) else None
    if state not in PANEL_STATES:
        return 400, {"ok": False, "message": f"狀態要是 {PANEL_STATES} 之一"}
    try:
        rec, wrote = om.set_state(mid, state, REVIEWER)
    except om.MailError as exc:
        return 400, {"ok": False, "message": str(exc)}
    return 200, {"ok": True, "state": rec["state"], "message": "已標成 " + LABELS[state] if wrote else "本來就是" + LABELS[state]}


LABELS = {"delivered": "待看", "relayed": "已轉述", "attached": "掛在決策", "closed": "已結束"}


def backfill_states(decisions, apply=False):
    """既有報告（kind=report）補狀態，沒有狀態檔的才補：有決策引用 → attached，其餘 → relayed（orchestrator 已轉述過）。
    回 [(mail id, 新狀態, 決策 id)]。apply=False 只算不寫——連 .md 路徑也不放進倉庫（那種引用在 dry-run 看不到，
    會在 --apply 時放進去並標 attached）。"""
    _require()
    linked = {}
    for d in decisions or []:
        mid, _how = link_for(d, [m for m, _ in om.listing()], import_paths=apply)
        if mid and mid not in linked:
            linked[mid] = d.get("id", "")
    plan = []
    for meta, _path in om.listing():
        if meta.get("kind") != "report" or os.path.exists(om.state_path(meta["id"])):
            continue
        did = linked.get(meta["id"], "")
        plan.append((meta["id"], "attached" if did else "relayed", did))
    if apply:
        for mid, state, did in plan:
            om.set_state(mid, state, "backfill", decision=did)
    return plan


def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="報告狀態補登（指標倉：" + (om.store_dir() if om else "?") + "）")
    ap.add_argument("cmd", choices=["backfill-states"])
    ap.add_argument("--apply", action="store_true", help="真的寫；不給只列出")
    args = ap.parse_args(argv)
    import panel_decisions
    rows = panel_decisions.listing()
    plan = backfill_states(rows, apply=args.apply)
    for mid, state, did in plan:
        print(f"{mid} → {state}" + (f"（決策 {did}）" if did else ""))
    print(f"{'已寫' if args.apply else '預計'} {len(plan)} 封（沒有狀態檔的才算）")
    return 0



def check_comments(mid, comments):
    """合併送出時，回覆決策**之前**先驗段落評論（不合法就整個不送，決策也不回覆）。
    整體說明＝決策的回覆文字，所以這裡只驗段落評論；沒有段落評論回 []（不另外寫評論信）。"""
    if not comments:
        return []
    _require()
    try:
        _meta, report = om.read(mid)
    except om.MailError as exc:
        raise MailViewError(str(exc)) from exc
    return validate_review({"comments": comments}, blocks(report))[1]


def request_wake(sid, text, inbox_name, jobs_dir=None):
    """面板寫了 interrupt 檔（-int）→ 叫醒佇列（orchestrator/wake_queue.py）。回 "" 或失敗原因；不擋投遞本身。"""
    if om is None:
        return IMPORT_ERROR
    try:
        import wake_queue
        wake_queue.request(sid, text, "leon", file=inbox_name, jobs=jobs_dir)
    except (ImportError, OSError, ValueError) as exc:
        return f"叫醒請求沒寫進佇列：{type(exc).__name__}: {exc}"
    return ""


# ── I/O ─────────────────────────────────────────────────────
def _require():
    if om is None:
        raise MailViewError(IMPORT_ERROR)


def _reviews_dir():
    return os.path.join(om.store_dir(), "reviews")


def reviews_for(mid):
    """這封報告的評論（sidecar JSON），舊的在前。壞檔略過。"""
    out = []
    try:
        names = sorted(os.listdir(_reviews_dir()))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(_reviews_dir(), name), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("report") == mid:
            out.append(data)
    return sorted(out, key=lambda d: d.get("at", ""))


def listing():
    """報告清單（不含評論信本身），新的在前；每封附評論數。"""
    _require()
    errors = []
    rows = []
    hardware = 0
    for meta, _path in om.listing(errors=errors):
        if meta.get("kind") == "review":
            continue
        if meta.get("from") == "hwmon":                 # 硬體警示不是報告：不進報告清單，只計數（Leon 2026-10-14）
            hardware += 1
            continue
        state = om.get_state(meta["id"])
        rows.append({k: meta.get(k) for k in ("id", "kind", "from", "to", "created_at", "description", "ref", "tldr", "bytes")}
                    | {"acked": om.acked(meta["id"]), "reviews": len(reviews_for(meta["id"])),
                       "state": state["state"], "state_decision": state["decision"]})
    return {"mails": rows, "errors": errors[:20], "hardware": hardware,
            "store": om.store_dir().replace(os.path.expanduser("~"), "~", 1)}


def read(mid):
    _require()
    try:
        meta, body = om.read(mid)
    except om.MailError as exc:
        raise MailViewError(str(exc)) from exc
    return {"meta": {k: meta.get(k) for k in om.FIELDS if k != "uri"}, "body": body,
            "blocks": len(blocks(body)), "reviews": reviews_for(mid)}


DELIVERIES = ("inbox", "interrupt")
DEFAULT_REVIEW_DELIVERY = "interrupt"     # Leon 決策 37d70c8b0072：留言預設打斷（面板切換鈕可改）


def _delivery(body):
    value = body.get("delivery", DEFAULT_REVIEW_DELIVERY) if isinstance(body, dict) else DEFAULT_REVIEW_DELIVERY
    if value not in DELIVERIES:
        raise MailViewError(f"delivery 要是 {DELIVERIES} 之一")
    return value


def _tag(base, delivery):
    return f"{base}-int" if delivery == "interrupt" else base


def _tell_orchestrator(author, pointer, delivery, deliver, current_orch):
    """§5.7 第 2 點：Leon 的留言**永遠**送一行指標給該實例的 orchestrator（作者就是它的話不重送）。回 (ok, 訊息)。"""
    if current_orch is None:
        return False, "沒有接 orchestrator"
    orch, why = current_orch()
    if not orch:
        return False, why
    if orch == author:
        return True, "作者就是 orchestrator"
    return deliver(orch, f"[Leon 評論 {author or '—'} 的報告] {pointer}", _tag("mail-review", delivery))


def review(mid, body, deliver, now=None, current_orch=None):
    """存評論、投遞指標。回 (http 狀態碼, payload)。deliver(sid, text, tag) → (ok, 訊息)；
    current_orch() → (orchestrator id 或 None, 理由)：同一行指標也送它（§5.7）。"""
    _require()
    try:
        meta, report = om.read(mid)
        overall, comments = validate_review(body, blocks(report))
        delivery = _delivery(body)
    except (om.MailError, MailViewError) as exc:
        return 400, {"ok": False, "message": str(exc)}
    text = compose(meta, overall, comments)
    summary = f"Leon 評論：{meta.get('description', '')}"[:om.SUMMARY_MAX]
    rmeta, rpath, _created = om.put(text, "review", REVIEWER, meta.get("from", ""), summary, ref=mid)
    pointer = om.pointer_line(rmeta, rpath)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    os.makedirs(_reviews_dir(), exist_ok=True)
    side = {"id": rmeta["id"], "report": mid, "at": now.isoformat(timespec="seconds"), "overall": overall,
            "comments": comments, "pointer": pointer}
    with open(os.path.join(_reviews_dir(), f"{rmeta['id']}.json"), "w", encoding="utf-8") as handle:
        json.dump(side, handle, ensure_ascii=False, indent=1)
    author = str(meta.get("from") or "")
    how = "打斷" if delivery == "interrupt" else "收件匣"
    if SESSION_RE.match(author):
        ok, msg = deliver(author, pointer, _tag("mail-review", delivery))
        delivered = bool(ok)
        message = f"已存，並把指標投遞給 {author}（{how}）" if ok else f"已存；投遞給 {author} 失敗：{msg}"
    else:
        delivered = False
        message = f"已存；寫報告的「{author}」不是 session id，沒有可以投遞的 inbox"
    o_ok, o_msg = _tell_orchestrator(author, pointer, delivery, deliver, current_orch)
    message += "；orchestrator：" + ("已通知" if o_ok else f"沒通知到（{o_msg}）")
    return 200, {"ok": True, "review": side, "pointer": pointer, "delivered": delivered, "delivery": delivery,
                 "orchestrator_notified": bool(o_ok), "message": message}

if __name__ == "__main__":
    sys.exit(_main())
