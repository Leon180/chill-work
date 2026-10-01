"""任務自動追蹤：一個目標的「抓 → 正規化成樹 → 跟上一版比 → 事件」。

引擎（tracking.py）負責排程、綁定、存檔與 API；這裡只處理單一目標，方便測試與實測共用。

## 去重鍵

    <目標 id>:v<新版本號>:<樹裡的路徑>:<事件種類>
    例：cu:86abc1234:v7:comments/9018/replies/9020:reply
        gh:example-org/example-repo#7199:v3:ci:ci

版本號只在根雜湊變了才 +1，所以「同一次變更」不論被算幾次（例：存檔中斷後重跑）都得到同一把鍵；
而「A → B → A → B」這種來回，第二次的 B 是新的版本號，會再提示一次。引擎另外記「看過的鍵」擋重複。
"""
import tracking_sources as src
import tracking_tree as tree_mod


def fetch_tree(target, cu, gh, repo, prev_tree, meta, deep):
    """抓一個目標並正規化。回 (tree, 新的 meta 片段)。ClickUp 沒有 ETag；GitHub 帶 ETag 與精簡 body 快取。"""
    if target["source"] == "clickup":
        snap = src.fetch_clickup(cu, target["ref"], prev_tree, deep)
        tree = tree_mod.clickup_tree(snap["task"], snap["comments"], snap["replies"], prev_tree,
                                     window_complete=snap["window_complete"])
        return tree, {}
    repo = target.get("repo") or repo            # 通知／釘選的目標可能在別的 repo
    snap = src.fetch_github(gh, repo, target["ref"], target["kind"], meta.get("etags"), meta.get("cache"))
    tree = tree_mod.github_tree(target["kind"], snap["main"], snap["comments"], snap["reviews"], snap["checks"])
    # ETag 與精簡 body **一起**存、只在整個目標都成功時存：否則某個端點回了 200、下一個端點失敗，
    # 存下的 ETag 會讓那個 200 的內容下一輪變成 304 而永遠不被比對
    return tree, {"etags": snap["etags"], "cache": snap["cache"]}


def link_for(target, repo, path):
    parts = path.split("/") if path else []
    url = target["url"]
    if target["source"] == "clickup":
        return f"{url}?comment={parts[1]}" if len(parts) >= 2 and parts[0] == "comments" else url
    n = target["ref"]
    repo = target.get("repo") or repo
    kind = "pull" if target["kind"] == "pr" else "issues"
    if len(parts) >= 2 and parts[0] == "comments":
        return f"https://github.com/{repo}/{kind}/{n}#issuecomment-{parts[1]}"
    if len(parts) >= 2 and parts[0] == "reviews":
        return f"https://github.com/{repo}/pull/{n}#pullrequestreview-{parts[1]}"
    if parts and parts[0] == "ci":
        return f"https://github.com/{repo}/pull/{n}/checks"
    return url


def compare(tid, target, repo, prev_tree, tree, version, self_names, since=None):
    """跟上一版比。回 (changes 摘要, 事件清單)。

    prev_tree 為 None（新目標、建基準線）時：
      - since 是 None → 不提示（第一次開啟追蹤時走這條，不把舊留言灌進來）
      - since 是 session 開始時間 → 把那之後建立的留言／串內回覆／review 補列成事件（標 backfill）
    """
    if prev_tree is None:
        raw = tree_mod.backfill(tree, since) if since else []
        backfilled = True
    else:
        raw = tree_mod.events_from(tree_mod.diff(prev_tree, tree), prev_tree, tree)
        backfilled = False
    title = ((tree.get("task") or {}).get("title") or "")[:120]
    mine = {n.lower() for n in self_names if n}
    evs = []
    for e in raw:
        evs.append({**e, "key": f"{tid}:v{version}:{e['path']}:{e['kind']}", "label": target["label"],
                    "url": target["url"], "title": title, "source": target["source"],
                    "link": link_for(target, repo, e["path"]), "backfill": backfilled,
                    "self": bool(e["author"]) and e["author"].lower() in mine})
    summary = [f"{e['head']}" + (f"（{e['author']}）" if e["author"] else "") for e in raw][:20]
    if backfilled:
        summary = ["建立基準線" + (f"（補列 {len(raw)} 則 session 開始後的留言）" if raw else "")]
    return summary, evs


def stability(target, make_clients, repo):
    """對照組：同一個目標連抓兩次（都是深抓、不帶 ETag），正規化後的根雜湊必須相同。

    不相同就代表樹裡還有每次抓都會變的欄位沒剔掉——回傳差在哪些路徑，讓人知道要剔什麼。
    """
    trees, calls = [], 0
    for _ in range(2):
        cu, gh = make_clients()
        tree, _ = fetch_tree(target, cu, gh, repo, None, {}, deep=True)
        trees.append(tree)
        calls += len((cu.meter if cu else [])) + len(gh.meter)
    diffs = ["/".join(str(p) for p in path) for _, path, _, _ in tree_mod.diff(trees[0], trees[1])]
    return {"id": None, "label": target["label"], "stable": not diffs, "diffs": diffs[:12],
            "root": tree_mod.root_hash(trees[0])[:12], "calls": calls}
