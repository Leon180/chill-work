#!/usr/bin/env python3
"""ClickUp 異動鏡像：把 ClickUp 子樹攤成檔案，用 git 當 diff 引擎。

為什麼是這個形狀，見 CLICKUP-WATCH.md：
- ClickUp 的 id 穩定（留言被改寫後 id 不變）⇒ 不需要 tree-diff 演算法，
  按 id 建索引後 diff 就退化成「id 集合差」+「同 id 文字差」。
- `date_updated` 是會說謊的彙總值（8 種操作只有 3 種會推進）⇒ 不能靠它剪枝，
  追蹤集內一律全量重抓、全量比對。
- 每個節點一個檔 ⇒ git 天生就給新增／刪除／修改三種，外加歷史與 delta 壓縮。

抓取層不在這裡：MCP 工具只有 agent 叫得動，本機沒有 ClickUp API token。
流程是 agent 呼叫 MCP → 把原始回應寫進 --raw 目錄 → 本腳本負責其餘全部。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

# 從快照剔除的欄位。理由分三類，都在 CLICKUP-WATCH.md 有實測依據：
# 1. 會說謊：subtasks_count 在子任務存在時仍回 0（懶算欄位，需 include 才計算）
# 2. 衍生值：status_color 由 status 決定，重複記錄只會製造雜訊
# 3. 高頻churn：time_spent / watchers_count 與規格無關，每輪都可能變
VOLATILE_TASK_FIELDS = frozenset({
    "subtasks_count",
    "checklists_count",
    "dependencies_count",
    "linked_tasks_count",
    "attachments_count",
    "custom_fields_count",
    "watchers_count",
    "status_color",
    "time_spent",
    # 內容另外存成 .md，留在 json 裡會讓同一份文字出現兩次
    "markdown_description",
    "text_content",
})

RAW_KINDS = ("task", "comments", "replies", "docpages", "list")


class MirrorError(Exception):
    """輸入資料不符預期時丟出，一律帶上是哪個檔案。"""


# --------------------------------------------------------------------------
# 純函式：把 payload 轉成檔案內容
# --------------------------------------------------------------------------

def render_front_matter(fields: dict[str, object]) -> str:
    """把 metadata 轉成穩定排序的 front matter。

    排序是必要的：ClickUp 的回傳欄位順序沒有保證，不排序會每輪都產生假 diff。
    """
    lines = [f"{key}: {fields[key]}" for key in sorted(fields)]
    return "---\n" + "\n".join(lines) + "\n---\n"


def render_task_json(task: dict) -> str:
    kept = {k: v for k, v in task.items() if k not in VOLATILE_TASK_FIELDS}
    return json.dumps(kept, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_comment(comment: dict) -> str:
    user = comment.get("user") or {}
    front = {
        "id": comment.get("id", ""),
        "user": f"{user.get('username', '?')} ({user.get('id', '?')})",
        "date": comment.get("date", ""),
        "reply_count": comment.get("reply_count", 0),
        "resolved": comment.get("resolved", False),
    }
    return render_front_matter(front) + "\n" + (comment.get("comment_text") or "")


def render_doc_page(page: dict) -> str:
    front = {
        "page_id": page.get("id", ""),
        "doc_id": page.get("doc_id", ""),
        "name": page.get("name", ""),
        "date_updated": page.get("date_updated", ""),
        "date_edited": page.get("date_edited", ""),
        "edited_by": page.get("edited_by", ""),
    }
    return render_front_matter(front) + "\n" + (page.get("content") or "")


def render_list_index(payload: dict) -> str:
    """只留有序 id 清單。list 層的用途是偵測新增/移除/排序變化，不是存內容。"""
    tasks = payload.get("tasks") or []
    index = [{"id": t.get("id"), "name": t.get("name"), "status": t.get("status")}
             for t in tasks]
    return json.dumps(index, ensure_ascii=False, indent=2) + "\n"


# --------------------------------------------------------------------------
# IO
# --------------------------------------------------------------------------

def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def prune_dir(directory: Path, keep: set[str]) -> list[Path]:
    """刪掉 keep 以外的項目，回傳被刪的路徑。

    這就是「偵測刪除」的機制：payload 沒有的節點在鏡像裡消失，git 記成 D。
    只有在該層的 payload 存在（＝這層是權威的）時才可以呼叫。
    """
    if not directory.is_dir():
        return []
    removed = []
    for child in sorted(directory.iterdir()):
        if child.name in keep:
            continue
        removed.append(child)
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    return removed


def load_raw(raw_dir: Path) -> list[tuple[str, list[str], dict]]:
    """讀 --raw 目錄，回傳 (kind, id_parts, payload)。

    檔名約定：<kind>.<id>[.<id2>].json
      task.<task_id>.json          clickup_get_task
      comments.<task_id>.json      clickup_get_task_comments
      replies.<task_id>.<cid>.json clickup_get_threaded_comments
      docpages.<doc_id>.json       clickup_get_document_pages
      list.<list_id>.json          clickup_filter_tasks
    """
    if not raw_dir.is_dir():
        raise MirrorError(f"raw 目錄不存在：{raw_dir}")
    items = []
    for path in sorted(raw_dir.glob("*.json")):
        parts = path.stem.split(".")
        kind = parts[0]
        if kind not in RAW_KINDS:
            raise MirrorError(f"{path.name}：未知的 kind {kind!r}，只接受 {RAW_KINDS}")
        if len(parts) < 2:
            raise MirrorError(f"{path.name}：檔名缺少 id 段")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise MirrorError(f"{path.name}：JSON 解析失敗：{exc}") from exc
        items.append((kind, parts[1:], payload))
    return items


# --------------------------------------------------------------------------
# materialize：payload → 鏡像檔案
# --------------------------------------------------------------------------

def materialize_task(root: Path, task_id: str, payload: dict) -> None:
    base = root / "tasks" / task_id
    write_text(base / "task.json", render_task_json(payload))
    write_text(base / "description.md", (payload.get("markdown_description") or "") + "\n")


def materialize_comments(root: Path, task_id: str, payload: dict) -> list[Path]:
    comments = payload.get("comments")
    if comments is None:
        raise MirrorError(f"comments.{task_id}：payload 缺少 'comments'")
    base = root / "tasks" / task_id / "comments"
    keep: set[str] = set()
    for comment in comments:
        cid = str(comment.get("id") or "")
        if not cid:
            raise MirrorError(f"comments.{task_id}：有一則留言缺少 id")
        write_text(base / f"{cid}.md", render_comment(comment))
        keep.add(f"{cid}.md")
        keep.add(f"{cid}.replies")  # 回覆目錄由 replies.* 自己管，這層不要誤刪
    return prune_dir(base, keep)


def materialize_replies(root: Path, task_id: str, comment_id: str,
                        payload: dict) -> list[Path]:
    replies = payload.get("comments")
    if replies is None:
        raise MirrorError(f"replies.{task_id}.{comment_id}：payload 缺少 'comments'")
    base = root / "tasks" / task_id / "comments" / f"{comment_id}.replies"
    keep = set()
    for reply in replies:
        rid = str(reply.get("id") or "")
        if not rid:
            raise MirrorError(f"replies.{task_id}.{comment_id}：有一則回覆缺少 id")
        write_text(base / f"{rid}.md", render_comment(reply))
        keep.add(f"{rid}.md")
    return prune_dir(base, keep)


def materialize_doc_pages(root: Path, doc_id: str, payload: dict) -> list[Path]:
    pages = payload.get("pages")
    if pages is None:
        raise MirrorError(f"docpages.{doc_id}：payload 缺少 'pages'")
    base = root / "docs" / doc_id / "pages"
    keep = set()
    for page in pages:
        pid = str(page.get("id") or "")
        if not pid:
            raise MirrorError(f"docpages.{doc_id}：有一頁缺少 id")
        write_text(base / f"{pid}.md", render_doc_page(page))
        keep.add(f"{pid}.md")
    return prune_dir(base, keep)


def materialize(root: Path, items: list[tuple[str, list[str], dict]]) -> dict[str, int]:
    """先跑 task/list，再跑 comments，最後 replies——順序決定 prune 的正確性。"""
    order = {"task": 0, "list": 0, "docpages": 1, "comments": 2, "replies": 3}
    stats = {"written": 0, "pruned": 0}
    for kind, ids, payload in sorted(items, key=lambda it: order[it[0]]):
        pruned: list[Path] = []
        if kind == "task":
            materialize_task(root, ids[0], payload)
        elif kind == "list":
            write_text(root / "lists" / f"{ids[0]}.json", render_list_index(payload))
        elif kind == "comments":
            pruned = materialize_comments(root, ids[0], payload)
        elif kind == "replies":
            if len(ids) != 2:
                raise MirrorError("replies.* 檔名要帶兩個 id：replies.<task_id>.<comment_id>")
            pruned = materialize_replies(root, ids[0], ids[1], payload)
        elif kind == "docpages":
            pruned = materialize_doc_pages(root, ids[0], payload)
        stats["written"] += 1
        stats["pruned"] += len(pruned)
    return stats


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------

def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, check=False,
    )
    if check and result.returncode != 0:
        raise MirrorError(f"git {' '.join(args)} 失敗（rc={result.returncode}）："
                          f"{result.stderr.strip()}")
    return result.stdout


def ensure_repo(root: Path) -> None:
    if (root / ".git").is_dir():
        return
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    git(root, "commit", "-q", "--allow-empty", "-m", "chore: 鏡像初始化（空基準）")


CHANGE_LABEL = {"A": "新增", "M": "修改", "D": "刪除", "R": "改名"}
CHANGE_KEY = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed"}

# report --json 的 diff 上限。存在的理由是這整個設計的前提：
# 內容要留在磁碟、只有 delta 進 context。一頁被整份改寫的 doc 可以有數萬字，
# 不設上限的話 --json 會把我們想避免的東西原封不動塞回去。
DEFAULT_MAX_DIFF_BYTES = 4000


def classify_path(rel: str) -> dict[str, str]:
    """把鏡像路徑還原成它代表的 ClickUp 節點。"""
    parts = rel.split("/")
    if parts[0] == "lists":
        return {"kind": "list_index", "list_id": Path(parts[-1]).stem}
    if parts[0] == "docs" and len(parts) == 4:
        return {"kind": "doc_page", "doc_id": parts[1], "page_id": Path(parts[3]).stem}
    if parts[0] != "tasks" or len(parts) < 3:
        return {"kind": "unknown"}
    task_id = parts[1]
    if parts[2] == "task.json":
        return {"kind": "task_fields", "task_id": task_id}
    if parts[2] == "description.md":
        return {"kind": "task_description", "task_id": task_id}
    if parts[2] == "comments" and len(parts) == 4:
        return {"kind": "comment", "task_id": task_id,
                "comment_id": Path(parts[3]).stem}
    if parts[2] == "comments" and len(parts) == 5:
        return {"kind": "reply", "task_id": task_id,
                "comment_id": parts[3].removesuffix(".replies"),
                "reply_id": Path(parts[4]).stem}
    return {"kind": "unknown"}


def describe_path(rel: str) -> str:
    node = classify_path(rel)
    label = {
        "list_index": lambda n: f"清單 {n['list_id']} 的成員/排序",
        "task_fields": lambda n: f"單 {n['task_id']} 的欄位",
        "task_description": lambda n: f"單 {n['task_id']} 的描述",
        "comment": lambda n: f"單 {n['task_id']} 的留言 {n['comment_id']}",
        "reply": lambda n: (f"單 {n['task_id']} 留言 {n['comment_id']} 的 "
                            f"thread 回覆 {n['reply_id']}"),
        "doc_page": lambda n: f"文件 {n['doc_id']} 的分頁 {n['page_id']}",
    }.get(node["kind"])
    return label(node) if label else rel


def read_front_matter(root: Path, rel: str) -> dict[str, str]:
    """讀出節點現值的 front matter，讓面板能直接顯示「誰改的」。"""
    path = root / rel
    if not path.is_file() or path.suffix != ".md":
        return {}
    fields: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---":
        return {}
    for line in lines[1:]:
        if line == "---":
            break
        key, _, value = line.partition(": ")
        fields[key] = value
    return fields


def collect_changes(root: Path, base: str, max_diff_bytes: int) -> list[dict]:
    rows = [line.split("\t") for line in
            git(root, "diff", "--name-status", base).splitlines() if line]
    changes = []
    for row in rows:
        status, rel = row[0][0], row[-1]
        entry = {**classify_path(rel), "change": CHANGE_KEY.get(status, status),
                 "path": rel, "summary": describe_path(rel)}
        if status != "D":
            entry["meta"] = read_front_matter(root, rel)
            raw = git(root, "diff", base, "--", rel)
            entry["diff"] = raw[:max_diff_bytes]
            entry["diff_truncated"] = len(raw) > max_diff_bytes
        changes.append(entry)
    return changes


def cmd_report(root: Path, base: str, show_diff: bool,
               as_json: bool, max_diff_bytes: int) -> int:
    changes = collect_changes(root, base, max_diff_bytes if (as_json or show_diff) else 0)
    if as_json:
        tally: dict[str, int] = {}
        for item in changes:
            tally[item["change"]] = tally.get(item["change"], 0) + 1
        print(json.dumps({"base": base, "head": git(root, "rev-parse", "HEAD").strip(),
                          "summary": tally, "changes": changes},
                         ensure_ascii=False, indent=2))
        return 0
    if not changes:
        print("沒有異動。")
        return 0
    print(f"相對於 {base} 的異動（{len(changes)} 個節點）：\n")
    for item in changes:
        mark = {"added": "A", "modified": "M", "deleted": "D"}.get(item["change"], "?")
        print(f"  [{CHANGE_LABEL.get(mark, mark)}] {item['summary']}")
        if show_diff and item.get("diff"):
            print(item["diff"])
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_ingest(root: Path, raw_dir: Path) -> int:
    ensure_repo(root)
    stats = materialize(root, load_raw(raw_dir))
    print(f"已寫入 {stats['written']} 份 payload，剪除 {stats['pruned']} 個消失的節點。")
    return 0


def cmd_commit(root: Path, message: str) -> int:
    ensure_repo(root)
    git(root, "add", "-A")
    if not git(root, "status", "--porcelain").strip():
        print("工作區乾淨，沒有東西要 commit。")
        return 0
    git(root, "commit", "-q", "-m", message)
    print(git(root, "log", "--oneline", "-1").strip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ClickUp 異動鏡像（git 當 diff 引擎）")
    parser.add_argument("--root", type=Path, required=True, help="鏡像 git repo 路徑")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="把 --raw 目錄的 MCP 原始回應攤進鏡像")
    ingest.add_argument("--raw", type=Path, required=True)

    commit = sub.add_parser("commit", help="把當前鏡像狀態 commit 成一個快照")
    commit.add_argument("-m", "--message", default="snapshot")

    report = sub.add_parser("report", help="印出相對於某個基準的異動")
    report.add_argument("--base", default="HEAD~1")
    report.add_argument("--diff", action="store_true", help="連同文字差一起印")
    report.add_argument("--json", action="store_true",
                        help="輸出結構化 JSON（面板用；一定會帶 diff）")
    report.add_argument("--max-diff-bytes", type=int, default=DEFAULT_MAX_DIFF_BYTES,
                        help=f"每個節點的 diff 上限（預設 {DEFAULT_MAX_DIFF_BYTES}）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "ingest":
            return cmd_ingest(args.root, args.raw)
        if args.command == "commit":
            return cmd_commit(args.root, args.message)
        if args.command == "report":
            return cmd_report(args.root, args.base, args.diff,
                              args.json, args.max_diff_bytes)
    except MirrorError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
