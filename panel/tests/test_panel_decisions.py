#!/usr/bin/env python3
"""決策收件匣的後端測試（panel_decisions.py＋panel.py 的兩條 POST、一條 GET）。

跑法：python3 -m unittest tests.test_panel_decisions -v

隔離：決策檔、jobs、登記檔一律是暫存路徑——**不准碰真的 ~/.claude/jobs/*/inbox**
（寫進去就等於真的對某支 session 說話）與真的 ~/.claude/panel-decisions.json。
每一組「被拒絕」都配一組「同樣的東西改成合法就會過」的對照組（負對照），
證明拒絕是因為那一個欄位，不是因為測試環境本來就會失敗。
"""
import atexit
import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-decisions-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
_REAL_JOBS = os.path.expanduser("~/.claude/jobs")
_REAL_DECISIONS = os.path.expanduser("~/.claude/panel-decisions.json")
os.environ.setdefault("PANEL_ORCH_REGISTRY", os.path.join(_TMP, "dispatch-orchestrators"))
os.environ.setdefault("PANEL_NOTES_PATH", os.path.join(_TMP, "notes", "panel-notes.json"))
os.environ.setdefault("PANEL_DECISIONS_PATH", os.path.join(_TMP, "decisions", "panel-decisions.json"))
os.environ.setdefault("PANEL_TRACKING_DIR", os.path.join(_TMP, "tracking"))
os.environ.setdefault("PANEL_PROJECTS_DIR", os.path.join(_TMP, "projects"))
os.environ.setdefault("PANEL_JOBS_DIR", os.path.join(_TMP, "jobs"))
os.environ["PANEL_HEADLESS"] = "1"
if not os.environ.get("PANEL_PORT"):
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import panel_decisions as pd   # noqa: E402  不 import panel_orch（它的 add 只在 CLI 防呆時才延後 import）

# panel／panel_inbox／panel_orch **延後到 HttpTest.setUpClass 才 import**：`unittest discover` 會先把
# 所有測試檔 import 完才開始跑，而 panel_orch.REGISTRY 在 import 當下就從環境變數定死。
# 這支檔名排在 test_panel_orch 前面，在模組層 import 會搶先把它的登記檔路徑定成這裡的暫存路徑，
# test_panel_orch 就接連失敗（實測 28 條）。
panel = panel_inbox = panel_orch = None

ORCH = "0a1b2c3d"
WORKER = "abcd1234"


def fields(**kw):
    base = {"session": WORKER, "title": "要不要把 #7486 同步回 develop？",
            "question": "## 背景\n- main 有、develop 沒有\n```\ngit log\n```",
            "options": [{"key": "yes", "text": "開同步 PR"}, {"key": "no", "text": "不用"}],
            "recommend": "yes", "ref": "#7486", "links": ["https://github.com/x/y/pull/7486", "~/lab/x.md"],
            "urgency": "normal"}
    base.update(kw)
    return base


class Recorder:
    """假的 deliver：記下每一次（sid, text, tag），可指定哪些 sid 會失敗。"""

    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def __call__(self, sid, text, tag):
        self.calls.append((sid, text, tag))
        return (False, "模擬失敗") if sid in self.fail else (True, "已投遞")


def orch_ok():
    return ORCH, ""


def orch_none():
    return None, "登記檔裡沒有還在的 orchestrator"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="case-", dir=_TMP)
        self.path = os.path.join(self.dir, "panel-decisions.json")
        self.assertNotEqual(os.path.realpath(self.path), os.path.realpath(_REAL_DECISIONS))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def add(self, **kw):
        ok, msg, did = pd.add(fields(**kw), path=self.path)
        self.assertTrue(ok, msg)
        return did

    def raw(self):
        with open(self.path, "rb") as fh:
            return fh.read()

    def status(self, did):
        return next(d for d in pd.listing(self.path) if d["id"] == did)["status"]


class AddValidationTest(Base):
    def test_add_then_list_roundtrip_and_private_mode(self):
        did = self.add()
        self.assertRegex(did, r"^[0-9a-f]{12}$")
        [d] = pd.listing(self.path)
        self.assertEqual((d["status"], d["recommend"], d["session"], d["ref"]), ("open", "yes", WORKER, "#7486"))
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")

    def test_each_bad_field_is_rejected_and_file_untouched(self):
        self.add()
        before = self.raw()
        cases = {
            "空標題": dict(title="  "),
            "標題過長": dict(title="x" * (pd.MAX_TITLE + 1)),
            "標題有控制字元": dict(title="a\x1b[31mb"),
            "問題過大": dict(question="字" * (pd.MAX_QUESTION_BYTES // 3 + 1)),
            "問題空": dict(question=""),
            "選項太多": dict(options=[{"key": f"k{i}", "text": "t"} for i in range(7)], recommend="k0"),
            "選項 key 重複": dict(options=[{"key": "a", "text": "1"}, {"key": "a", "text": "2"}], recommend="a"),
            "選項 key 不合法": dict(options=[{"key": "a b", "text": "1"}], recommend="a b"),
            "有選項沒建議": dict(recommend=""),
            "建議不在選項裡": dict(recommend="maybe"),
            "沒選項卻有建議": dict(options=[], recommend="yes"),
            "session 不是 8 hex": dict(session="ABCD1234"),
            "連結是 javascript:": dict(links=["javascript:alert(1)"]),
            "連結太多": dict(links=["https://a.b/"] * 6),
            "urgency 亂寫": dict(urgency="now"),
        }
        for name, bad in cases.items():
            with self.subTest(name):
                ok, msg, did = pd.add(fields(**bad), path=self.path)
                self.assertFalse(ok, name)
                self.assertEqual(did, "")
                self.assertTrue(msg)
        self.assertEqual(self.raw(), before, "被拒絕的 add 一個 byte 都不寫")

    def test_boundaries_accepted_negative_control(self):
        """負對照：剛好在上限上的值要過——證明上面被拒絕的是「超過」，不是「有這個欄位」。"""
        self.add(title="x" * pd.MAX_TITLE, question="a" * pd.MAX_QUESTION_BYTES,
                 options=[{"key": f"k{i}", "text": "t"} for i in range(6)], recommend="k5",
                 links=["https://a.b/"] * 5, session="", urgency="urgent")
        self.add(options=[], recommend="")          # 0 個選項＝純文字回覆
        self.assertEqual(len(pd.listing(self.path)), 2)

    def test_over_open_limit_rejected_then_ok_after_answer(self):
        with mock.patch.object(pd, "MAX_OPEN", 2):
            first = self.add()
            self.add()
            ok, msg, _ = pd.add(fields(), path=self.path)
            self.assertFalse(ok)
            self.assertIn("未回覆", msg)
            # 對照：回覆掉一則之後就有空位
            code, _ = pd.answer(first, {"choice": "yes"}, Recorder(), orch_ok, frozenset(), path=self.path)
            self.assertEqual(code, 200)
            self.assertTrue(pd.add(fields(), path=self.path)[0])

    def test_over_total_limit_rejected_then_prune_frees(self):
        with mock.patch.object(pd, "MAX_DECISIONS", 2):
            a = self.add()
            self.add()
            self.assertFalse(pd.add(fields(), path=self.path)[0])
            pd.answer(a, {"choice": "no"}, Recorder(), orch_ok, frozenset(), path=self.path)
            ok, msg, gone = pd.prune(0, path=self.path,
                                     now=datetime.datetime.now().astimezone() + datetime.timedelta(seconds=5))
            self.assertEqual(gone, 1, msg)
            self.assertTrue(pd.add(fields(), path=self.path)[0])
            self.assertEqual(sum(d["status"] == "open" for d in pd.listing(self.path)), 2, "prune 不碰 open")


class CorruptFileTest(Base):
    def test_corrupt_file_never_overwritten(self):
        for name, content in (("壞 JSON", b"{not json"), ("最外層是 list", b"[]"),
                              ("版本不對", b'{"version": 9, "decisions": {}}')):
            with self.subTest(name):
                with open(self.path, "wb") as fh:
                    fh.write(content)
                ok, msg, _ = pd.add(fields(), path=self.path)
                self.assertFalse(ok)
                self.assertIn("不覆寫", msg)
                self.assertEqual(self.raw(), content)
                with self.assertRaises(pd.DecisionsError):
                    pd.listing(self.path)
                code, payload = pd.answer("0" * 12, {"choice": "yes"}, Recorder(), orch_ok, frozenset(), path=self.path)
                self.assertEqual(code, 409)
                self.assertEqual(self.raw(), content)
        # 負對照：同一個路徑換成好的檔就寫得進去
        with open(self.path, "wb") as fh:
            fh.write(b'{"version": 1, "decisions": {}}')
        self.assertTrue(pd.add(fields(), path=self.path)[0])

    def test_malformed_entry_hidden_but_kept(self):
        did = self.add()
        data = json.loads(self.raw())
        data["decisions"]["ffffffffffff"] = {"id": "ffffffffffff", "title": "<b>", "status": "open"}  # 缺 question
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual([d["id"] for d in pd.listing(self.path)], [did])
        self.add()
        self.assertIn("ffffffffffff", json.loads(self.raw())["decisions"], "壞的那一筆留在檔案裡，不刪別人的資料")


class FlockTest(Base):
    HOLD = ("import fcntl,sys,time\n"
            "fh=open(sys.argv[1]+'.lock','a');fcntl.flock(fh,fcntl.LOCK_EX)\n"
            "print('held',flush=True);time.sleep(float(sys.argv[2]))\n")

    def test_other_process_holding_lock_blocks_writer(self):
        self.add()
        holder = subprocess.Popen([sys.executable, "-c", self.HOLD, self.path, "1.2"], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            t0 = time.monotonic()
            self.add()
            waited = time.monotonic() - t0
        finally:
            holder.wait(10)
            holder.stdout.close()
        self.assertGreater(waited, 0.8, "別的行程拿著 flock 時，寫入要等它放掉")

    def test_no_holder_is_fast_negative_control(self):
        t0 = time.monotonic()
        self.add()
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_concurrent_processes_lose_nothing(self):
        script = ("import sys;sys.path.insert(0,sys.argv[1]);import panel_decisions as pd\n"
                  "for i in range(5):\n"
                  "  ok,m,_=pd.add({'title':'t','question':'q'},path=sys.argv[2]);assert ok,m\n")
        procs = [subprocess.Popen([sys.executable, "-c", script, ROOT, self.path]) for _ in range(4)]
        for p in procs:
            self.assertEqual(p.wait(30), 0)
        self.assertEqual(len(pd.listing(self.path)), 20, "4 支行程各寫 5 筆，一筆都不能掉")


class AnswerTest(Base):
    def test_default_goes_to_orchestrator_only_with_id_and_title(self):
        did = self.add()
        rec = Recorder()
        code, payload = pd.answer(did, {"choice": "no", "text": "理由是 X"}, rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200, payload)
        [(sid, text, tag)] = rec.calls
        self.assertEqual((sid, tag), (ORCH, f"dec-{did}-int"))          # Leon 回答決策＝interrupt（§5.7）
        self.assertTrue(text.startswith(f"[決策 {did}] 要不要把 #7486 同步回 develop？"))
        self.assertIn("選擇：no — 不用（你建議的是 yes）", text)
        self.assertIn("理由是 X", text)
        self.assertIn("沒有直接送給來源 session", text)
        d = payload["decision"]
        self.assertEqual((d["status"], d["answer"]["choice"]), ("answered", "no"))
        self.assertEqual(self.status(did), "answered")

    def test_request_cannot_choose_recipient(self):
        did = self.add()
        rec = Recorder()
        code, _ = pd.answer(did, {"choice": "yes", "to": "deadbeef", "id": "deadbeef", "session": "deadbeef"},
                            rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200)
        self.assertEqual([c[0] for c in rec.calls], [ORCH], "請求裡的 to／id／session 一律忽略")

    def test_also_session_goes_to_registered_session_only(self):
        did = self.add()
        rec = Recorder()
        code, payload = pd.answer(did, {"choice": "yes", "also_session": True}, rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200, payload)
        self.assertEqual([c[0] for c in rec.calls], [ORCH, WORKER])
        self.assertIn("已同時直接送給來源 session", rec.calls[0][1])

    def test_also_session_refused_without_session_or_when_session_is_orchestrator(self):
        for name, session, ids in (("沒登記 session", "", frozenset()), ("來源就是 orchestrator", ORCH, frozenset({ORCH}))):
            with self.subTest(name):
                did = self.add(session=session)
                rec = Recorder()
                code, _ = pd.answer(did, {"choice": "yes", "also_session": True}, rec, orch_ok, ids, path=self.path)
                self.assertEqual(code, 400)
                self.assertEqual(rec.calls, [], "被拒絕時一則都不送")
                self.assertEqual(self.status(did), "open")
                # 負對照：同一則不勾 also_session 就送得出去
                self.assertEqual(pd.answer(did, {"choice": "yes"}, rec, orch_ok, ids, path=self.path)[0], 200)

    def test_invalid_answers_rejected_before_sending(self):
        did = self.add()
        rec = Recorder()
        for name, body in (("兩者皆空", {"choice": "", "text": "  "}), ("choice 不是選項", {"choice": "maybe"}),
                           ("choice 格式壞", {"choice": "a b"}),
                           ("文字過長", {"text": "a" * (pd.MAX_ANSWER_BYTES + 1)}),
                           ("text 不是字串", {"text": 5}), ("also_session 不是 bool", {"choice": "yes", "also_session": "yes"})):
            with self.subTest(name):
                code, _ = pd.answer(did, body, rec, orch_ok, frozenset(), path=self.path)
                self.assertEqual(code, 400, name)
        self.assertEqual(rec.calls, [])
        self.assertEqual(self.status(did), "open")
        # 負對照：剛好上限的文字、只有文字沒有選項都可以
        self.assertEqual(pd.answer(did, {"text": "a" * pd.MAX_ANSWER_BYTES}, rec, orch_ok, frozenset(), path=self.path)[0], 200)

    def test_second_answer_is_409_and_sends_nothing(self):
        did = self.add()
        rec = Recorder()
        pd.answer(did, {"choice": "yes"}, rec, orch_ok, frozenset(), path=self.path)
        code, _ = pd.answer(did, {"choice": "no"}, rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 409)
        self.assertEqual(len(rec.calls), 1, "連按兩次不會送兩次")

    def test_no_orchestrator_or_delivery_failure_keeps_open(self):
        did = self.add()
        rec = Recorder()
        self.assertEqual(pd.answer(did, {"choice": "yes"}, rec, orch_none, frozenset(), path=self.path)[0], 409)
        self.assertEqual(rec.calls, [])
        failing = Recorder(fail={ORCH})
        code, payload = pd.answer(did, {"choice": "yes", "also_session": True}, failing, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 502)
        self.assertEqual([c[0] for c in failing.calls], [ORCH], "orchestrator 送不出去就不送來源 session")
        self.assertEqual(self.status(did), "open")

    def test_session_failure_after_orchestrator_is_recorded_not_hidden(self):
        did = self.add()
        code, payload = pd.answer(did, {"choice": "yes", "also_session": True}, Recorder(fail={WORKER}),
                                  orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200)
        self.assertEqual([(x["to"], x["ok"]) for x in payload["decision"]["answer"]["delivered"]],
                         [("orchestrator", True), ("session", False)])
        self.assertIn("失敗", payload["message"])

    def test_unknown_or_bad_id(self):
        self.add()
        self.assertEqual(pd.answer("0" * 12, {"choice": "yes"}, Recorder(), orch_ok, frozenset(), path=self.path)[0], 404)
        self.assertEqual(pd.answer("../../etc", {"choice": "yes"}, Recorder(), orch_ok, frozenset(), path=self.path)[0], 400)


class WithdrawTest(Base):
    def test_withdraw_open_notifies_orchestrator(self):
        did = self.add()
        rec = Recorder()
        code, payload = pd.withdraw(did, {}, rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200, payload)
        [(sid, text, tag)] = rec.calls
        self.assertEqual((sid, tag), (ORCH, f"dec-{did}-wd"))
        self.assertIn("不要再等", text)
        self.assertEqual(self.status(did), "withdrawn")
        self.assertEqual(pd.withdraw(did, {}, rec, orch_ok, frozenset(), path=self.path)[0], 409)
        self.assertEqual(pd.answer(did, {"choice": "yes"}, rec, orch_ok, frozenset(), path=self.path)[0], 409,
                         "撤回之後不能再回覆")

    def test_withdraw_answered_notifies_session_it_was_sent_to(self):
        did = self.add()
        pd.answer(did, {"choice": "yes", "also_session": True}, Recorder(), orch_ok, frozenset(), path=self.path)
        rec = Recorder()
        code, _ = pd.withdraw(did, {"reason": "看錯了"}, rec, orch_ok, frozenset(), path=self.path)
        self.assertEqual(code, 200)
        self.assertEqual([c[0] for c in rec.calls], [ORCH, WORKER])
        self.assertIn("先不要照那個回覆執行", rec.calls[0][1])
        # 負對照：回覆時沒勾 also_session，撤回就只通知 orchestrator
        did2 = self.add()
        pd.answer(did2, {"choice": "yes"}, Recorder(), orch_ok, frozenset(), path=self.path)
        rec2 = Recorder()
        pd.withdraw(did2, {}, rec2, orch_ok, frozenset(), path=self.path)
        self.assertEqual([c[0] for c in rec2.calls], [ORCH])

    def test_withdraw_without_orchestrator_still_withdraws_and_says_so(self):
        did = self.add()
        code, payload = pd.withdraw(did, {}, Recorder(), orch_none, frozenset(), path=self.path)
        self.assertEqual(code, 200)
        self.assertIn("找不到現任 orchestrator", payload["message"])


class CliTest(Base):
    def run_cli(self, args, job_dir=None, registry=""):
        env = dict(os.environ, PANEL_DECISIONS_PATH=self.path,
                   PANEL_ORCH_REGISTRY=os.path.join(self.dir, "registry"))
        with open(env["PANEL_ORCH_REGISTRY"], "w", encoding="utf-8") as fh:
            fh.write(registry)
        env.pop("CLAUDE_JOB_DIR", None)
        if job_dir:
            env["CLAUDE_JOB_DIR"] = job_dir
        return subprocess.run([sys.executable, os.path.join(ROOT, "panel_decisions.py")] + args,
                              env=env, capture_output=True, text=True, timeout=30)

    ADD = ["add", "--session", WORKER, "--title", "T", "--question", "Q", "--option", "a=甲", "--option",
           "b=乙=丙", "--recommend", "a", "--ref", "#1", "--context-link", "https://x.y/1", "--urgent"]

    def test_add_from_terminal(self):
        r = self.run_cli(self.ADD)
        self.assertEqual(r.returncode, 0, r.stderr)
        [d] = pd.listing(self.path)
        self.assertEqual(d["id"], r.stdout.strip())
        self.assertEqual(d["options"][1], {"key": "b", "text": "乙=丙"})
        self.assertEqual(d["urgency"], "urgent")

    def test_worker_job_refused_orchestrator_job_allowed(self):
        r = self.run_cli(self.ADD, job_dir=os.path.join(self.dir, "jobs", WORKER), registry=f"{ORCH}\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("不在 orchestrator 登記檔", r.stderr)
        self.assertFalse(os.path.exists(self.path), "被拒絕時不建檔")
        # 負對照：同一條指令，job 換成登記檔裡的 orchestrator 就過
        r = self.run_cli(self.ADD, job_dir=os.path.join(self.dir, "jobs", ORCH), registry=f"{ORCH}\n")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_bad_input_exit_1(self):
        r = self.run_cli(["add", "--title", "T", "--question", "Q", "--option", "a=1"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("--recommend", r.stderr)

    def test_cli_withdraw_sends_nothing(self):
        did = self.add()
        r = self.run_cli(["withdraw", did, "--reason", "不成立了"])
        self.assertEqual(r.returncode, 0, r.stderr)
        [d] = pd.listing(self.path)
        self.assertEqual((d["status"], d["withdrawn_by"]), ("withdrawn", "cli"))


class HttpTest(unittest.TestCase):
    """真的起 panel.Handler：CSRF 四道、只有兩條 POST、回覆真的寫進（暫存的）orchestrator inbox。"""

    @classmethod
    def setUpClass(cls):
        global panel, panel_inbox, panel_orch
        import panel as _panel
        import panel_inbox as _panel_inbox
        import panel_orch as _panel_orch
        panel, panel_inbox, panel_orch = _panel, _panel_inbox, _panel_orch
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        cls.base = f"http://127.0.0.1:{panel.PORT}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="http-", dir=_TMP)
        self.jobs = os.path.join(self.root, "jobs")
        self.assertNotEqual(os.path.realpath(self.jobs), os.path.realpath(_REAL_JOBS))
        for sid in (ORCH, WORKER):
            os.makedirs(os.path.join(self.jobs, sid))
        self.registry = os.path.join(self.root, "registry")
        with open(self.registry, "w", encoding="utf-8") as fh:
            fh.write(f"{ORCH}  # orchestrator\n")
        self.path = os.path.join(self.root, "panel-decisions.json")
        self.patches = [mock.patch.object(panel_orch, "REGISTRY", self.registry),
                        mock.patch.object(panel_orch, "JOBS_DIR", self.jobs),
                        mock.patch.object(panel_inbox, "JOBS_DIR", self.jobs),
                        mock.patch.object(pd, "DECISIONS_PATH", self.path),
                        mock.patch.object(panel._OrchSources, "agents",
                                          staticmethod(lambda: [{"id": ORCH, "state": "working"}]))]
        for p in self.patches:
            p.start()
        ok, msg, self.did = pd.add(fields())
        self.assertTrue(ok, msg)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def post(self, path, body, headers=None, token=True):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Panel-Token", panel.TOKEN)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def inbox(self, sid):
        box = os.path.join(self.jobs, sid, "inbox")
        return sorted(os.listdir(box)) if os.path.isdir(box) else []

    def test_get_lists_decisions(self):
        with urllib.request.urlopen(self.base + "/api/decisions", timeout=10) as r:
            data = json.loads(r.read())
        self.assertEqual([d["id"] for d in data["decisions"]], [self.did])
        self.assertEqual(data["error"], "")

    def test_answer_with_browser_headers_writes_orchestrator_inbox(self):
        code, payload = self.post(f"/api/decisions/{self.did}/answer", {"choice": "yes", "text": "go"},
                                  {"Origin": self.base, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(code, 200, payload)
        [name] = self.inbox(ORCH)
        self.assertTrue(name.endswith(f"-dec-{self.did}-int-panel.md"), name)
        with open(os.path.join(self.jobs, ORCH, "inbox", name), encoding="utf-8") as fh:
            self.assertTrue(fh.read().startswith(f"[決策 {self.did}] "))
        self.assertEqual(self.inbox(WORKER), [], "預設不送來源 session")

    def test_csrf_guards_each_reject_and_nothing_is_sent(self):
        path = f"/api/decisions/{self.did}/answer"
        cases = {
            "沒有 token": ({}, False),
            "token 錯": ({"X-Panel-Token": "nope"}, False),
            "Origin 是 evil.com": ({"Origin": "http://evil.com"}, True),
            "Origin 是 null": ({"Origin": "null"}, True),
            "Host 是 evil.com（rebinding）": ({"Host": "evil.com"}, True),
            "Sec-Fetch-Site cross-site": ({"Sec-Fetch-Site": "cross-site"}, True),
        }
        for name, (headers, token) in cases.items():
            with self.subTest(name):
                code, _ = self.post(path, {"choice": "yes"}, headers, token=token)
                self.assertEqual(code, 403, name)
                self.assertEqual(self.inbox(ORCH), [])
                self.assertEqual(pd.listing()[0]["status"], "open")
        # 負對照：全部正確 → 200（證明上面的 403 是那一道擋的，不是端點本來就壞）
        self.assertEqual(self.post(path, {"choice": "yes"}, {"Origin": self.base})[0], 200)

    def test_withdraw_endpoint_has_same_guards(self):
        path = f"/api/decisions/{self.did}/withdraw"
        self.assertEqual(self.post(path, {}, {"Origin": "http://evil.com"})[0], 403)
        self.assertEqual(self.post(path, {}, token=False)[0], 403)
        self.assertEqual(pd.listing()[0]["status"], "open")
        self.assertEqual(self.post(path, {}, {"Origin": self.base})[0], 200)
        self.assertEqual(pd.listing()[0]["status"], "withdrawn")
        self.assertEqual(len(self.inbox(ORCH)), 1)

    def test_only_two_actions_exist(self):
        for path in (f"/api/decisions/{self.did}/delete", f"/api/decisions/{self.did}/send",
                     "/api/decisions/ZZZZZZZZZZZZ/answer", f"/api/decisions/{self.did}/answer/x", "/api/decisions/"):
            with self.subTest(path):
                self.assertEqual(self.post(path, {"choice": "yes"})[0], 404)
        self.assertEqual(self.inbox(ORCH), [])

    def test_also_session_and_body_recipient_ignored(self):
        code, payload = self.post(f"/api/decisions/{self.did}/answer",
                                  {"choice": "yes", "also_session": True, "to": "deadbeef", "id": "deadbeef"})
        self.assertEqual(code, 200, payload)
        self.assertEqual(len(self.inbox(ORCH)), 1)
        self.assertEqual(len(self.inbox(WORKER)), 1)
        self.assertFalse(os.path.exists(os.path.join(self.jobs, "deadbeef")))

    def test_oversized_text_rejected_not_truncated(self):
        code, payload = self.post(f"/api/decisions/{self.did}/answer", {"text": "a" * (pd.MAX_ANSWER_BYTES + 1)})
        self.assertEqual(code, 400)
        self.assertIn("沒有截斷", payload["message"])
        self.assertEqual(self.inbox(ORCH), [])

    def test_orchestrator_gone_keeps_open(self):
        with mock.patch.object(panel._OrchSources, "agents", staticmethod(lambda: [])):
            code, payload = self.post(f"/api/decisions/{self.did}/answer", {"choice": "yes"})
        self.assertEqual(code, 409, payload)
        self.assertEqual(pd.listing()[0]["status"], "open")

    def test_orch_entry_disabled_404(self):
        with mock.patch.object(panel, "ORCH_ENTRY_ENABLED", False):
            self.assertEqual(self.post(f"/api/decisions/{self.did}/answer", {"choice": "yes"})[0], 404)
        self.assertEqual(self.inbox(ORCH), [])


# 不用 tearDownModule 清：`unittest discover` 把所有測試檔放在同一個行程，
# 上面的 os.environ.setdefault 是「先 import 的贏」——別的測試檔（例如 test_panel_orch）
# 可能正用著這個暫存目錄當登記檔／jobs。模組收尾就刪會讓它們的測試接連失敗（實測 28 條）。
atexit.register(shutil.rmtree, _TMP, True)


if __name__ == "__main__":
    unittest.main()
