#!/usr/bin/env python3
"""mirror.py 的端到端測試。

刻意只測 `date_updated` 偵測不到的那幾類異動（CLICKUP-XWATCH.md Q9 實測）：
留言內文改寫、留言刪除、thread 回覆刪除、doc page 內容變更。
這幾類是整個設計存在的理由，測不到就等於工具沒用。

payload 形狀取自本次 session 真實的 MCP 回應，不是憑空捏的。
"""

from __future__ import annotations

import json
import shutil
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import mirror

TASK_ID = "86aaaaaa1"
COMMENT_A = "90000000000001"
COMMENT_B = "90000000000002"
REPLY_R = "90000000000003"
DOC_ID = "rdfpf-30198"
PAGE_ID = "rdfpf-13678"


def task_payload(description: str) -> dict:
    return {
        "id": TASK_ID, "custom_id": None, "name": "[PROBE] fixture",
        "markdown_description": description, "text_content": description,
        "status": "Open", "status_color": "#87909e",
        "date_created": "1788764112560", "date_updated": "1788764141537",
        "creator": {"id": 00000000, "username": "Leon Li"},
        "list": {"id": "100000001", "name": "Ready to Release"},
        # 會說謊的欄位，必須被剔除：子任務存在時它仍回 0
        "subtasks_count": 0, "watchers_count": 1, "time_spent": 0,
    }


def comment(cid: str, text: str, reply_count: int = 0) -> dict:
    return {
        "id": cid, "comment_text": text,
        "user": {"id": 00000000, "username": "Leon Li"},
        "date": "1788764141537", "assignee": None, "assigned_by": None,
        "reply_count": reply_count,
    }


def doc_payload(content: str, date_updated: str) -> dict:
    return {"pages": [{
        "id": PAGE_ID, "doc_id": DOC_ID, "workspace_id": 00000000,
        "name": "範例文件", "date_created": 1766027010347,
        "date_updated": date_updated, "date_edited": date_updated,
        "edited_by": 10000001, "content": content,
    }]}


def write_raw(raw: Path, name: str, payload: dict) -> None:
    raw.mkdir(parents=True, exist_ok=True)
    (raw / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# CI runner 沒有 git 身分（2026-10-15 PR #3：Author identity unknown → 鏡像的 commit 失敗）。只補在沒設的時候，不蓋本機的。
for _key, _val in (("GIT_AUTHOR_NAME", "mirror-test"), ("GIT_AUTHOR_EMAIL", "mirror-test@example.invalid"),
                   ("GIT_COMMITTER_NAME", "mirror-test"), ("GIT_COMMITTER_EMAIL", "mirror-test@example.invalid")):
    os.environ.setdefault(_key, _val)


def run(root: Path, raw: Path, message: str) -> None:
    assert mirror.main(["--root", str(root), "ingest", "--raw", str(raw)]) == 0
    assert mirror.main(["--root", str(root), "commit", "-m", message]) == 0


def run_cli(root: Path, *args: str) -> str:
    """走真正的 CLI，確保測到的是使用者實際會跑的路徑。"""
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "mirror.py"),
         "--root", str(root), *args],
        capture_output=True, text=True, check=True)
    return result.stdout


def name_status(root: Path) -> dict[str, str]:
    out = subprocess.run(["git", "-C", str(root), "diff", "--name-status", "HEAD~1"],
                         capture_output=True, text=True, check=True).stdout
    return {line.split("\t")[-1]: line.split("\t")[0][0]
            for line in out.splitlines() if line}


def expect(condition: bool, label: str, failures: list[str]) -> None:
    print(f"  {'PASS' if condition else 'FAIL'}  {label}")
    if not condition:
        failures.append(label)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="clickup-mirror-test-"))
    root, raw = tmp / "mirror", tmp / "raw"
    failures: list[str] = []
    try:
        # --- 第一輪：建立基準 -------------------------------------------------
        write_raw(raw, f"task.{TASK_ID}", task_payload("DESC_V1"))
        write_raw(raw, f"comments.{TASK_ID}",
                  {"comments": [comment(COMMENT_A, "COMMENT_A_V1", reply_count=1),
                                comment(COMMENT_B, "COMMENT_B_V1")], "count": 2})
        write_raw(raw, f"replies.{TASK_ID}.{COMMENT_A}",
                  {"comments": [comment(REPLY_R, "REPLY_V1")], "count": 1})
        write_raw(raw, f"docpages.{DOC_ID}", doc_payload("DOC_V1", "1786338699769"))
        run(root, raw, "baseline")

        print("第一輪（基準）：")
        expect((root / "tasks" / TASK_ID / "comments" / f"{COMMENT_A}.md").exists(),
               "頂層留言 A 已落檔", failures)
        expect((root / "tasks" / TASK_ID / "comments" /
                f"{COMMENT_A}.replies" / f"{REPLY_R}.md").exists(),
               "thread 回覆已落檔", failures)
        task_json = json.loads(
            (root / "tasks" / TASK_ID / "task.json").read_text(encoding="utf-8"))
        expect("subtasks_count" not in task_json,
               "會說謊的 subtasks_count 已被剔除", failures)
        expect("markdown_description" not in task_json,
               "描述沒有在 json 裡重複一份", failures)

        # --- 第二輪：全部是 date_updated 看不到的異動 -------------------------
        shutil.rmtree(raw)
        write_raw(raw, f"task.{TASK_ID}", task_payload("DESC_V2"))
        # 留言 A 內文被改寫（id 與 date 都不變）、留言 B 被刪除
        write_raw(raw, f"comments.{TASK_ID}",
                  {"comments": [comment(COMMENT_A, "COMMENT_A_V2", reply_count=0)],
                   "count": 1})
        # thread 回覆被刪除 → 空清單
        write_raw(raw, f"replies.{TASK_ID}.{COMMENT_A}", {"comments": [], "count": 0})
        write_raw(raw, f"docpages.{DOC_ID}", doc_payload("DOC_V2", "1788999999999"))
        run(root, raw, "round-2")

        changes = name_status(root)
        print("\n第二輪（全部是時間戳看不到的異動）：")
        prefix = f"tasks/{TASK_ID}"
        expect(changes.get(f"{prefix}/description.md") == "M",
               "描述改寫 → M", failures)
        expect(changes.get(f"{prefix}/comments/{COMMENT_A}.md") == "M",
               "留言內文被事後改寫 → M（date_updated 完全看不到這個）", failures)
        expect(changes.get(f"{prefix}/comments/{COMMENT_B}.md") == "D",
               "留言被刪除 → D（date_updated 完全看不到這個）", failures)
        expect(changes.get(
            f"{prefix}/comments/{COMMENT_A}.replies/{REPLY_R}.md") == "D",
               "thread 回覆被刪除 → D（date_updated 完全看不到這個）", failures)
        expect(changes.get(f"docs/{DOC_ID}/pages/{PAGE_ID}.md") == "M",
               "doc page 內容變更 → M", failures)

        # --- JSON 報告：面板實際要吃的東西 -----------------------------------
        report = json.loads(run_cli(root, "report", "--base", "HEAD~1", "--json"))
        by_kind = {(c["kind"], c["change"]): c for c in report["changes"]}
        print("\nJSON 報告（面板介面）：")
        expect(report["summary"].get("modified", 0) >= 3
               and report["summary"].get("deleted", 0) == 2,
               "summary 的增/改/刪計數正確", failures)

        edited = by_kind.get(("comment", "modified"))
        expect(edited is not None and edited["comment_id"] == COMMENT_A,
               "改寫的留言被標成 comment/modified 且帶得出 comment_id", failures)
        expect(edited is not None and "COMMENT_A_V2" in edited.get("diff", ""),
               "diff 內含新內容（面板不必回頭讀檔）", failures)
        expect(edited is not None and "Leon Li" in edited.get("meta", {}).get("user", ""),
               "meta 帶得出「誰寫的」", failures)

        gone = by_kind.get(("reply", "deleted"))
        expect(gone is not None and gone["reply_id"] == REPLY_R
               and gone["comment_id"] == COMMENT_A,
               "刪掉的 thread 回覆能還原成 task/comment/reply 三層 id", failures)
        expect(gone is not None and "diff" not in gone,
               "刪除的節點不帶 diff（沒有新內容可給）", failures)

        page = by_kind.get(("doc_page", "modified"))
        expect(page is not None and page["doc_id"] == DOC_ID
               and page["page_id"] == PAGE_ID,
               "doc page 變更帶得出 doc_id 與 page_id", failures)

        tiny = json.loads(run_cli(root, "report", "--base", "HEAD~1", "--json",
                                  "--max-diff-bytes", "10"))
        expect(any(c.get("diff_truncated") for c in tiny["changes"]),
               "diff 上限有效（避免把內容整包灌回 context）", failures)

        # --- 第三輪：什麼都沒改，必須是零 diff（否則每輪都會假警報）-----------
        run(root, raw, "round-3-noop")
        head = subprocess.run(["git", "-C", str(root), "log", "--oneline", "-1"],
                              capture_output=True, text=True, check=True).stdout
        print("\n第三輪（同樣輸入重跑）：")
        expect("round-3-noop" not in head,
               "同樣的輸入不產生新 commit（正規化有效，沒有假 diff）", failures)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if failures:
        print(f"FAILED: {len(failures)} 項未通過")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("全部通過。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
