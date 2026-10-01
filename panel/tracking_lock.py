"""任務自動追蹤的單一寫者鎖：同一份追蹤資料，同一時間只有一個面板在輪詢、寫檔。

2026-09-11 合併後抓到的：orch-controls 與 Codex 的瀏覽器測試會各自起一份 panel.py，
沒設 `PANEL_TRACKING_DIR` 就讀到 Leon 真的 `~/.cat-cafe-panel/tracking`（已開啟）——
於是測試用的面板也起了追蹤執行緒，拿 Leon 的 token 對 ClickUp／GitHub 發呼叫，
並跟 8787 搶寫同一份 state.json／events.json（整份覆寫，後寫的贏，已讀狀態可能被蓋回去）。
那一次實測兩支測試的面板都在寫檔前就被收掉（檔案 mtime 仍是 8787 自己那一輪），但這只是運氣。

做法：`<追蹤目錄>/.lock` 上的 `flock(LOCK_EX | LOCK_NB)`。拿到的那一個是寫者；
拿不到的**唯讀**：不輪詢、不寫檔、不接受設定變更，畫面上明說「由另一個面板（pid N）負責」。
鎖跟著行程走——寫者結束（例：8787 重啟），別人下一次嘗試就拿得到，不會留下死鎖檔。
"""
import fcntl
import os


class StoreLock:
    def __init__(self, store_dir):
        self.path = os.path.join(store_dir, ".lock")
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def claim(self):
        """已持有回 True；沒持有就試一次（不等）。"""
        if self._fd is not None:
            return True
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return True

    def holder(self):
        try:
            with open(self.path) as fh:
                return fh.read().strip()[:12]
        except OSError:
            return "?"

    def release(self):
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def message(self):
        return (f"這份追蹤資料由另一個面板（pid {self.holder()}）負責輪詢與寫檔；"
                f"這個面板只唯讀，不輪詢、不接受設定變更（{os.path.dirname(self.path)}）")
