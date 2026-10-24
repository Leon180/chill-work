#!/usr/bin/env python3
"""orchestrator 登記檔、右欄常駐誰，與所有對 orchestrator 的守門。

2026-09-16 起右欄頂部那塊 orchestrator 專屬面板已移除（見 ORCH-ENTRY.md）。
原本釘住那塊 UI 的 `status()` 測試跟著拿掉；**守門與常駐挑人的測試一條都沒少**，
因為那些的使用者從來不是那塊 UI（板上排除、claude rm、全部復原、結案、終端放行）。

跑法：python3 -m unittest discover -s tests -p 'test_*.py'

⚠️ 四條隔離，缺一條就會碰到真的東西：
  - `PANEL_ORCH_REGISTRY` 指到暫存檔——**不准讀 Leon 真的 ~/.claude/dispatch-orchestrators**
    （讀了不會壞，但測試就跟著他那份檔案一起漂移，這裡要的是固定的輸入）
  - `PANEL_TRACKING_DIR`／`PANEL_NOTES_PATH` 指到暫存目錄（追蹤只允許一個寫者，
    測試面板搶到鎖會讓 8787 上那個面板變唯讀）
  - `panel.do_tell` 一律 mock：它會寫 `~/.claude/jobs/<id>/inbox`，那是真的路徑
  - 每一組「應該被擋」都配一個「應該會過」的對照組。沒有對照組的 400 只能證明
    「伺服器壞了」，不能證明「守門有效」。
"""
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-orch-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
_REAL_REGISTRY = os.path.expanduser("~/.claude/dispatch-orchestrators")
REGISTRY = os.path.join(_TMP, "dispatch-orchestrators")
os.environ["PANEL_ORCH_REGISTRY"] = REGISTRY
os.environ["PANEL_NOTES_PATH"] = os.path.join(_TMP, "notes", "panel-notes.json")
os.environ["PANEL_TRACKING_DIR"] = os.path.join(_TMP, "tracking")
os.environ["PANEL_PROJECTS_DIR"] = os.path.join(_TMP, "projects")
# 常駐誰要看 ~/.claude/jobs/<id> 在不在：指到暫存，不讀真的 jobs 目錄
os.environ["PANEL_JOBS_DIR"] = os.path.join(_TMP, "jobs")
# 桌面 app 的 orchestrator：信箱與 sessions 登記都指到暫存（不讀真的 ~/.claude/chill-inbox、~/.claude/sessions）
os.environ["CHILL_INBOX_DIR"] = os.path.join(_TMP, "chill-inbox")
os.environ["PANEL_SESSIONS_DIR"] = os.path.join(_TMP, "sessions")
os.environ["ORCH_REGISTRATIONS_FILE"] = os.path.join(_TMP, "orch-registrations.json")
os.environ["PANEL_HEADLESS"] = "1"
# 第五條（多實例，2026-10-03 起）：panel 的保護名單併上「所有實例」的登記檔（instances.py），
# 預設讀真的 ~/.claude/orch-instances.json 與 work 的 ~/.claude/dispatch-orchestrators。
# 指到暫存設定，work 的登記檔＝上面的 REGISTRY，保護名單才會是固定輸入。
_INSTANCES = os.path.join(_TMP, "orch-instances.json")
with open(_INSTANCES, "w", encoding="utf-8") as _fh:
    json.dump({"instances": [{"name": "work", "registry": REGISTRY}]}, _fh)
os.environ["ORCH_INSTANCES_FILE"] = _INSTANCES
os.environ["ORCH_JOBS_DIR"] = os.path.join(_TMP, "jobs")
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel        # noqa: E402
import panel_inbox  # noqa: E402
import panel_orch   # noqa: E402
import panel_restore  # noqa: E402
import term         # noqa: E402

assert panel_orch.REGISTRY != _REAL_REGISTRY, "測試不准讀 Leon 真的 orchestrator 登記檔"

ORCH_A, ORCH_B = "355af22c", "0a1b2c3d"
WORKER = "feedbeef"
UUID = "abcdef12-3456-4789-8abc-def012345678"

# 三行 orchestrator（其中一行故意寫壞）＋註解＋空行＋重複。
# **多行是重點**：登記檔的用途就是交接時舊的留著、新的加進來，所以「只認第一行」
# 這個 bug 會在真實使用的第二天就中。
REGISTRY_BODY = f"""# orchestrator 自己的 session 短 id，一行一個。面板不把這些畫成貓。
{ORCH_A}  # orchestrator v2（接手） 2026-09-08

{ORCH_B}\t# orchestrator v3
not-hex-  # 寫壞的一行
{ORCH_A}  # 重複，應該只算一次
"""


def write_registry(body=REGISTRY_BODY):
    with open(REGISTRY, "w", encoding="utf-8") as fh:
        fh.write(body)


class RegistryTest(unittest.TestCase):
    def setUp(self):
        write_registry()

    def test_every_line_is_recognised_not_just_the_first(self):
        recs, err = panel_orch.entries()
        self.assertEqual(err, "")
        self.assertEqual([r["id"] for r in recs], [ORCH_A, ORCH_B, "not-hex-"])
        self.assertEqual(recs[0]["note"], "orchestrator v2（接手） 2026-09-08")
        self.assertEqual(recs[1]["note"], "orchestrator v3")

    def test_liberal_set_protects_malformed_line_strict_set_does_not_authorise_it(self):
        """寬嚴刻意相反：保護寧可多認一個，授權寧可少認一個。"""
        self.assertEqual(panel_orch.ids(), frozenset({ORCH_A, ORCH_B, "not-hex-"}))
        self.assertEqual(panel_orch.attachable_ids(), frozenset({ORCH_A, ORCH_B}))
        self.assertEqual(panel._orchestrator_ids(), panel_orch.ids(),
                         "panel 的排除判準必須還是那個寬鬆集合")

    def test_truncation_cannot_smuggle_an_id_into_the_strict_set(self):
        """`355af22cWHATEVER` 被 `[:8]` 截斷後長得像合法 id——寬鬆集合認它（無害），
        嚴格集合不能認（那會放行一條不該開的 PTY）。"""
        write_registry(f"{ORCH_A}WHATEVER  # 手打錯\n")
        self.assertEqual(panel_orch.ids(), frozenset({ORCH_A}))
        self.assertEqual(panel_orch.attachable_ids(), frozenset())

    def test_missing_file_is_empty_not_an_error(self):
        os.unlink(REGISTRY)
        self.assertEqual(panel_orch.entries(), ((), ""))
        self.assertEqual(panel_orch.ids(), frozenset())

    def test_unreadable_file_is_reported_not_swallowed(self):
        """壞掉的檔案不能靜靜變成「沒有 orchestrator」——那會讓保護整組消失。"""
        os.unlink(REGISTRY)
        os.makedirs(REGISTRY)                     # 目錄：open() 會 IsADirectoryError
        self.addCleanup(shutil.rmtree, REGISTRY, True)
        recs, err = panel_orch.entries()
        self.assertEqual(recs, ())
        self.assertIn("讀不到 orchestrator 登記檔", err)

    def test_comment_only_and_blank_lines_produce_nothing(self):
        write_registry("# 只有註解\n\n   \n#\n")
        self.assertEqual(panel_orch.entries()[0], ())


class PrimaryStatusTest(unittest.TestCase):
    """`panel_orch.primary()`：右欄第一格要常駐誰，以及它說得出來源。

    它取代了 2026-09-16 之前的 `status()`（右欄頂部那塊 orchestrator 卡片要的完整狀態：
    每一支的 state、transcript 有沒有在長、inbox 等幾則、能做不能做哪些動作）。
    卡片沒了，那些欄位就沒有消費者；**少回一欄就是少交給面板 origin 一份 orchestrator 資料**。
    """

    def setUp(self):
        write_registry()
        # 常駐挑人會看 ~/.claude/jobs/<id> 在不在（不在＝已被刪＝不常駐它）。
        # ⚠️ 用 `panel_orch.JOBS_DIR` 而不是 `os.environ["PANEL_JOBS_DIR"]`：那個常數在 import
        # 時就綁死了，而別的測試檔可能先 import 過 panel_orch——單跑會過、整批 discover 會紅。
        for sid in (ORCH_A, ORCH_B):
            os.makedirs(os.path.join(panel_orch.JOBS_DIR, sid), exist_ok=True)

    def test_reports_the_primary_with_label_and_state(self):
        got = panel_orch.primary([{"id": ORCH_B, "state": "working", "name": "orch v3"}],
                                 jobs_dir=panel_orch.JOBS_DIR)
        self.assertEqual(got["agents_error"], "")
        self.assertEqual((got["primary"], got["label"], got["state"]),
                         (ORCH_B, "orch v3", "working"))

    def test_only_the_primary_is_returned_not_the_whole_registry(self):
        """對照組式的反向斷言：舊的 `status()` 會回 items／allowed／forbidden，
        那是右欄卡片要的。卡片移除後這幾欄一欄都不該再出現。"""
        got = panel_orch.primary([{"id": ORCH_A, "state": "working"}],
                                 jobs_dir=panel_orch.JOBS_DIR)
        self.assertEqual(set(got) & {"items", "allowed", "forbidden"}, set())
        self.assertEqual(set(got),
                         {"error", "agents_error", "primary", "label", "state", "why", "inbox",
                          "current", "presence", "attachable", "kind", "app_link"})
        # 桌面 app 的 orchestrator 才有連結（2026-10-24）；bg 一律空字串
        self.assertEqual((got["kind"], got["app_link"]), ("bg", ""))

    def test_agents_unreadable_is_unknown_not_missing(self):
        """`claude agents` 讀不到時把 state 留空會被讀成「這支不存在」。
        那是拿沉默當證據——分開報成 agents_error，state 留空、常駐照樣挑得出來。"""
        got = panel_orch.primary(None, jobs_dir=panel_orch.JOBS_DIR)
        self.assertIn("不知道", got["agents_error"])
        self.assertEqual(got["state"], "")
        self.assertIsNotNone(got["primary"], "讀不到不是證據，不能因此不常駐任何人")


def reg(*sids):
    return "".join(f"{s}  # 測試\n" for s in sids)


class PrimaryTest(unittest.TestCase):
    """右欄常駐誰。2026-09-14 的 bug：常駐的是登記檔第一支語法合法的 id（355af22c，09-12 已被 kill），
    右欄 attach 它 →「已斷開：attach 行程已結束」。規則：排除確定已結束的，取登記檔最後一支。每條配對照組。"""

    def setUp(self):
        self.jobs = tempfile.mkdtemp(dir=_TMP)

    def job_dirs(self, *sids):
        for s in sids:
            os.makedirs(os.path.join(self.jobs, s), exist_ok=True)

    def status(self, body, agents, jobs=None):
        write_registry(body)
        return panel_orch.primary(agents, jobs_dir=jobs or self.jobs)

    def liveness_of(self, body, agents, sid, jobs=None):
        """單獨問一支的死活。`primary()` 只回常駐那一支，所以「另外那支為什麼沒被選」
        要直接問 `liveness()`——它是 term.py 開 PTY 前問的同一支函式。"""
        write_registry(body)
        return panel_orch.liveness(sid, agents, jobs or self.jobs)

    def test_ended_id_plus_live_id_picks_the_live_one(self):
        self.job_dirs(ORCH_B)                                   # ORCH_A 的 jobs 目錄不存在＝已被刪
        agents = [{"id": ORCH_B, "state": "working"}]
        got = self.status(reg(ORCH_A, ORCH_B), agents)
        self.assertEqual(got["primary"], ORCH_B)
        verdict, why = self.liveness_of(reg(ORCH_A, ORCH_B), agents, ORCH_A)
        self.assertEqual(verdict, "ended")
        self.assertIn("不存在", why)
        # 對照組：順序反過來（已結束的在後面）仍是活著的那支——證明不是「單純取最後一行」
        self.assertEqual(self.status(reg(ORCH_B, ORCH_A), agents)["primary"], ORCH_B)

    def test_two_live_ids_pick_the_last_registered(self):
        self.job_dirs(ORCH_A, ORCH_B)
        agents = [{"id": ORCH_A, "state": "working"}, {"id": ORCH_B, "state": "blocked"}]
        self.assertEqual(self.status(reg(ORCH_A, ORCH_B), agents)["primary"], ORCH_B)
        # 對照組：換順序就換人——看的是登記檔順序，不是 id 本身
        self.assertEqual(self.status(reg(ORCH_B, ORCH_A), agents)["primary"], ORCH_A)

    def test_all_ended_attaches_nothing_and_says_why(self):
        got = self.status(reg(ORCH_A, ORCH_B), [])
        self.assertIsNone(got["primary"])
        self.assertIn("都已結束", got["why"])
        # 對照組：其中一支活著就有人常駐
        self.job_dirs(ORCH_A)
        got2 = self.status(reg(ORCH_A, ORCH_B), [{"id": ORCH_A, "state": "working"}])
        self.assertEqual((got2["primary"], got2["why"]), (ORCH_A, ""))

    def test_stopped_done_or_absent_from_agents_counts_as_ended(self):
        """`liveness()` 是 term.py 開 PTY 前問的：done／stopped 都不自動 attach（attach 會叫醒它）。
        這一條**沒有改**——改的是「現在是哪一支」不再跟著它跳（見 CurrentOrchestratorTest）。"""
        self.job_dirs(ORCH_A, ORCH_B)
        for state in ("stopped", "done"):
            agents = [{"id": ORCH_A, "state": state}]                  # B 不在 agents 裡
            got = self.status(reg(ORCH_A, ORCH_B), agents)
            self.assertIsNone(got["primary"], state)
            self.assertIn(state, self.liveness_of(reg(ORCH_A, ORCH_B), agents, ORCH_A)[1])
            self.assertIn("查無", self.liveness_of(reg(ORCH_A, ORCH_B), agents, ORCH_B)[1])
        self.assertEqual(self.status(reg(ORCH_A, ORCH_B), [{"id": ORCH_A, "state": "working"}])["primary"],
                         ORCH_A, "對照組：working 就是活著")

    def test_unreadable_agents_is_unknown_not_ended(self):
        """讀不到 agents 不是「不存在」（panel_orch 一貫的語意）：不排除，照登記檔取最後一支。"""
        self.job_dirs(ORCH_A, ORCH_B)
        got = self.status(reg(ORCH_A, ORCH_B), None)
        self.assertEqual(got["primary"], ORCH_B)
        self.assertEqual({self.liveness_of(reg(ORCH_A, ORCH_B), None, s)[0] for s in (ORCH_A, ORCH_B)},
                         {"unknown"})
        # 對照組：jobs 目錄確定不存在的，就算 agents 讀不到也是已結束
        shutil.rmtree(os.path.join(self.jobs, ORCH_B))
        self.assertEqual(self.status(reg(ORCH_A, ORCH_B), None)["primary"], ORCH_A)

    def test_known_alive_beats_unknown(self):
        self.job_dirs(ORCH_A, ORCH_B)
        not_a_dir = os.path.join(self.jobs, "file")
        with open(not_a_dir, "w") as fh:
            fh.write("x")
        # jobs 目錄讀不到（stat 回 NotADirectoryError，不是 FileNotFoundError）＝不知道
        verdict, _ = panel_orch.liveness(ORCH_A, [{"id": ORCH_A, "state": "working"}], not_a_dir)
        self.assertEqual(verdict, "unknown")
        verdict2, _ = panel_orch.liveness(ORCH_A, [{"id": ORCH_A, "state": "stopped"}], not_a_dir)
        self.assertEqual(verdict2, "ended", "對照組：agents 確定說 stopped 就是結束")
        recs = panel_orch.entries(write_registry(reg(ORCH_A, ORCH_B)) or None)[0]
        # 2026-09-21 改：原本「確定活著的優先於最後一支不知道的」會讓右欄跳回**前一任**。
        # 最後一支只是「不知道」（讀不到不是證據），它仍是現任；不跳回舊的那支。
        self.assertEqual(panel_orch.pick_primary(recs, {ORCH_A: ("alive", ""), ORCH_B: ("unknown", "")})[0],
                         ORCH_B, "不知道的現任不讓位給活著的前任")

    def test_malformed_lines_are_never_primary(self):
        got = self.status("not-hex-  # 壞\n355af22cXX\n", [{"id": "355af22c", "state": "working"}])
        self.assertIsNone(got["primary"])
        self.assertIn("沒有可以常駐", got["why"])


class CurrentOrchestratorTest(unittest.TestCase):
    """「現在是哪一支 orchestrator、它活著嗎」——頂列常駐那一格（js/orch.js renderWho）要的。

    2026-09-21 Leon 兩次在面板上找不到 orchestrator。機制：orchestrator 每做完一輪，
    agents 的 state 就是 `done`（d92c8abd 的 timeline 裡 12 次），`liveness()` 把 done 判成 ended，
    於是 `pick_primary()` 要嘛回 None（右欄那一格消失），要嘛**跳回登記檔裡的前一任**
    （前一任若還掛著 blocked／working 就被當成活著的挑中）。

    修法把兩件事拆開：
      - **現任是誰**（`current`）：登記檔最後一支**沒有確定消失**的。done 不是消失，是「這一輪做完、在等你」。
      - **右欄要不要自動 attach**（`primary`）：照舊問 `liveness()`；現任是 done 就不 attach，**但也不改 attach 前任**。
    """

    def setUp(self):
        self.jobs = tempfile.mkdtemp(dir=_TMP)
        for s in (ORCH_A, ORCH_B):
            os.makedirs(os.path.join(self.jobs, s), exist_ok=True)

    def status(self, agents, body=None):
        write_registry(body or reg(ORCH_A, ORCH_B))
        return panel_orch.primary(agents, jobs_dir=self.jobs)

    def test_done_current_does_not_hand_the_terminal_to_the_previous_one(self):
        agents = [{"id": ORCH_A, "state": "blocked"}, {"id": ORCH_B, "state": "done", "name": "orch v3"}]
        got = self.status(agents)
        self.assertNotEqual(got["primary"], ORCH_A, "不能自動 attach 已交棒的前任")
        self.assertIsNone(got["primary"], "現任 done：不自動 attach（liveness 語意不變）")
        self.assertEqual((got["current"], got["presence"], got["label"], got["state"]),
                         (ORCH_B, "idle", "orch v3", "done"))
        self.assertIn(ORCH_B, got["why"])
        # 對照組：現任回到 working 就照常常駐它
        agents[1]["state"] = "working"
        got2 = self.status(agents)
        self.assertEqual((got2["primary"], got2["current"], got2["presence"]), (ORCH_B, ORCH_B, "alive"))

    def test_gone_current_falls_back_to_the_previous_one(self):
        """交接沒發生（新的那支被停掉、被刪掉）時退回前一任——這是原本 pick_primary 要保住的行為。"""
        for agents in ([{"id": ORCH_A, "state": "working"}, {"id": ORCH_B, "state": "stopped"}],
                       [{"id": ORCH_A, "state": "working"}]):            # B 不在 agents 裡
            got = self.status(agents)
            self.assertEqual((got["primary"], got["current"], got["presence"]), (ORCH_A, ORCH_A, "alive"))
        shutil.rmtree(os.path.join(self.jobs, ORCH_B))                   # jobs 目錄不在＝已被刪
        got = self.status([{"id": ORCH_A, "state": "working"}, {"id": ORCH_B, "state": "working"}])
        self.assertEqual(got["current"], ORCH_A)

    def test_unreadable_agents_is_unknown_not_idle_or_gone(self):
        got = self.status(None)
        self.assertEqual((got["current"], got["presence"]), (ORCH_B, "unknown"))
        self.assertEqual(got["primary"], ORCH_B, "讀不到不是證據：照舊常駐最後一支")

    def test_nothing_registered_or_all_gone(self):
        got = self.status([])
        self.assertEqual((got["current"], got["presence"], got["primary"]), (None, "", None))
        got = self.status([], body="not-hex-  # 壞\n")
        self.assertEqual((got["current"], got["presence"]), (None, ""))

    def test_attachable_follows_the_strict_set(self):
        """頂列那一格能不能點（2026-09-22）：現任必須在 `attachable_ids()`（嚴格）裡；沒有現任就是 False。"""
        got = self.status([{"id": ORCH_B, "state": "done"}])
        self.assertEqual((got["current"], got["attachable"]), (ORCH_B, True))
        self.assertEqual(self.status([])["attachable"], False, "沒有現任")
        # 截斷夾帶：先出現的壞行佔掉 id，後面那行合法的被當重複丟掉 → 嚴格集合裡沒有它
        got = self.status([{"id": ORCH_B, "state": "done"}], body=f"{ORCH_B}XYZ  # 壞\n{ORCH_B}\n")
        self.assertEqual((got["current"], got["attachable"]), (None, False))

    def test_wakeable_is_only_done(self):
        """人明確要 attach 時准不准叫醒：只有 done。stopped／查無／jobs 不在是復活，不准；讀不到不是證據。"""
        cases = [("done", True), ("working", False), ("blocked", False), ("stopped", False)]
        for state, want in cases:
            self.assertEqual(panel_orch.wakeable(ORCH_B, [{"id": ORCH_B, "state": state}], self.jobs), want, state)
        self.assertFalse(panel_orch.wakeable(ORCH_B, [], self.jobs), "agents 查無")
        self.assertFalse(panel_orch.wakeable(ORCH_B, None, self.jobs), "agents 讀不到")
        self.assertFalse(panel_orch.wakeable("00000000", [{"id": "00000000", "state": "done"}], self.jobs),
                         "jobs 目錄不在：就算 agents 記 done 也不准")

    def test_presence_table(self):
        cases = [("working", "alive"), ("blocked", "alive"), ("running", "alive"),
                 ("done", "idle"), ("stopped", "gone")]
        for state, want in cases:
            self.assertEqual(panel_orch.presence(ORCH_B, [{"id": ORCH_B, "state": state}], self.jobs), want, state)
        self.assertEqual(panel_orch.presence(ORCH_B, [], self.jobs), "gone", "agents 讀得到但查無")
        self.assertEqual(panel_orch.presence(ORCH_B, None, self.jobs), "unknown", "agents 讀不到")
        self.assertEqual(panel_orch.presence("00000000", None, self.jobs), "gone", "jobs 目錄不在")


DESK = "d00dfeed"
DESK_UUID = DESK + "-1111-2222-3333-444444444444"
DESK_HOST = "local_f721c4ca-b27d-4517-8b52-e950c025ab55"
DESK_START = "Sat Oct 24 04:05:26 2026"


class DesktopOrchestratorTest(unittest.TestCase):
    """註冊成 kind=interactive 的 orchestrator（桌面 app 的 session；2026-10-24，desktop 實例）：沒有 jobs 目錄、
    信箱在 chill-inbox，在不在看 ~/.claude/sessions 的 interactive 登記＋pid 啟動時間。右欄不開終端，頂列給 Claude app 連結。"""

    def setUp(self):
        self.jobs = tempfile.mkdtemp(dir=_TMP)
        self.chill = tempfile.mkdtemp(dir=_TMP)
        self.sessions = tempfile.mkdtemp(dir=_TMP)
        os.makedirs(os.path.join(self.chill, DESK))
        for patcher in (mock.patch.object(panel_inbox, "CHILL_INBOX_DIR", self.chill),
                        mock.patch.object(panel_inbox, "JOBS_DIR", self.jobs)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session()
        self.registration("interactive")
        self.addCleanup(lambda: os.path.exists(self.regs) and os.unlink(self.regs))
        write_registry(reg(ORCH_A, DESK))

    regs = os.environ["ORCH_REGISTRATIONS_FILE"]

    def registration(self, kind):
        with open(self.regs, "w", encoding="utf-8") as fh:
            json.dump({DESK: {"id": DESK, "kind": kind, "instance": "work"}}, fh)

    def session(self, **fields):
        rec = {"pid": 4242, "sessionId": DESK_UUID, "kind": "interactive", "name": "桌面 orchestrator",
               "status": "idle", "hostSessionId": DESK_HOST, "procStart": DESK_START, **fields}
        with open(os.path.join(self.sessions, "4242.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh)

    @staticmethod
    def ps(start=DESK_START, err=""):
        line = f" 4242     1 {start}   0.0  1000 01:00 /Applications/Claude Code/claude\n"
        return lambda pid: ("" if err else line, err)

    def primary(self, ps=None):
        return panel_orch.primary([{"id": ORCH_A, "state": "stopped"}], jobs_dir=self.jobs,
                                  sessions_dir=self.sessions, ps=ps or self.ps())

    def test_live_desktop_session_is_current_without_terminal(self):
        with open(os.path.join(self.chill, DESK, "20261024T000000Z-report-worker.md"), "w") as fh:
            fh.write("x\n")
        got = self.primary()
        self.assertEqual((got["current"], got["presence"], got["primary"], got["kind"]),
                         (DESK, "alive", None, "interactive"))
        self.assertEqual((got["label"], got["state"], got["attachable"]), ("桌面 orchestrator", "idle", False))
        self.assertEqual(got["app_link"], "claude://claude.ai/epitaxy/" + DESK_HOST)
        self.assertEqual((got["inbox"]["known"], got["inbox"]["pending"]), (True, 1))

    def test_pid_reused_or_session_gone_is_ended(self):
        got = self.primary(self.ps(start="Sun Oct 25 01:00:00 2026"))
        self.assertIsNone(got["current"])
        self.assertEqual(got["kind"], "bg")
        os.unlink(os.path.join(self.sessions, "4242.json"))
        verdict, why = panel_orch.liveness(DESK, [], self.jobs, self.sessions, self.ps())
        self.assertEqual(verdict, "ended")
        self.assertIn("桌面 app", why)

    def test_background_session_record_does_not_count(self):
        self.session(kind="background")
        self.assertIsNone(self.primary()["current"])

    def test_ps_unreadable_is_unknown_not_ended(self):
        got = self.primary(self.ps(err="ps failed"))
        self.assertEqual((got["current"], got["presence"]), (DESK, "unknown"))

    def test_app_link_only_for_well_formed_host_id(self):
        self.session(hostSessionId="javascript:alert(1)")
        self.assertEqual(self.primary()["app_link"], "")

    def test_bg_orchestrator_unchanged_when_it_has_jobs_dir(self):
        self.registration("bg")                                       # 註冊成 bg 的 job：照舊走 jobs 目錄＋agents
        os.makedirs(os.path.join(self.jobs, DESK))
        got = panel_orch.primary([{"id": DESK, "state": "working"}], jobs_dir=self.jobs,
                                 sessions_dir=self.sessions, ps=self.ps())
        self.assertEqual((got["primary"], got["kind"]), (DESK, "bg"))

    def test_terminal_never_offered_for_desktop_orchestrator(self):
        self.assertEqual(panel_orch.interactive_ids(jobs_dir=self.jobs), {DESK})
        with mock.patch.object(panel, "state", return_value={"cats": []}):
            self.assertNotIn(DESK, panel._term_allowed_ids())
            self.assertIn(ORCH_A, panel._term_allowed_ids())
        self.assertNotIn(DESK, panel._term_orchestrator_ids())
        self.assertIn(DESK, panel._orchestrator_ids(), "保護名單照舊包含它（不准 stop／rm）")

    def test_kind_comes_from_the_registration(self):
        self.registration("bg")                                        # 同樣的檔案系統，紀錄說 bg → 照 bg 判（jobs 不在＝結束）
        self.assertEqual(panel_orch.interactive_ids(jobs_dir=self.jobs), frozenset())
        self.assertEqual(panel_orch.liveness(DESK, [], self.jobs, self.sessions, self.ps())[0], "ended")
        self.registration("interactive")
        self.assertEqual(panel_orch.liveness(DESK, [], self.jobs, self.sessions, self.ps())[0], "alive")

    def test_unreadable_registration_falls_back_to_chill_inbox(self):
        with open(self.regs, "w") as fh:
            fh.write("not json")
        self.assertEqual(panel_orch.kind_of(DESK, self.jobs), "interactive")
        self.assertEqual(panel_orch.kind_of(ORCH_A, self.jobs), "bg")

    def test_tell_writes_into_chill_inbox(self):
        ok, msg = panel.do_tell(DESK, "先看報告")
        self.assertTrue(ok, msg)
        files = [f for f in os.listdir(os.path.join(self.chill, DESK)) if f.endswith(".md")]
        self.assertEqual(len(files), 1)
        self.assertFalse(os.path.exists(os.path.join(self.jobs, DESK)))


class TermAllowlistTest(unittest.TestCase):
    """放寬授權的那一條。**兩類之內放行、之外一律拒絕**，兩邊都要有斷言。"""

    BOARD = {"cats": [{"id": WORKER, "group": "waiting"},
                      {"id": "abcdef01", "group": "working"},
                      {"id": "0badc0de", "group": "closed"}]}

    def setUp(self):
        write_registry()

    def allowed(self):
        with mock.patch.object(panel, "state", return_value=self.BOARD):
            return panel._term_allowed_ids()

    def test_board_union_registry_strict_ids(self):
        self.assertEqual(self.allowed(), {WORKER, "abcdef01", ORCH_A, ORCH_B})

    def test_everything_outside_those_two_classes_is_absent(self):
        got = self.allowed()
        for sid, why in [("0badc0de", "板上但已結案"),
                         ("deadbeef", "既不在板上也不在登記檔"),
                         ("not-hex-", "登記檔裡但格式壞掉"),
                         (ORCH_A.upper(), "大寫的 orchestrator id")]:
            self.assertNotIn(sid, got, why)

    def test_registry_gone_falls_back_to_board_only(self):
        os.unlink(REGISTRY)
        self.assertEqual(self.allowed(), {WORKER, "abcdef01"})

    def test_term_server_refuses_an_id_outside_both_classes(self):
        """走真的 term.py 守門，不只是比對集合。

        `MANAGER.open` 換成一個**不開行程、回一個看得出來是替身**的假動作
        （503），所以「有走到開行程那一步」是從狀態碼與呼叫次數看得出來的，
        而且測試從頭到尾不會 exec 任何 `claude attach`。"""
        stub = mock.Mock(return_value=(False, "測試替身：不真的開 PTY", None, 503))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = term.make_server(port, self.allowed)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with mock.patch.object(term.MANAGER, "open", stub):
            # 對照組：登記檔裡的 orchestrator 過得了放行清單那一道，走到了開行程那一步
            code, j = _term_post(port, "/api/term/open", {"id": ORCH_A})
            self.assertEqual((code, j.get("message")), (503, "測試替身：不真的開 PTY"))
            self.assertEqual(stub.call_count, 1)
            for sid, why in [("0badc0de", "板上但已結案"), ("deadbeef", "兩類都不在"),
                             (ORCH_B.upper(), "大寫")]:
                code, j = _term_post(port, "/api/term/open", {"id": sid})
                self.assertIn(code, (400, 403), f"{sid}（{why}）")
                if code == 403:
                    self.assertIn("板子上", j.get("message", ""))
            self.assertEqual(stub.call_count, 1, "被擋下的 id 不准走到開行程那一步")


class LocalLayerTest(unittest.TestCase):
    """本機層：**在伺服器端**擋非本機來源，不靠綁定位址。

    沒辦法從非 loopback 的位址真的連進來（只綁 127.0.0.1），所以分兩半驗：
      1. 判準本身（`_is_loopback`）對一張位址表的答案
      2. 把判準換成「說不是本機」，確認端點真的被擋、而且沒有副作用
    """

    ADDRS = [("127.0.0.1", True), ("127.0.0.2", True), ("::1", True),
             ("::ffff:127.0.0.1", True), ("192.168.1.5", False), ("10.0.0.1", False),
             ("fe80::1%lo0", False), ("", False), ("not-an-ip", False)]

    def test_predicate_table(self):
        for mod in (panel, term):
            for addr, want in self.ADDRS:
                self.assertEqual(mod._is_loopback(addr), want, f"{mod.__name__} {addr!r}")

    def test_local_only_posts_are_exactly_the_process_opening_ones(self):
        """清單本身是規格的一部分，所以寫下來並斷言。改了要同時改 README 的分層表。"""
        self.assertEqual(panel.LOCAL_ONLY_POSTS, frozenset({
            "/api/attach", "/api/stop", "/api/rm", "/api/respawn", "/api/wake",
            "/api/restore/run", "/api/board/refresh", "/api/tracking/pin", "/api/tracking/unpin",
            "/api/releases/switch"}))                     # 2026-10-15：切 release 會開行程、重啟面板與 hwmon


class RightTermLayerTest(unittest.TestCase):
    """右欄（2026-09-14）：畫終端還是退化版**由伺服器決定**並寫進頁面，不是只靠 CSS；
    終端的自動連線名單、pending 摘要也由伺服器這一側給。"""

    @classmethod
    def setUpClass(cls):
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get_page(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/")
        req.add_header("Host", f"127.0.0.1:{panel.PORT}")      # 過 Host 白名單（它看的是面板設定的 port）
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode()

    def test_remote_peer_gets_no_terminal_port_control_local_does(self):
        with mock.patch.object(panel, "TERM_ENABLED", True):
            local = self.get_page()
            with mock.patch.object(panel, "_is_loopback", return_value=False):
                remote = self.get_page()
        self.assertIn('const LAYER_RAW = "local";', local)
        self.assertIn(f'const TERM_PORT = "{panel.TERM_PORT}";', local)
        self.assertIn('const LAYER_RAW = "remote";', remote)
        self.assertIn('const TERM_PORT = "";', remote)

    def test_page_defaults_to_remote_layer(self):
        """忘了傳層級的呼叫端拿到的是比較少的那一份。"""
        with mock.patch.object(panel, "TERM_ENABLED", True):
            html_ = panel.page()
        self.assertIn('const LAYER_RAW = "remote";', html_)
        self.assertIn('const TERM_PORT = "";', html_)

    def test_term_orchestrator_ids_follow_strict_registry_and_entry_switch(self):
        write_registry()
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", True):
            self.assertEqual(panel._term_orchestrator_ids(), frozenset(panel_orch.attachable_ids()))
            self.assertIn(ORCH_A, panel._term_orchestrator_ids())
            self.assertNotIn(WORKER, panel._term_orchestrator_ids())
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", False):
            self.assertEqual(panel._term_orchestrator_ids(), frozenset())

    def test_page_carries_term_max_from_term_pty(self):
        """前端的 worker 分頁數由頁面上的 TERM_MAX 算：它必須是 term_pty 擋 429 的那個值，不是另一份寫死的。"""
        for n in (3, 4):
            with mock.patch.object(panel, "TERM_ENABLED", True), mock.patch.object(term.term_pty, "MAX_TERMS", n):
                self.assertIn(f'const TERM_MAX = Number("{n}");', panel.page("local"))

    def test_session_ended_only_for_registry_ids_and_only_when_sure(self):
        write_registry(reg(ORCH_A, ORCH_B))
        jobs = tempfile.mkdtemp(dir=_TMP)
        os.makedirs(os.path.join(jobs, ORCH_B))
        alive_b = staticmethod(lambda: [{"id": ORCH_B, "state": "working"}])
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", True), \
             mock.patch.object(panel_orch, "JOBS_DIR", jobs):
            with mock.patch.object(panel._OrchSources, "agents", alive_b):
                self.assertIn("不存在", panel._term_session_ended(ORCH_A))
                self.assertEqual(panel._term_session_ended(ORCH_B), "", "對照組：活著的不擋")
                self.assertEqual(panel._term_session_ended(WORKER), "", "不是 orchestrator 不問")
            with mock.patch.object(panel._OrchSources, "agents", staticmethod(lambda: None)):
                self.assertEqual(panel._term_session_ended(ORCH_B), "", "agents 讀不到＝不知道，不擋")

    def test_session_wakeable_only_for_strict_registry_ids_and_only_done(self):
        """term.py 放過 410 的那一條（2026-09-22）：只給嚴格集合裡、而且 done 的 orchestrator。"""
        write_registry(f"{ORCH_A}XYZ  # 寫壞：截斷後會是 ORCH_A\n{ORCH_B}\n")
        jobs = tempfile.mkdtemp(dir=_TMP)
        for s in (ORCH_A, ORCH_B, WORKER):
            os.makedirs(os.path.join(jobs, s))
        done_all = staticmethod(lambda: [{"id": s, "state": "done"} for s in (ORCH_A, ORCH_B, WORKER)])
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", True), \
             mock.patch.object(panel_orch, "JOBS_DIR", jobs), \
             mock.patch.object(panel._OrchSources, "agents", done_all):
            self.assertTrue(panel._term_session_wakeable(ORCH_B), "對照組：嚴格集合裡、done → 准")
            self.assertFalse(panel._term_session_wakeable(ORCH_A), "只在寬鬆集合（截斷來的）→ 不准")
            self.assertFalse(panel._term_session_wakeable(WORKER), "不是 orchestrator → 不准")
            self.assertNotIn(ORCH_A, panel._term_allowed_ids(), "放行清單沒有因此放寬")
            with mock.patch.object(panel._OrchSources, "agents",
                                   staticmethod(lambda: [{"id": ORCH_B, "state": "stopped"}])):
                self.assertFalse(panel._term_session_wakeable(ORCH_B), "stopped → 不准（那是復活）")
                self.assertIn("stopped", panel._term_session_ended(ORCH_B), "而且照舊回 410 的理由")
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", False), \
             mock.patch.object(panel._OrchSources, "agents", done_all):
            self.assertFalse(panel._term_session_wakeable(ORCH_B), "入口關掉 → 誰都不准")

    def test_term_pending_tool_only_for_allowed_ids(self):
        calls = []

        def pending(sid):
            calls.append(sid)
            return "Bash: rm -rf build/"
        with mock.patch.object(panel, "_term_allowed_ids", return_value={WORKER}), \
             mock.patch.object(panel, "_pending_tool", pending):
            self.assertEqual(panel._term_pending_tool(WORKER), "Bash: rm -rf build/")
            self.assertEqual(panel._term_pending_tool("12345678"), "")
        self.assertEqual(calls, [WORKER], "放行清單以外的 id 連 transcript 都不讀")


class HttpTest(unittest.TestCase):
    """真的起 panel.Handler 打 POST／GET。"""

    @classmethod
    def setUpClass(cls):
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{panel.PORT}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        write_registry()

    def post(self, path, body, token=True, origin=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Panel-Token", panel.TOKEN)
        if origin is not None:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.status, json.loads(r.read())

    # ── 被禁止的動作：伺服器端 ────────────────────────────
    def test_forbidden_actions_are_refused_server_side_with_a_control_group(self):
        """停止／喚醒／叫回／刪除，對 orchestrator 一律拒絕，而且**沒有執行任何東西**。

        每一條都配一個對照組（同樣的呼叫、換成一般 worker 的 id），否則這一組
        只證明了「端點壞了」。對照組故意讓底層替身留下痕跡，所以「有跑到」是看得出來的。
        """
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout="", stderr=""))
        respawn = mock.Mock(return_value=(True, "ok", {"rc": 0}))
        wake = mock.Mock()
        remove = mock.Mock(return_value=(True, "ok", {"rc": 0}))
        cases = [
            ("/api/stop", {"id": ORCH_A}, "停止"),
            ("/api/wake", {"id": ORCH_A, "text": "hi"}, "喚醒"),
            ("/api/respawn", {"id": ORCH_A}, "叫回"),
        ]
        with mock.patch.object(panel.subprocess, "run", run), \
             mock.patch.object(panel.panel_respawn, "respawn", respawn), \
             mock.patch.object(panel, "_wake_worker", wake):
            for path, body, needle in cases:
                code, j = self.post(path, body)
                self.assertEqual(code, 400, path)
                self.assertFalse(j["ok"], path)
                self.assertIn("是 orchestrator", j["message"], path)
                self.assertIn(needle, j["message"], path)
            run.assert_not_called()
            respawn.assert_not_called()
            wake.assert_not_called()
            # 對照組：同樣三條對一般 worker 會真的走下去
            self.assertEqual(self.post("/api/stop", {"id": WORKER})[0], 200)
            self.assertEqual(self.post("/api/respawn", {"id": WORKER})[0], 200)
            self.assertEqual(self.post("/api/wake", {"id": WORKER, "text": "hi"})[0], 200)
            self.assertEqual(run.call_args[0][0], ["claude", "stop", WORKER])
            respawn.assert_called_once()
            wake.assert_called_once()

    def test_rm_refuses_orchestrator_and_never_runs_claude(self):
        """`claude rm` 的保護早於本輪（panel_remove.refusals），這裡補上它缺的測試。"""
        remove = mock.Mock(wraps=panel.panel_remove.remove)
        agents = [{"id": ORCH_A, "sessionId": UUID}]
        with mock.patch.object(panel.inbox, "_agents_all", return_value=agents), \
             mock.patch.object(panel.inbox, "_job", return_value={}), \
             mock.patch.object(panel.inbox, "_live_session_ids", return_value=set()), \
             mock.patch.object(panel.panel_liveness, "resume_running", return_value=(False, "")), \
             mock.patch.object(panel.panel_remove, "remove", remove), \
             mock.patch.object(panel.panel_remove.subprocess, "run",
                               mock.Mock(side_effect=AssertionError("不該真的跑 claude rm"))):
            code, j = self.post("/api/rm", {"id": ORCH_A, "confirm": ORCH_A})
        self.assertEqual(code, 400)
        self.assertIn("orchestrator", j["message"])
        self.assertEqual(remove.call_args[0][3], panel_orch.ids(),
                         "保護名單必須是登記檔那個寬鬆集合")

    def test_restore_preview_skips_orchestrators(self):
        """「全部復原」不把 orchestrator 列進來（早於本輪的保護，這裡補測試）。"""
        class Src:
            agents = staticmethod(lambda: [{"id": ORCH_A, "state": "stopped"},
                                           {"id": ORCH_B, "state": "stopped"},
                                           {"id": WORKER, "state": "stopped"}])
            job = staticmethod(lambda sid: {})
            registered = staticmethod(lambda: set())
            closed = staticmethod(lambda: {})
            protected = staticmethod(lambda: panel_orch.ids())
            ps_targets = staticmethod(lambda: (frozenset(), ""))
        items, _ = panel_restore.current_items(Src)
        self.assertEqual(sorted(items), [WORKER])

    # ── 跟牠說話 ──────────────────────────────────────────
    def test_orch_tell_writes_inbox_only_for_registered_ids(self):
        told = mock.Mock(return_value=(True, "已投遞。"))
        with mock.patch.object(panel, "do_tell", told):
            code, j = self.post("/api/orch/tell", {"id": ORCH_A, "text": "  先看報告  "})
            self.assertEqual((code, j["ok"]), (200, True), j)
            told.assert_called_once_with(ORCH_A, "先看報告")
            told.reset_mock()
            for body, needle in [({"id": WORKER, "text": "x"}, "不在 orchestrator 登記檔"),
                                 ({"id": "not-hex-", "text": "x"}, "id 格式不符"),
                                 ({"id": "NOTHEX!!", "text": "x"}, "id 格式不符"),
                                 ({"id": ORCH_A, "text": "   "}, "訊息是空的"),
                                 ({"id": ORCH_A}, "訊息是空的")]:
                code, j = self.post("/api/orch/tell", body)
                self.assertEqual(code, 400, body)
                self.assertIn(needle, j["message"], body)
            told.assert_not_called()

    def test_orch_tell_needs_token_and_local_origin(self):
        boom = mock.Mock(side_effect=AssertionError("守門沒擋住，端點被執行了"))
        with mock.patch.object(panel, "do_tell", boom):
            self.assertEqual(self.post("/api/orch/tell", {"id": ORCH_A, "text": "x"},
                                       token=False)[0], 403)
            for bad in ("https://evil.example", "null", f"http://127.0.0.1:{panel.PORT + 1}"):
                code, j = self.post("/api/orch/tell", {"id": ORCH_A, "text": "x"}, origin=bad)
                self.assertEqual((code, j.get("error")), (403, "bad origin"), bad)
        boom.assert_not_called()
        with mock.patch.object(panel, "do_tell", return_value=(True, "ok")):
            self.assertEqual(self.post("/api/orch/tell", {"id": ORCH_A, "text": "x"},
                                       origin=f"http://127.0.0.1:{panel.PORT}")[0], 200)

    def test_plain_tell_also_refuses_orchestrators(self):
        """`/api/tell` 也要擋。**不是重複的守門，是把門收成一個**：
        入口的開關只管得住 `/api/orch/tell`，這裡不擋的話關掉開關還是寫得進去。"""
        told = mock.Mock(return_value=(True, "已投遞。"))
        with mock.patch.object(panel, "do_tell", told):
            code, j = self.post("/api/tell", {"id": ORCH_A, "text": "hi"})
            self.assertEqual(code, 400)
            self.assertIn("是 orchestrator", j["message"])
            self.assertIn("/api/orch/tell", j["message"], "拒絕訊息要指出唯一那扇門在哪")
            told.assert_not_called()
            # 對照組：一般 worker 照舊走得通
            self.assertEqual(self.post("/api/tell", {"id": WORKER, "text": "hi"})[0], 200)
            told.assert_called_once_with(WORKER, "hi")

    # ── 入口的開關（PANEL_ORCH_ENTRY=0）────────────────────
    def test_switch_off_closes_endpoints_and_narrows_the_terminal_allowlist(self):
        """關掉時消失三件事；**保護不受開關影響**，一律成立。"""
        board = {"cats": [{"id": WORKER, "group": "waiting"}]}
        boom = mock.Mock(side_effect=AssertionError("入口關了還是走到 do_tell"))
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", False), \
             mock.patch.object(panel, "do_tell", boom), \
             mock.patch.object(panel, "state", return_value=board):
            code, j = self.post("/api/orch/tell", {"id": ORCH_A, "text": "x"})
            self.assertEqual(code, 404)
            self.assertIn("PANEL_ORCH_ENTRY=0", j["message"])
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get("/api/orch/primary")
            self.assertEqual(cm.exception.code, 404)
            self.assertEqual(panel._term_allowed_ids(), {WORKER},
                             "關掉時終端放行清單要退回「只有板上未結案」")
            # 保護與開關無關
            with mock.patch.object(panel.subprocess, "run",
                                   mock.Mock(side_effect=AssertionError("不該執行"))):
                self.assertIn("是 orchestrator",
                              self.post("/api/stop", {"id": ORCH_A})[1]["message"])
        boom.assert_not_called()
        # 對照組：開著的時候那兩條在
        with mock.patch.object(panel.inbox, "_agents_all", return_value=[]), \
             mock.patch.object(panel, "state", return_value=board):
            self.assertEqual(self.get("/api/orch/primary")[0], 200)
            self.assertEqual(panel._term_allowed_ids(), {WORKER, ORCH_A, ORCH_B})

    def test_page_carries_the_switch_state(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as r:
            page = r.read().decode()
        self.assertIn('const ORCH_ENTRY = "1"', page)
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", False), \
             urllib.request.urlopen(self.base + "/", timeout=10) as r:
            self.assertIn('const ORCH_ENTRY = ""', r.read().decode())

    # ── 右欄第一格常駐誰 ──────────────────────────────────
    def test_orch_primary_endpoint_returns_only_the_resident_one(self):
        """**這是預設終端的來源**：js/orch.js 拿這個 id 交給 right-term.setOrchestrator。
        端點掉了右欄第一格就沒有 id 可用（2026-09-16 移除那塊 UI 時查證的第一件事）。"""
        os.makedirs(os.path.join(panel_orch.JOBS_DIR, ORCH_A), exist_ok=True)
        with mock.patch.object(panel.inbox, "_agents_all",
                               return_value=[{"id": ORCH_A, "state": "working", "name": "orch v2"}]):
            code, j = self.get("/api/orch/primary")
        self.assertEqual(code, 200)
        self.assertEqual((j["primary"], j["label"]), (ORCH_A, "orch v2"))
        self.assertNotIn("path", j)
        self.assertNotIn(_TMP, json.dumps(j, ensure_ascii=False))
        # 舊端點不留著沒人用；整份狀態也不再交給面板 origin
        self.assertEqual(set(j) & {"items", "allowed", "forbidden"}, set())
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/orch")
        self.assertEqual(cm.exception.code, 404)

    # ── 本機層 ────────────────────────────────────────────
    def test_local_only_posts_are_refused_from_a_non_local_peer(self):
        """把判準換成「說不是本機」，逐條確認被擋、而且沒有任何副作用。"""
        boom = mock.Mock(side_effect=AssertionError("本機層檢查沒擋住，端點被執行了"))
        with mock.patch.object(panel, "_is_loopback", return_value=False), \
             mock.patch.object(panel, "attach", boom), \
             mock.patch.object(panel, "board_refresh", boom), \
             mock.patch.object(panel, "_wake_worker", boom), \
             mock.patch.object(panel.subprocess, "run", boom), \
             mock.patch.object(panel.panel_respawn, "respawn", boom), \
             mock.patch.object(panel, "_remove_session", boom), \
             mock.patch.object(panel, "_restore_run", boom):
            for path in sorted(panel.LOCAL_ONLY_POSTS):
                code, j = self.post(path, {"id": WORKER, "text": "x"})
                self.assertEqual((code, j.get("error")), (403, "local only"), path)
        boom.assert_not_called()
        # 對照組：同樣的呼叫，判準說是本機時走得下去（這裡只要不是 403 local only）
        with mock.patch.object(panel, "board_refresh", return_value=(True, "ok")):
            code, j = self.post("/api/board/refresh", {})
        self.assertEqual((code, j["ok"]), (200, True))

    def test_restore_run_is_local_layer_preview_is_remote_layer(self):
        """Leon 2026-09-14 裁示：全部復原的**執行**歸本機層（會開行程），**預覽**留在遠端層。
        三條，每條都有對照：遠端執行被拒／本機執行照舊；遠端預覽允許。"""
        run = mock.Mock(return_value=(200, {"ok": True, "job": "fixture-job"}))
        preview = mock.Mock(return_value={"items": [], "counts": {}, "plan_hash": "a" * 64})
        body = {"plan_hash": "a" * 64, "items": [{"id": WORKER, "action": "wake"}]}
        with mock.patch.object(panel, "_restore_run", run), \
             mock.patch.object(panel.panel_restore, "preview", preview):
            # 遠端層：執行被拒，而且沒有走到 _restore_run
            with mock.patch.object(panel, "_is_loopback", return_value=False):
                code, j = self.post("/api/restore/run", body)
                self.assertEqual((code, j.get("error")), (403, "local only"))
                run.assert_not_called()
                # 遠端層：預覽照樣拿得到（GET，零副作用）
                code, pv = self.get("/api/restore/preview")
                self.assertEqual(code, 200)
                self.assertEqual(pv["plan_hash"], "a" * 64)
                preview.assert_called_once()
            # 對照組／本機層：同一個執行請求照舊走到 _restore_run
            code, j = self.post("/api/restore/run", body)
            self.assertEqual((code, j["ok"], j["job"]), (200, True, "fixture-job"))
            run.assert_called_once_with(body)

    def test_remote_layer_posts_are_not_gated_by_locality(self):
        """遠端層不受這一道影響——否則將來接上 Tailscale 時手機什麼都做不了。"""
        with mock.patch.object(panel, "_is_loopback", return_value=False), \
             mock.patch.object(panel, "do_tell", return_value=(True, "ok")):
            self.assertEqual(self.post("/api/orch/tell", {"id": ORCH_A, "text": "x"})[0], 200)
            self.assertEqual(self.post("/api/note", {"id": WORKER, "text": "x"})[0], 200)


def _term_post(port, path, body):
    data = json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Origin", f"http://127.0.0.1:{port}")
    req.add_header("Sec-Fetch-Site", "same-origin")
    req.add_header("X-Term-Token", term.TERM_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read() or b"{}")


class TermLocalGateTest(unittest.TestCase):
    """終端那一側整個是本機層：GET 與 POST 都擋。**GET 也要擋**，因為
    `/term` 那一頁帶著 TERM_TOKEN——只擋 POST 等於沒擋。"""

    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.srv = term.make_server(cls.port, lambda: {ORCH_A})
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def nav(self, path):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        req.add_header("Sec-Fetch-Dest", "document")
        req.add_header("Sec-Fetch-Site", "same-site")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_non_local_peer_is_refused_on_get_and_post_and_leaks_no_token(self):
        boom = mock.Mock(side_effect=AssertionError("本機層檢查沒擋住，真的去開 PTY 了"))
        code, page = self.nav(f"/term?id={ORCH_A}")
        self.assertEqual(code, 200, "對照組：本機導覽拿得到那一頁")
        self.assertIn(term.TERM_TOKEN.encode(), page)
        with mock.patch.object(term, "_is_loopback", return_value=False), \
             mock.patch.object(term.MANAGER, "open", boom):
            code, body = self.nav(f"/term?id={ORCH_A}")
            self.assertEqual(code, 403)
            self.assertNotIn(term.TERM_TOKEN.encode(), body, "被擋的 GET 不准洩出 token")
            code, j = _term_post(self.port, "/api/term/open", {"id": ORCH_A})
            self.assertEqual((code, j.get("message")), (403, "local only"))
        boom.assert_not_called()


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
