"""輪詢節奏（DESIGN-worker-task-model §5.7 第 8 點；Leon 決策 37d70c8b0072：不改 webhook，改進輪詢）。純函式。

- **適應式間隔**：
  - 上一輪有新動態 → 下一輪用 FAST_S（2 分，等於面板允許的最小間隔）；
  - 沒有新動態 → 間隔加倍，直到使用者設定的 interval_s（**它是上限**，預設 10 分）。
  - 安靜時的成本跟今天一樣，只有「剛有人回話」時才會跑快一點。
  - `adaptive: false` 時就固定用 interval_s，跟以前一樣。
- **429**：ClickUp 每個 token 每分鐘 100 次（Free／Unlimited／Business）。
  - 超過會回 429，並帶 `X-RateLimit-Reset`（Unix 秒）；有的只帶 `Retry-After`（秒）。
  - 回 429 之後到重設時間之前一律不打，下一輪排在重設時間之後。
- GitHub 已經在用 `If-None-Match`（tracking_sources.GitHubCLI），通知則照 `X-Poll-Interval`（tracking_notify），這裡不重做。
"""
FAST_S = 120
DEFAULT_BACKOFF_S = 60
MAX_BACKOFF_S = 3600


def next_interval(prev, base, fresh, adaptive=True):
    base = max(1, int(base))
    if not adaptive:
        return base
    if fresh:
        return min(FAST_S, base)
    return min(base, max(FAST_S, int(prev or base) * 2))


def retry_at(headers, now):
    """429 的標頭 → 可以再打的時間（epoch 秒）。讀不懂就退 DEFAULT_BACKOFF_S；最多等 MAX_BACKOFF_S（標頭不可信）。"""
    headers = headers or {}
    get = headers.get if hasattr(headers, "get") else (lambda _k: None)
    for key in ("X-RateLimit-Reset", "x-ratelimit-reset"):
        try:
            reset = int(float(get(key)))
        except (TypeError, ValueError):
            continue
        if reset > now:
            return min(reset, now + MAX_BACKOFF_S)
    try:
        after = int(float(get("Retry-After")))
        if after > 0:
            return now + min(after, MAX_BACKOFF_S)
    except (TypeError, ValueError):
        pass
    return now + DEFAULT_BACKOFF_S


def next_at(now, interval, blocked_until=0):
    return max(now + interval, blocked_until or 0)
