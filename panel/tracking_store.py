"""任務自動追蹤的快照庫：每個目標一個檔，存最近 K 版的正規化樹。

像 git 的 commit 串：每一版有版本號、時間、根雜湊、整棵樹、以及「和上一版比變了什麼」的摘要。
**只有根雜湊變了才新增一版**，所以版本數＝真正發生過的變更數，順帶就是那張單的變更紀錄。

    <dir>/snapshots/<目標 id 轉成安全檔名>.json
    {"target": "cu:86abc1234", "versions": [{"v", "at", "root", "deep", "changes": [...], "tree": {...}}, ...]}
"""
import json
import os
import re
import sys

KEEP_VERSIONS = 10


def _safe(tid):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", tid)[:180] + ".json"


class SnapshotStore:
    def __init__(self, base_dir, keep=KEEP_VERSIONS):
        self.dir = os.path.join(base_dir, "snapshots")
        self.keep = keep

    def _path(self, tid):
        return os.path.join(self.dir, _safe(tid))

    def load(self, tid):
        try:
            with open(self._path(tid)) as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return {"target": tid, "versions": []}
        except (OSError, ValueError) as exc:
            # 壞掉的快照不能靜默當成「沒有」——那會讓下一輪重建基準線、吞掉中間的變動。
            # 這裡照樣回空的，但把原因印在伺服器端；引擎會把它當成新目標並在面板上標「重建基準線」
            print(f"[tracking] 快照讀不到 {tid}：{exc}", file=sys.stderr)
            return {"target": tid, "versions": [], "error": str(exc)}
        vs = data.get("versions") if isinstance(data, dict) else None
        return {"target": tid, "versions": [v for v in (vs or []) if isinstance(v, dict)]}

    def latest(self, tid):
        vs = self.load(tid)["versions"]
        return vs[-1] if vs else None

    def append(self, tid, version):
        """新增一版，只留最近 K 版。原子寫入、權限 600（裡面有留言內文）。"""
        data = self.load(tid)
        versions = (data["versions"] + [version])[-self.keep:]
        os.makedirs(self.dir, exist_ok=True)
        path = self._path(tid)
        tmp = f"{path}.tmp{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"target": tid, "versions": versions}, fh, ensure_ascii=False)
        os.replace(tmp, path)

    def history(self, tid):
        """給面板看的變更紀錄（不含整棵樹）。"""
        return [{"v": v.get("v"), "at": v.get("at"), "root": str(v.get("root") or "")[:12],
                 "deep": bool(v.get("deep")), "changes": v.get("changes") or []}
                for v in self.load(tid)["versions"]]

    def drop(self, tid):
        try:
            os.remove(self._path(tid))
        except FileNotFoundError:
            pass
