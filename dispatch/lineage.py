"""誰派了誰：從 orchestrator 自己的 transcript 找它啟動過的 session（instances.attribute 第 4 步的證據）。

`claude --bg` 啟動時印 `backgrounded · <8 碼 id>`（dispatch.sh／orch.sh 都把這行原樣留在 orchestrator 的工具輸出裡）。
某實例登記檔裡的 orchestrator 的 transcript 出現這一行＝那支 session 是這個實例派的。
同一支 session 出現在兩個實例的 orchestrator 底下（例如交接時互相提到）→ 不算（不知道）。

transcript：~/.claude/projects/*/<orchestrator 完整 session id>.jsonl（見 projects_dir）。
快取：每個檔記 (大小, 已讀到的位置, 找到的 id)；transcript 只會往後長，新內容才讀。讀不到的檔略過，不當錯誤。
"""
import glob
import os
import re
import time

# id 前後可能夾 ANSI 色碼與 JSON 跳脫：色碼存成字面的 `\u001b[36m`、`·` 可能存成 `\u00b7`（裡面的數字會被誤當成 id）
LAUNCH = re.compile(r"backgrounded(?:\\u[0-9a-fA-F]{4}(?:\[[0-9;]*m)?|\x1b\[[0-9;]*m|[^0-9a-f\\]){0,40}?([0-9a-f]{8})(?![0-9a-f])")
_files = {}            # path → (已讀位置, set(id))


def projects_dir():
    """ORCH_PROJECTS_DIR，否則 jobs 目錄旁邊的 projects/（live＝~/.claude/projects）：測試把 ORCH_JOBS_DIR 指到暫存目錄時
    自動跟著隔離，不會去讀真的 transcript。"""
    explicit = os.environ.get("ORCH_PROJECTS_DIR")
    if explicit:
        return os.path.expanduser(explicit)
    jobs = os.path.expanduser(os.environ.get("ORCH_JOBS_DIR") or "~/.claude/jobs")
    return os.path.join(os.path.dirname(os.path.abspath(jobs)), "projects")


def _scan(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return set()
    pos, ids = _files.get(path, (0, set()))
    if size < pos:                                   # 檔案被換掉：重讀
        pos, ids = 0, set()
    if size > pos:
        try:
            with open(path, "rb") as handle:
                handle.seek(pos)
                chunk = handle.read(size - pos)
        except OSError:
            return ids
        cut = chunk.rfind(b"\n") + 1                 # 只吃完整的行，半行留到下次
        ids = ids | set(LAUNCH.findall(chunk[:cut].decode("utf-8", "replace")))
        pos += cut
        _files[path] = (pos, ids)
    return ids


def launched_by(orch_id):
    """這支 orchestrator 啟動過的 session（8 碼）。"""
    out = set()
    for path in glob.glob(os.path.join(projects_dir(), "*", f"{orch_id}*.jsonl")):
        out |= _scan(path)
    out.discard(orch_id)
    return out


_memo = {"key": None, "at": 0.0, "value": {}}
MEMO_S = 5.0                                         # 面板一輪對幾百支 session 判歸屬：同一輪只掃一次


def children(registry_by_instance):
    key = tuple(sorted((k, tuple(v)) for k, v in registry_by_instance.items()))
    now = time.monotonic()
    if _memo["key"] == key and now - _memo["at"] < MEMO_S:
        return _memo["value"]
    value = _children(registry_by_instance)
    _memo.update(key=key, at=now, value=value)
    return value


def _children(registry_by_instance):
    """{實例: [orchestrator id…]} → {session: (實例, 啟動它的 orchestrator)}；同一支出現在兩個實例底下的不收。
    同一實例裡被兩支 orchestrator 提到（交接）→ 取登記順序較後的那支。"""
    seen = {}
    for name, orchs in registry_by_instance.items():
        for orch in orchs:
            for sid in launched_by(orch):
                seen.setdefault(sid, {})[name] = orch
    return {sid: next(iter(by.items())) for sid, by in seen.items() if len(by) == 1}
