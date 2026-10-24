"""通知：找各實例現任 orchestrator、列出睡眠中斷的 worker、寫 inbox 訊息檔。

路徑全部由設定傳入（測試用暫存目錄），這裡不寫死 ~/.claude。
"""
import glob
import json
import os
import re
import sys
import time

import hwmon_parse as parse

_JID = re.compile(r"^[0-9a-f]{8}$")


def _expand(path):
    return os.path.expanduser(path)


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def instance_specs(notify_cfg):
    """回 (specs, error)。用 dispatch 的 instances.py（同一套預設值與驗證），載不到就退回只有 work。

    設定壞了也要通知得到人：退回 work 的登記檔，錯誤原文由呼叫端寫進訊息。"""
    dispatch_dir = _expand(notify_cfg.get("dispatch_dir", "~/.claude/skills/dispatch"))
    if dispatch_dir not in sys.path:
        sys.path.append(dispatch_dir)
    fallback = [{"name": "work", "registry": _expand("~/.claude/dispatch-orchestrators")}]
    try:
        import instances
    except ImportError as exc:
        return fallback, f"instances.py 載入失敗：{exc}"
    try:
        return instances.load(_expand(notify_cfg.get("instances_file", "~/.claude/orch-instances.json"))), None
    except (ValueError, KeyError) as exc:
        return fallback, f"{type(exc).__name__}: {exc}"


def resolver(specs):
    """session 前 8 碼 → 實例名（instances.instance_of_strict：標記 → 登記檔 → None，不猜）。載不到 → 一律 None。"""
    try:
        import instances
    except ImportError:
        return lambda sid: None
    strict = getattr(instances, "instance_of_strict", None)
    if strict is None:                       # 舊版 instances.py（還沒裝 2026-10-14 的版本）：一律未歸屬，送全部
        return lambda sid: None
    return lambda sid: strict(sid, specs)


def recipients(specs):
    """[(實例名, 現任 orchestrator id)]；登記檔沒有 id 的實例略過。"""
    out = []
    for spec in specs:
        current = parse.registry_current(_read(_expand(spec["registry"])) or "")
        if current:
            out.append((spec["name"], current))
    return out


def all_orchestrators(specs):
    ids = set()
    for spec in specs:
        ids |= parse.registry_all(_read(_expand(spec["registry"])) or "")
    return ids


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch))


def interrupted(jobs_dir, since_epoch, patterns, orchestrators=frozenset()):
    """timeline.jsonl 裡 since 之後、`detail` 以 API Error 開頭且含任一 pattern 的 job。

    `detail` 必須以 API Error 開頭：orchestrator 叫回 worker 的訊息也含「went to sleep」。
    回 [{id, at, detail, recovered, orchestrator}]，依時間排序。"""
    since = _iso(since_epoch)
    pats = [p.lower() for p in patterns]
    out = []
    for path in glob.glob(os.path.join(jobs_dir, "*", "timeline.jsonl")):
        jid = os.path.basename(os.path.dirname(path))
        if not _JID.match(jid):
            continue
        hit, last_at = None, ""
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    at = str(row.get("at") or "") if isinstance(row, dict) else ""
                    if not at:
                        continue
                    last_at = max(last_at, at)
                    detail = str(row.get("detail") or "")
                    if at >= since and detail.startswith("API Error") and any(p in detail.lower() for p in pats):
                        hit = {"at": at, "detail": detail[:160]}
        except OSError:
            continue
        if hit:
            out.append({"id": jid, **hit, "recovered": last_at > hit["at"],
                        "orchestrator": jid in orchestrators})
    return sorted(out, key=lambda r: r["at"])


def render(categories, sample, interrupted_rows=(), config_error=None, extra=None):
    """訊息本文（Markdown）。"""
    lines = [f"# hwmon 警示：{'、'.join(categories)}", "",
             f"時間：{sample.get('at')}（本機）", ""]
    for key in categories:
        lines.append(f"- **{key}**：{(extra or {}).get(key, '')}")
    lines += ["", "目前：" + summary(sample)]
    if "sleep_wake" in categories:
        lines += ["", "## 睡眠期間中斷的 worker（只列出，不自動 wake）"]
        if not interrupted_rows:
            lines.append("- 沒有找到 `API Error … went to sleep` 的 timeline 事件。")
        for row in interrupted_rows:
            tag = "（orchestrator）" if row["orchestrator"] else ""
            state = "之後已有進展" if row["recovered"] else "**仍停在錯誤**"
            lines.append(f"- `{row['id']}`{tag} {row['at']} {state}：{row['detail']}")
        lines.append("- 要叫回：`dispatch.sh --wake <id> <訊息檔>`（由 orchestrator 決定）。")
    if config_error:
        lines += ["", f"⚠️ 實例設定讀不懂，只通知了 work：{config_error}"]
    lines += ["", "門檻：`~/orchestrator/hwmon-config.json`；記錄：`~/orchestrator/state/hwmon/`。"]
    return "\n".join(lines) + "\n"


def summary(sample):
    swap = sample.get("swap") or {}
    pressure = sample.get("pressure") or {}
    return (f"load {sample.get('load1')}/{sample.get('load5')}（{sample.get('cores')} 核）、"
            f"swap {swap.get('pct', '?')}%、pressure {pressure.get('name', '?')}、"
            f"caffeinate 他人 {sample.get('caffeinate_others', '?')} 支")


def _box(jobs_dir, jid):
    """收件匣：桌面 app 的 orchestrator（kind=interactive：沒有 jobs 目錄、register 建了 chill-inbox/<id>/）→ 那裡；
    其他照舊 `<jobs>/<id>/inbox`（與 delivery.inbox_dir 同一條規則，但 bg job 的目錄不在時照舊建）。"""
    chill = os.path.join(os.path.expanduser(os.environ.get("CHILL_INBOX_DIR") or "~/.claude/chill-inbox"), jid)
    if not os.path.isdir(os.path.join(jobs_dir, jid)) and os.path.isdir(chill):
        return chill
    return os.path.join(jobs_dir, jid, "inbox")


def deliver(jobs_dir, targets, body, category_tag, now=None):
    """寫 `<jobs>/<id>/inbox/hwmon-<UTC>-<tag>.md`（桌面 orchestrator 寫 chill-inbox/<id>/）。回 [(id, 路徑或錯誤)]。原子寫入。"""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now))
    out = []
    for _name, jid in targets:
        if not _JID.match(jid):
            out.append((jid, "error: 不是 8 碼 id"))
            continue
        box = _box(jobs_dir, jid)
        path = os.path.join(box, f"hwmon-{stamp}-{category_tag}.md")
        try:
            os.makedirs(box, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(body)
            os.replace(tmp, path)
            out.append((jid, path))
        except OSError as exc:
            out.append((jid, f"error: {exc}"))
    return out
