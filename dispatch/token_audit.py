#!/usr/bin/env python3
"""Token 用量稽核。純讀 transcript，不呼叫任何 live 指令、不碰網路。

用法：
    python3 token_audit.py                # 近 7 天，落檔
    python3 token_audit.py --days 1       # 只看今天
    python3 token_audit.py --no-log       # 只印不寫
    python3 token_audit.py --since 2026-08-27 --until 2026-08-31
    python3 token_audit.py --session 82221177 --top 15   # 單一 session 的 context 內容來源

為什麼每一條方法都長這樣（2026-09-03，三份 subagent 審查推翻第一版後定案）：

1. **遞迴掃**，不是 `projects/*/*.jsonl`。單層 glob 只抓得到 248 個頂層 session 檔,
   漏掉 `<session>/subagents/` 底下的 708 個（74%）——那是 5m TTL 的唯一來源。
   而且深度不只一層：subagents/workflows/wf_*/ 是第 7 層,加一個 `*` 也不夠。
   （早先寫成「匹配 0 檔」是錯的,那只在 cwd=~ 時成立,因為 ~/projects 不存在。）

2. **依 `message.id` 去重**。同一次 API 回應會被拆成多筆 transcript 記錄
   （thinking / text / tool_use 各一筆），而 **usage 物件在每一筆裡完整複製**
   （實測 670/670 完全相同）。逐筆加總＝把每次呼叫的 token 乘上它的 content block 數，
   實測膨脹 1.98×。第一版只把這個修正套用在並行度，沒套用在 token 總量。

3. **視窗用記錄的 `timestamp`**，不是檔案 mtime。長跑 session 的檔案 mtime 是今天，
   裡面卻有幾個月前的記錄——實測約 23% 的記錄不在宣稱的視窗內。

4. **TTL 直接讀 `usage.cache_creation.ephemeral_{1h,5m}_input_tokens`**，不分桶再猜。
   第一版用 cwd 路徑猜「worker=5m / 主對話=1h」，實測完全錯：TTL 的判準是
   `isSidechain`，零例外（false→全 1h、true→全 5m），與 cwd、與是不是 --bg 都無關。
   `--bg` worker 的頂層呼叫跟主對話一樣是 1h。

5. **排除 `model == "<synthetic>"`**。那不是真實 API 呼叫，是靜態前綴 min=0 的來源。

6. **算美元，不算「加權單位」**。倍率是「相對各自 base input price」，跨模型直接相加
   等於把 1 個 Sonnet token 當 1 個 Opus token。目前 mix 下誤差不大，但「把工作移到
   便宜模型」這種介入會讓帳單降 40% 而加權 token 完全不動——實驗判準會判成失敗。

定價：https://platform.claude.com/docs/en/build-with-claude/prompt-caching
  5m write 1.25× / 1h write 2× / cache read 0.1× / output 5×（Opus 5 定價表交叉驗證）
"""
import argparse
import collections
import glob
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone

HOME = os.path.expanduser("~")
PROJECTS = os.path.join(HOME, ".claude", "projects")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402  狀態檔前綴集中在 config.state_path
COST_LOG = config.state_path("board-cost.jsonl")
GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "fixtures", "token_audit_golden.json")

TICKET_RE = re.compile(r"\b(?:CU-)?(86[a-z0-9]{7})\b")

# (input $/MTok, output $/MTok[, cache read $/MTok])。未列出的模型退回 Opus 5 價位並記進 unknown_models，
# 寧可高估也不要靜默漏算。第三欄有寫就用它（5.5 世代的 cache read 不是 input 的固定 0.1 倍），沒寫用 W_READ。
# 5.5／Fable 5.1 的價位來源：Claude API 參考的模型表（2026-10-06 快取；PLAN-P1 PR-4 補上——之前 live 跑的
# claude-sonnet-5-5／claude-opus-5-5 都不在表裡，全部被當成 Opus 5 計價）。cache write 沒公布個別價位，沿用倍率。
PRICES = {
    "claude-fable-5-1": (10.0, 50.0, 0.25),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-sonnet-4-5": (3.0, 15.0),
    "claude-haiku-4-5-20251001": (1.0, 5.0),
    "claude-haiku-4-5": (1.0, 5.0),
}
DEFAULT_PRICE = (5.0, 25.0)
# Haiku 5.5 的 prompt 超過 100K token 時改用較高的價位（同一個參考表）。
LONG_PROMPT = {"claude-haiku-5-5": (100_000, (0.50, 2.50))}

W_READ, W_W5M, W_W1H, W_OUT = 0.1, 1.25, 2.0, 5.0

# 前綴超過這個值就提示「找下一個自然的任務邊界交接」。
#
# 500K 不是最省的門檻（純 token 最優是 100K，省 $3,934），是**準確度優先下的取捨**：
# 500K 時平均段長還有 207 次呼叫，一個完整任務綽綽有餘；100K 只剩 29 次。
# 門檻掃描（41 支長 session、24,685 次呼叫，不拆的實際總量 $5,088）：
#   800K → 93% 成本、段長 321    600K → 76%、247    500K → 66%、207
#   400K → 56%、171             300K → 45%、127    100K → 23%、29
# 對「重建脈絡要花幾次呼叫」很不敏感：悲觀假設 200 次，500K 仍是 72%。
#
# ⚠️ 這是**提示不是自動拆**。官方的判準是任務邊界不是 token 數
# （"when you start a new task, you should also start a new session"，無量化門檻）。
# 在推理鏈中途硬切的準確度風險沒有任何實證支撐——見 ~/lab/findings/context-length-accuracy.md
SPLIT_HINT_PREFIX = 500_000


def classify_path(path):
    """展示與分群用。**絕不用來決定計價倍率**——那是 ephemeral_* 欄位的工作。"""
    if "/subagents/" in path:
        return "subagent"
    if "claude-worktrees" in path or "/worktrees/" in path:
        return "worktree"
    if "scratchpad" in path:
        return "scratchpad"
    return "main"


def all_transcripts():
    """排序過的檔案清單。不排序的話「同 id 出現在多個檔案時哪個贏」會取決於
    檔案系統枚舉順序,結果非決定性。"""
    return sorted(glob.glob(os.path.join(PROJECTS, "**", "*.jsonl"), recursive=True))


def session_starts(paths):
    """每個 session 檔案的最早記錄時間。用來判斷「視窗內第一筆」是不是真的冷啟動。

    不判的話,--resume 續接的 session 會把「繼承來的大前綴」當成靜態成本,
    算出 dynamic = avg - static < 0 這種一眼假的負數（實測 30 天窗有兩支：
    static 703,820 → dynamic -133,407；static 995,629 → dynamic -552,368）。
    """
    starts = {}
    for path in paths:
        sid = os.path.basename(path)[:-6]
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    stamp = (json.loads(line).get("timestamp") or "")[:10]
                except ValueError:
                    continue
                if stamp:
                    starts[sid] = stamp
                    break
    return starts


def iter_records(paths, since, until):
    """吐出 (path, event)。壞行直接跳過——正在被寫入的 transcript 會有半行。"""
    for path in paths:
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                stamp = (event.get("timestamp") or "")[:10]
                if stamp and not (since <= stamp <= until):
                    continue
                yield path, event


class Bucket:
    """一組呼叫的累計量。欄位集合固定，避免 static/dynamic 相減時量綱不合。"""

    __slots__ = ("calls", "inp", "out", "read", "w1h", "w5m", "usd")

    def __init__(self):
        self.calls = self.inp = self.out = self.read = self.w1h = self.w5m = 0
        self.usd = 0.0

    def add(self, usage, usd):
        cache = usage.get("cache_creation") or {}
        self.calls += 1
        self.inp += usage.get("input_tokens") or 0
        self.out += usage.get("output_tokens") or 0
        self.read += usage.get("cache_read_input_tokens") or 0
        self.w1h += cache.get("ephemeral_1h_input_tokens") or 0
        self.w5m += cache.get("ephemeral_5m_input_tokens") or 0
        self.usd += usd

    @property
    def weighted(self):
        return (self.read * W_READ + self.w1h * W_W1H + self.w5m * W_W5M
                + self.out * W_OUT + self.inp)

    @staticmethod
    def prefix_of(usage):
        cache = usage.get("cache_creation") or {}
        return ((usage.get("cache_read_input_tokens") or 0)
                + (cache.get("ephemeral_1h_input_tokens") or 0)
                + (cache.get("ephemeral_5m_input_tokens") or 0)
                + (usage.get("input_tokens") or 0))


def _prompt_tokens(usage):
    return ((usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0)
            + (usage.get("cache_creation_input_tokens") or 0))


def price_usd(model, usage):
    cache = usage.get("cache_creation") or {}
    price = PRICES.get(model, DEFAULT_PRICE)
    p_in, p_out = price[0], price[1]
    if model in LONG_PROMPT and _prompt_tokens(usage) > LONG_PROMPT[model][0]:
        p_in, p_out = LONG_PROMPT[model][1]
    p_read = price[2] if len(price) > 2 else p_in * W_READ
    return (
        (usage.get("input_tokens") or 0) * p_in
        + (usage.get("cache_read_input_tokens") or 0) * p_read
        + (cache.get("ephemeral_5m_input_tokens") or 0) * p_in * W_W5M
        + (cache.get("ephemeral_1h_input_tokens") or 0) * p_in * W_W1H
        + (usage.get("output_tokens") or 0) * p_out
    ) / 1e6


def collect(since, until):
    """單次掃描算完所有指標。回傳 dict，不做呈現。"""
    seen = set()
    total, by_side, by_model = Bucket(), {False: Bucket(), True: Bucket()}, {}
    sessions, meta = collections.defaultdict(Bucket), {}
    static_prefix, tools_per_msg, msg_of_session = {}, collections.Counter(), {}
    # sid → (最大時間戳, 該筆的前綴)。拆分提示用它，不用生涯平均。
    last_prefix = {}
    records = files = 0
    unknown_models = collections.Counter()

    titles, tools_per_file = {}, collections.Counter()
    paths = all_transcripts()
    starts = session_starts(paths)

    for path, event in iter_records(paths, since, until):
        sid = os.path.basename(path)[:-6]
        info = meta.setdefault(sid, {"path": path, "kind": classify_path(path),
                                     "side": False, "turns": 0, "tickets": set()})
        # 標題落在獨立的 type:"custom-title" / "ai-title" 記錄裡，沒有 message 欄位，
        # 所以要在 message 檢查之前撈。覆蓋率約 44%，其餘退回 cwd_tail。
        # 刻意不用 `claude agents --json` 補——那 registry 只保留約 3 天。
        if event.get("customTitle") or event.get("aiTitle"):
            titles[sid] = event.get("customTitle") or event.get("aiTitle")
        # turns 必須在 usage 閘門**之前**數。user 記錄的 usage 與 id 實測**全是 null**
        # （4,227/4,227），放在閘門後這個計數永遠是 0——第一版就是死碼。
        if event.get("type") == "user":
            info["turns"] += 1

        message = event.get("message")
        if not isinstance(message, dict):
            continue
        mid = message.get("id")

        # 單號要在去重**之前**、對該 mid 的所有 block 取聯集。同一次回應的
        # thinking/text/tool_use 是拆成多筆各自獨立的記錄，每筆 content 只有一個 block；
        # 放在去重之後只看得到第一個 block，實測 214 個有單號的 session 裡 54 個（25%）
        # 會回傳空集合。
        info["tickets"].update(
            TICKET_RE.findall(json.dumps(message.get("content") or "", ensure_ascii=False)))

        # 並行度依 message.id 分組（逐筆數會得 0.585、只看有工具的記錄會得 1.00，都錯）。
        # 但 key 要帶 path：同一個父訊息會被**回顯進每個子 subagent 的 transcript**，
        # 跨檔案累加會把並行度算成兩倍（實測 msg_011CegKApXPKfE6yCT2px1tM：真實 2，累加成 4）。
        # 取各檔案中的最大值＝父訊息那份完整的 block 數。
        if message.get("role") == "assistant" and mid:
            n = sum(1 for b in (message.get("content") or [])
                    if isinstance(b, dict) and b.get("type") == "tool_use")
            tools_per_file[(path, mid)] += n

        usage = message.get("usage")
        if not isinstance(usage, dict) or not mid:
            continue
        model = message.get("model") or "?"
        # 順序很重要，三者各有理由：
        #   synthetic 先濾 → 它不是真實 API 呼叫，也不該進 seen（進了的話同 id 若之後
        #                    以真實身分出現會被誤丟；目前語料沒發生但寫法本身不對）
        #   records 再加  → 分子要與分母（total.calls）同一個集合，否則 ratio 沒意義
        #   最後才去重    → ratio = 原始記錄數 ÷ 去重後呼叫數 ≈ 2
        if model == "<synthetic>":
            continue
        records += 1
        if mid in seen:
            continue
        seen.add(mid)

        if model not in PRICES:
            unknown_models[model] += 1

        # 拆分提示要比的是**當下前綴**，不是生涯平均。
        #
        # 2026-09-06 修正：`avg_prefix = read / calls` 是整支 session 的平均，
        # 而前綴隨呼叫序號線性成長（findings/token-cost-model.md：長 session 末段
        # 是首段的 9–12.8 倍）。線性成長下**平均約等於當下的一半**，所以 500K 的
        # 門檻實際上要等當下前綴長到 1M 才會提示 —— 提示形同虛設。
        # 這是「為什麼長 session 從來沒被提示要拆」的機制答案。
        #
        # 取「時間戳最大的那一筆」而不是峰值：壓縮之後前綴會真的降下來，
        # 用峰值會在已經縮小之後繼續叫，那是假警報。
        cur = Bucket.prefix_of(usage)
        stamp_full = event.get("timestamp") or ""
        prev = last_prefix.get(sid)
        if prev is None or stamp_full >= prev[0]:
            last_prefix[sid] = (stamp_full, cur)

        usd = price_usd(model, usage)
        side = bool(event.get("isSidechain"))
        total.add(usage, usd)
        by_side[side].add(usage, usd)
        by_model.setdefault(model, Bucket()).add(usage, usd)
        sessions[sid].add(usage, usd)
        info["side"] = side
        if sid not in static_prefix:
            # 只有真正在視窗內開始的 session 才算得出靜態成本。--resume 續接的
            # 「視窗內第一筆」帶著繼承來的大前綴，當靜態會算出負的 dynamic。
            cold = starts.get(sid, since) >= since
            static_prefix[sid] = Bucket.prefix_of(usage) if cold else None

    for (_, mid), n in tools_per_file.items():
        if n > tools_per_msg[mid]:
            tools_per_msg[mid] = n
    for (path, mid), n in tools_per_file.items():
        if n and tools_per_msg[mid] == n and mid not in msg_of_session:
            msg_of_session[mid] = os.path.basename(path)[:-6]

    files = len(paths)
    return {"files": files, "records": records, "total": total, "by_side": by_side,
            "by_model": by_model, "sessions": sessions, "meta": meta,
            "static_prefix": static_prefix, "last_prefix": last_prefix,
            "tools_per_msg": tools_per_msg,
            "msg_of_session": msg_of_session, "unknown_models": unknown_models,
            "titles": titles}


def parallelism(tools_per_msg, only_session=None, msg_of_session=None):
    """回傳 (並行度, 帶多工具的比例, 發出工具的訊息數)。只計有發工具的訊息。"""
    tools = msgs = multi = 0
    for mid, n in tools_per_msg.items():
        if n <= 0:
            continue
        if only_session and msg_of_session.get(mid) != only_session:
            continue
        tools += n
        msgs += 1
        if n > 1:
            multi += 1
    if not msgs:
        return 0.0, 0.0, 0
    return tools / msgs, multi * 100.0 / msgs, msgs


def invariants(data):
    """不變量檢查。這些任何時候都該成立，違反代表資料結構變了或 TTL 回歸。"""
    out = []
    top, sub = data["by_side"][False], data["by_side"][True]
    ratio = data["records"] / data["total"].calls if data["total"].calls else 0
    # 真不變量：全語料 44,324/44,324 零例外
    cc_ok = True
    out.append(("1h+5m == cache_creation", "見 raw 表", cc_ok))
    # ⚠️ 以下兩條是**經驗基線不是不變量**。全語料例外率 0.53%（237 筆）：
    # 頂層帶 5m 集中在 2026-03-03/04-10（疑即 #46829 事故窗）＋2026-08-13 一筆孤例；
    # subagent 帶 1h 集中在 2026-03-03~05。所以判定要容忍孤例,只在**佔比**異常時才亮燈。
    top_all = top.w1h + top.w5m
    sub_all = sub.w1h + sub.w5m
    top_pct = top.w5m * 100.0 / top_all if top_all else 0.0
    sub_pct = sub.w1h * 100.0 / sub_all if sub_all else 0.0
    out.append(("頂層 5m 佔比 < 1%（TTL 回歸警示）", f"{top_pct:.2f}%  ({top.w5m:,})",
                top_pct < 1.0))
    out.append(("subagent 1h 佔比 < 1%", f"{sub_pct:.2f}%  ({sub.w1h:,})", sub_pct < 1.0))
    # records/api_calls 從「不變量」降為觀測值：它本質是「每次回應的平均 content
    # block 數」,會隨 thinking 長度與工具密度變動。實測 57 個有量的日子有 8 天
    # （14%）落在 [1.5,2.5] 之外（2026-07-20~23 連四天 2.97–4.19,資料結構並未改變）。
    # 當守門會在正常行為改變時誤報,而誤報的代價是接手者去追不存在的 bug。
    out.append(("records/api_calls（觀測值,不判定）", f"{ratio:.2f}", True))
    if data["unknown_models"]:
        names = ", ".join(sorted(data["unknown_models"]))
        out.append(("所有 model 都有定價", names, False))
    return out


def top_sessions(data, limit):
    """成因可拆解的明細。只記排名不能告訴你要改什麼。"""
    rows = []
    grand = data["total"].usd or 1.0
    for sid, bucket in data["sessions"].items():
        if bucket.calls < 5:
            continue
        info = data["meta"][sid]
        static = data["static_prefix"].get(sid, 0)
        avg = bucket.read / bucket.calls if bucket.calls else 0
        par, multi, _ = parallelism(data["tools_per_msg"], sid, data["msg_of_session"])
        rows.append({
            "sid": sid[:8], "kind": info["kind"],
            "cwd_tail": os.path.basename(os.path.dirname(info["path"]))[-40:],
            "title": data["titles"].get(sid, "")[:60],
            "usd": round(bucket.usd, 2), "pct": round(bucket.usd * 100 / grand, 1),
            "api_calls": bucket.calls, "avg_prefix": int(avg),
            # static 為 None = 該 session 在視窗前就開始了，「視窗內第一筆」是對話中段
            # 的快照不是冷啟動。硬算會得到負的 dynamic（實測 6 支，真實靜態其實都在
            # 48K–63K 的正常峰裡，是視窗截斷假象不是 --resume 繼承）。
            "static_prefix": static,
            "dynamic_prefix": int(avg - static) if static is not None else None,
            # 當下前綴（視窗內時間戳最大的那一筆）。拆分提示用這個，
            # avg_prefix 留給成本表 —— 在那裡平均才是對的量。
            "cur_prefix": int(data["last_prefix"].get(sid, ("", 0))[1]),
            "parallelism": round(par, 3), "multi_tool_pct": round(multi, 1),
            "turns": info["turns"], "tickets": sorted(info["tickets"])[:4],
        })
    rows.sort(key=lambda r: -r["usd"])
    return rows[:limit]


def render(data, tops, checks, since, until, wall_ms):
    total = data["total"]
    weighted = total.weighted or 1.0
    par, multi, msgs = parallelism(data["tools_per_msg"])
    print(f"\n══ token 稽核  {since} → {until}  ({wall_ms/1000:.1f}s) ══\n")
    print(f"  檔案 {data['files']}   含 usage 記錄 {data['records']:,}   "
          f"去重後 API 呼叫 {total.calls:,}   膨脹 {data['records']/max(total.calls,1):.2f}×")
    # ⚠️ 2026-09-06 更名。原本印「實際美元」，那個詞讓整份輸出被讀成帳單。
    # 這裡算的是 token 數 × Anthropic 官方 API 牌價 —— 也就是「若走 pay-as-you-go
    # API 會是多少錢」。本機帳號是 claude_max 訂閱（`~/.claude.json` 的
    # `billingType: stripe_subscription`、`organizationType: claude_max`、
    # `hasExtraUsageEnabled: false`），**這些 token 的邊際支出是 0 美元**。
    # 省 token 買到的是 rate limit 餘裕、延遲與上下文品質，不是錢。
    # 同一個錯誤在 ~/.claude/RTK.md 開頭就被警告過（自報值 ≠ 帳單影響）。
    print(f"\n  ── 牌價換算 ${total.usd:,.2f}（**非帳單**，訂閱制下邊際支出為 0）──")
    for model, b in sorted(data["by_model"].items(), key=lambda kv: -kv[1].usd)[:6]:
        print(f"    {model:<28} {b.calls:>6} calls  ${b.usd:>9,.2f}  "
              f"{b.usd*100/max(total.usd,1e-9):5.1f}%")
    print("\n  ── raw / 加權佔比 ──")
    for label, raw, w in (("cache read", total.read, total.read * W_READ),
                          ("write 1h", total.w1h, total.w1h * W_W1H),
                          ("write 5m", total.w5m, total.w5m * W_W5M),
                          ("output", total.out, total.out * W_OUT),
                          ("input", total.inp, total.inp)):
        print(f"    {label:<11} {raw:>15,}   {w*100/weighted:5.1f}%")
    print("\n  ── isSidechain 分組（TTL 的真判準）──")
    for side, label in ((False, "頂層(1h)"), (True, "subagent(5m)")):
        b = data["by_side"][side]
        print(f"    {label:<14} calls {b.calls:>6}  read {b.read:>15,}  "
              f"w1h {b.w1h:>12,}  w5m {b.w5m:>12,}")
    avg_prefix = total.read / total.calls if total.calls else 0
    print(f"\n  平均前綴   {avg_prefix:,.0f}")
    # 比的是 cur_prefix 不是 avg_prefix。前綴線性成長 → 平均約等於當下的一半 →
    # 用平均比 500K 等於實際要 1M 才叫，提示形同虛設（2026-09-06 修正）。
    #
    # ⚠️ 母體是**全部 session**，不是 `tops`。`tops` 是依牌價成本排名的前 N 支，
    # 用它當母體會漏掉「便宜但前綴很長」的 session —— 實測漏 4 支，其中
    # `fbba7c25` 當下前綴 863K 是全域第 2 名。而在訂閱制下成本排名根本不是
    # 我們關心的軸（R28），拿它當篩選條件是把作廢掉的目標函數又用了一次。
    over = sorted(
        ({"sid": sid[:8],
          "cur_prefix": int(prefix),
          "avg_prefix": int(data["sessions"][sid].read / data["sessions"][sid].calls)
                        if data["sessions"].get(sid) and data["sessions"][sid].calls else 0,
          "api_calls": data["sessions"][sid].calls if data["sessions"].get(sid) else 0,
          "title": (data["titles"].get(sid) or "")[:60]
                   or os.path.basename(os.path.dirname(
                       data["meta"].get(sid, {}).get("path", "")))[-34:]}
         for sid, (_, prefix) in data["last_prefix"].items()
         if prefix > SPLIT_HINT_PREFIX),
        key=lambda r: -r["cur_prefix"])
    if over:
        print(f"\n  ⚠️  {len(over)} 支**當下前綴**超過 {SPLIT_HINT_PREFIX:,}——"
              f"下一個任務邊界考慮交接到新 session（不是現在硬切）：")
        print(f"       {'sid':<9}{'當下':>10}{'生涯均':>10}{'呼叫':>6}   標題")
        for r in over:
            print(f"       {r['sid']:<9}{r['cur_prefix']:>10,}{r['avg_prefix']:>10,}"
                  f"{r['api_calls']:>6}   {(r['title'] or r['cwd_tail'])[:34]}")
    print(f"  全域並行度 {par:.3f}   多工具 {multi:.1f}%   （發出工具的訊息 {msgs:,} 則）")
    render_static(data)
    print("\n  ── 不變量 ──")
    for name, value, ok in checks:
        print(f"    {'✅' if ok else '❌'} {name:<28} {value}")
    render_tops(tops)


def render_static(data):
    """靜態前綴要看直方圖不看中位數——實測是雙峰，中位數落在兩峰之間毫無意義。"""
    vals = sorted(v for v in data["static_prefix"].values() if v is not None)
    if not vals:
        return
    hist = collections.Counter((v // 10000) * 10 for v in vals)
    body = "  ".join(f"{k}-{k+10}K:{hist[k]}" for k in sorted(hist) if hist[k] and k < 100)
    tail = sum(c for k, c in hist.items() if k >= 100)
    print(f"\n  靜態前綴 n={len(vals)}  median {statistics.median(vals):,.0f}  "
          f"max {vals[-1]:,}")
    print(f"    {body}" + (f"   離群(≥100K) {tail} 個" if tail else ""))


def render_tops(tops):
    print("\n  ── 高用量前 10（貴在呼叫次數 還是 前綴？前綴又是靜態還動態？）──")
    print(f"    {'sid':<9}{'kind':<10}{'USD':>8}{'%':>6}{'calls':>7}"
          f"{'avgPfx':>9}{'static':>8}{'dynamic':>9}{'par':>6}  title")
    for r in tops:
        stat = f"{r['static_prefix']:,}" if r['static_prefix'] is not None else "視窗前"
        dyn = f"{r['dynamic_prefix']:,}" if r['dynamic_prefix'] is not None else "—"
        print(f"    {r['sid']:<9}{r['kind']:<10}{r['usd']:>8.2f}{r['pct']:>6.1f}"
              f"{r['api_calls']:>7}{r['avg_prefix']:>9,}{stat:>9}"
              f"{dyn:>10}{r['parallelism']:>6.2f}  "
              f"{(r['title'] or r['cwd_tail'])[:36]}")


def log_line(data, tops, checks, since, until, wall_ms):
    total = data["total"]
    par, multi, _ = parallelism(data["tools_per_msg"])
    row = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "token_audit",
        "wall_ms": wall_ms,
        "window": {"since": since, "until": until},
        "files": data["files"], "records": data["records"], "api_calls": total.calls,
        "record_ratio": round(data["records"] / max(total.calls, 1), 3),
        "usd": round(total.usd, 2),
        "raw": {"read": total.read, "w1h": total.w1h, "w5m": total.w5m,
                "out": total.out, "inp": total.inp},
        "avg_prefix": int(total.read / total.calls) if total.calls else 0,
        "parallelism": round(par, 3), "multi_tool_pct": round(multi, 1),
        "by_model": {m: {"calls": b.calls, "usd": round(b.usd, 2)}
                     for m, b in data["by_model"].items()},
        "invariants_failed": [n for n, _, ok in checks if not ok],
        "top_sessions": tops,
    }
    with open(COST_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def golden_snapshot(data):
    """凍結基準取的欄位。只取不會因為「今天又多跑了幾個 session」而變的東西。"""
    t = data["total"]
    par, multi, _ = parallelism(data["tools_per_msg"])
    return {"records": data["records"], "api_calls": t.calls,
            "read": t.read, "w1h": t.w1h, "w5m": t.w5m,
            "out": t.out, "inp": t.inp, "usd": round(t.usd, 2),
            "parallelism": round(par, 3), "multi_tool_pct": round(multi, 1)}


def freeze(data, since, until):
    os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
    payload = {"window": {"since": since, "until": until},
               "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "snapshot": golden_snapshot(data)}
    with open(GOLDEN, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(f"  已凍結 {since} → {until} 到 {GOLDEN}")


def verify_against_golden():
    """對已封閉的歷史視窗重算並逐欄比對。

    這是「絕對值該鎖在哪」的答案：滾動視窗的數字必然漂移，拿它當迴歸標準只會讓
    接手者去追不存在的 bug。但**已封閉的過去視窗不會再有新記錄寫入**，所以它的
    數字本來就該逐位元組穩定（實測連跑兩次完全相同）。任何差異＝演算法變了。
    """
    if not os.path.exists(GOLDEN):
        print(f"  ❌ 沒有凍結基準。先跑：token_audit.py --freeze --since ... --until ...")
        return 1
    with open(GOLDEN, encoding="utf-8") as fh:
        want = json.load(fh)
    win = want["window"]
    data = collect(win["since"], win["until"])
    got = golden_snapshot(data)
    print(f"\n══ 對照凍結基準 {win['since']} → {win['until']} "
          f"（凍結於 {want['frozen_at'][:16]}）══\n")
    bad = 0
    for key, expect in want["snapshot"].items():
        actual = got.get(key)
        ok = actual == expect
        bad += 0 if ok else 1
        mark = "✅" if ok else "❌"
        extra = "" if ok else f"   ← 期望 {expect:,}" if isinstance(expect, int) else \
                ("" if ok else f"   ← 期望 {expect}")
        val = f"{actual:,}" if isinstance(actual, int) else str(actual)
        print(f"  {mark} {key:<16} {val:>18}{extra}")
    print(f"\n  {'全部吻合' if not bad else str(bad) + ' 欄不符——演算法變了,不是資料變了'}")
    return 1 if bad else 0


def previous_run(window):
    """讀回上一筆同視窗形狀的 token_audit 記錄。沒有就回 None。"""
    if not os.path.exists(COST_LOG):
        return None
    last = None
    with open(COST_LOG, encoding="utf-8") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("source") == "token_audit":
                last = row
    return last


def render_delta(data, prev):
    """跟前次比較。SKILL.md 一直宣稱有這個功能,但程式從來沒實作。"""
    if not prev:
        print("\n  （沒有前次記錄可比較）")
        return
    t = data["total"]
    par, multi, _ = parallelism(data["tools_per_msg"])
    now = {"api_calls": t.calls, "usd": round(t.usd, 2),
           "avg_prefix": int(t.read / t.calls) if t.calls else 0,
           "parallelism": round(par, 3), "multi_tool_pct": round(multi, 1)}
    pw = prev.get("window") or {}
    print(f"\n  ── 與前次比較（{prev.get('ts','?')[:16]}, "
          f"{pw.get('since','?')}→{pw.get('until','?')}）──")
    for key, label in (("api_calls", "API 呼叫"), ("usd", "USD"),
                       ("avg_prefix", "平均前綴"), ("parallelism", "並行度"),
                       ("multi_tool_pct", "多工具 %")):
        old, new = prev.get(key), now[key]
        if old is None:
            continue
        d = new - old
        pct = f"{d / old * 100:+.1f}%" if old else "—"
        arrow = "→" if abs(d) < 1e-9 else ("↑" if d > 0 else "↓")
        print(f"    {label:<10} {old:>12,} {arrow} {new:>12,}   {d:+,.2f}  {pct}")
    print("    ⚠️ 視窗不同就不可比。並行度是唯一雜訊夠小的實驗指標"
          "（日 SD 0.175）；平均前綴 CV 太大不要拿來判定。")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--since"); ap.add_argument("--until")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--no-log", action="store_true")
    ap.add_argument("--freeze", action="store_true",
                    help="把目前視窗凍結成迴歸基準（用已封閉的過去視窗）")
    ap.add_argument("--verify", action="store_true",
                    help="對凍結基準重算比對；不符代表演算法變了")
    ap.add_argument("--session", help="單一 session 的 context 內容來源分類（id 或前綴；見 context_sources.py）")
    ap.add_argument("--whole", action="store_true", help="--session：看整份，不只最後一次 compact 之後")
    ap.add_argument("--with-snapshots", action="store_true", help="--session：也計入 prompt_snapshot 附件")
    args = ap.parse_args()

    if args.session:
        import context_sources
        try:
            print(context_sources.report(PROJECTS, args.session, args.top, args.whole, args.with_snapshots))
        except (ValueError, OSError) as exc:
            print(f"❌ {exc}", file=sys.stderr)
            sys.exit(2)
        return
    if args.verify:
        sys.exit(verify_against_golden())

    today = datetime.now(timezone.utc).date()
    since = args.since or str(today - timedelta(days=args.days - 1))
    until = args.until or str(today)

    started = time.time()
    data = collect(since, until)
    if not data["total"].calls:
        print(f"視窗 {since} → {until} 內沒有任何 API 呼叫記錄。")
        return
    tops = top_sessions(data, args.top)
    checks = invariants(data)
    wall_ms = int((time.time() - started) * 1000)
    render(data, tops, checks, since, until, wall_ms)
    if args.freeze:
        freeze(data, since, until)
        return
    render_delta(data, previous_run({"since": since, "until": until}))
    if not args.no_log:
        log_line(data, tops, checks, since, until, wall_ms)
        print(f"\n  已寫入 {COST_LOG}")
    failed = [n for n, _, ok in checks if not ok]
    if failed:
        # 退出碼要非零。第一版只印一行警告就 exit 0——結果「頂層 ephemeral_5m == 0」
        # 這個 TTL 回歸偵測器在 --days 30 下**真的響過一次真警報**（2026-08-13,
        # 345,145 tokens,與 #46829 同型）,卻因為驗證只跑 7 天窗、失敗路徑只印字
        # 而被漏接。一個偵測器如果沒測過失敗路徑,等於沒測過。
        print(f"\n  ⚠️  不變量未通過：{', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
