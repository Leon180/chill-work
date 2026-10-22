"""報告檢視（panel_mail）：區塊切分、評論驗證、評論信內文、存＋投遞。指標倉一律在暫存目錄。

    python3 -m unittest tests/test_panel_mail.py -v
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
_TMP = tempfile.mkdtemp(prefix="panel-mail-test-")
os.environ["ORCH_MAIL_DIR"] = os.path.join(_TMP, "store")
import panel_mail as pm    # noqa: E402

REPORT = "# 報告\n\n## TL;DR\n- 第一點\n- 第二點\n\n## 細節\n第一行\n第二行\n\n```\ncode 1\n\ncode 2\n```\n\n最後一段。\n"
AUTHOR = "abcd1234"
BLK = pm.blocks(REPORT)


def anchor(block, exact, start=None, end=None):
    a = {"block": block, "quote": {"exact": exact, "prefix": "", "suffix": ""}}
    if start is not None:
        a["position"] = {"start": start, "end": end}
    return a


class BlocksTest(unittest.TestCase):
    def test_blank_lines_split_and_fences_stay_whole(self):
        b = pm.blocks(REPORT)
        self.assertEqual(b[0], "# 報告")
        self.assertEqual(b[1], "## TL;DR\n- 第一點\n- 第二點")
        self.assertIn("code 1\n\ncode 2", b[3])          # 圍欄裡的空行不切
        self.assertEqual(b[-1], "最後一段。")
        self.assertEqual(len(b), 5)


class ValidateTest(unittest.TestCase):
    def test_overall_or_comments_required(self):
        with self.assertRaises(pm.MailViewError):
            pm.validate_review({}, BLK)
        overall, comments = pm.validate_review({"overall": "  整體 OK  "}, BLK)
        self.assertEqual((overall, comments), ("整體 OK", []))

    def test_anchor_bounds_and_shape(self):
        _, c = pm.validate_review({"comments": [{"anchor": anchor(2, "第一行", 6, 9), "text": "這裡要改"}]}, BLK)
        self.assertEqual(c[0]["anchor"]["quote"]["type"], "TextQuoteSelector")
        self.assertEqual(c[0]["anchor"]["position"], {"type": "TextPositionSelector", "start": 6, "end": 9})
        for bad in (anchor(9, "x"), anchor(-1, "x"), anchor(1, ""), {"block": True, "quote": {"exact": "x"}}, "nope"):
            with self.subTest(bad=bad), self.assertRaises(pm.MailViewError):
                pm.validate_review({"comments": [{"anchor": bad, "text": "t"}]}, BLK)

    def test_position_must_match_exact(self):
        """報告不會變，所以位移對不上＝前端算錯，直接拒絕（不做模糊比對）。對照：對得上就過（上一則測試）。"""
        with self.assertRaisesRegex(pm.MailViewError, "對不上"):
            pm.validate_review({"comments": [{"anchor": anchor(2, "第一行", 7, 10), "text": "t"}]}, BLK)

    def test_exact_must_be_in_block_when_no_position(self):
        with self.assertRaisesRegex(pm.MailViewError, "不在這個區塊"):
            pm.validate_review({"comments": [{"anchor": anchor(2, "根本沒這句"), "text": "t"}]}, BLK)

    def test_offsets_are_code_points(self):
        """W3C §4.2.4：以 code point 計。emoji（U+1F600）在 JS 是 2 個 UTF-16 單位、在這裡是 1。"""
        blk = pm.blocks("前 😀 後面這句")
        _, c = pm.validate_review({"comments": [{"anchor": anchor(0, "後面", 4, 6), "text": "t"}]}, blk)
        self.assertEqual(c[0]["anchor"]["position"]["start"], 4)

    def test_bad_position_dropped_not_fatal(self):
        _, c = pm.validate_review({"comments": [{"anchor": anchor(1, "第一點", 9, 3), "text": "t"}]}, BLK)
        self.assertNotIn("position", c[0]["anchor"])

    def test_limits(self):
        with self.assertRaises(pm.MailViewError):
            pm.validate_review({"comments": [{"text": "t"}] * (pm.MAX_COMMENTS + 1)}, BLK)
        with self.assertRaises(pm.MailViewError):
            pm.validate_review({"comments": [{"anchor": None, "text": "   "}]}, BLK)
        _, c = pm.validate_review({"comments": [{"text": "x" * (pm.MAX_TEXT + 50)}]}, BLK)
        self.assertEqual(len(c[0]["text"]), pm.MAX_TEXT)


class ComposeTest(unittest.TestCase):
    def test_review_markdown_quotes_and_tldr(self):
        meta = {"id": "0123456789abcdef", "description": "某報告"}
        text = pm.compose(meta, "整體方向 OK", [{"anchor": pm.validate_anchor(anchor(2, "第一行\n第二行"), BLK), "text": "第二行寫錯"}])
        self.assertIn("## TL;DR", text)
        self.assertIn("> 第一行\n> 第二行", text)          # 原文放引用區塊
        self.assertIn("第 3 段", text)
        self.assertIn("`[mail 0123456789abcdef]`", text)


class ReviewTest(unittest.TestCase):
    def setUp(self):
        # 每個測試一個倉庫：報告內容相同＝id 相同，共用倉庫的話前一個測試的評論會算進來。
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        meta, _, _ = pm.om.put(REPORT, "report", AUTHOR, "orch-work", "測試報告")
        self.mid = meta["id"]
        self.delivered = []

    def deliver(self, sid, text, tag):
        self.delivered.append((sid, text, tag))
        return True, "ok"

    def test_review_stored_as_new_mail_and_pointer_delivered(self):
        code, payload = pm.review(self.mid, {"overall": "整體 OK",
                                             "comments": [{"anchor": anchor(4, "最後一段"), "text": "再補一句"}]}, self.deliver)
        self.assertEqual(code, 200, payload)
        self.assertTrue(payload["delivered"])
        sid, text, tag = self.delivered[0]
        self.assertEqual((sid, tag), (AUTHOR, "mail-review-int"))      # 預設 interrupt（§5.7）
        self.assertRegex(text, r"^\[mail [0-9a-f]{16}\] review from leon: Leon 評論：測試報告 → ")
        self.assertNotIn("\n", text)                         # 投遞的是一行指標，不是整份
        rmeta, rbody = pm.om.read(payload["review"]["id"])
        self.assertEqual((rmeta["kind"], rmeta["ref"], rmeta["to"]), ("review", self.mid, AUTHOR))
        self.assertIn("再補一句", rbody)
        view = pm.read(self.mid)
        self.assertEqual(len(view["reviews"]), 1)
        self.assertEqual(view["blocks"], 5)
        listed = {m["id"]: m for m in pm.listing()["mails"]}
        self.assertEqual(listed[self.mid]["reviews"], 1)
        self.assertNotIn(payload["review"]["id"], listed, "評論信本身不出現在報告清單")

    def test_non_session_author_stored_but_not_delivered(self):
        meta, _, _ = pm.om.put(REPORT + "x", "report", "rachelview", "orch-work", "非 session 寫的")
        code, payload = pm.review(meta["id"], {"overall": "收到"}, self.deliver)
        self.assertEqual(code, 200)
        self.assertFalse(payload["delivered"])
        self.assertEqual(self.delivered, [])
        self.assertIn("不是 session id", payload["message"])

    def test_delivery_failure_reported_review_kept(self):
        code, payload = pm.review(self.mid, {"overall": "投遞會失敗"}, lambda *a: (False, "查無此 job"))
        self.assertEqual(code, 200)
        self.assertFalse(payload["delivered"])
        self.assertIn("查無此 job", payload["message"])
        pm.om.read(payload["review"]["id"])                  # 評論信還是存下來了

    def test_bad_review_rejected_nothing_written(self):
        before = len(os.listdir(pm.om.store_dir()))
        code, payload = pm.review(self.mid, {"comments": [{"anchor": anchor(99, "x"), "text": "t"}]}, self.deliver)
        self.assertEqual(code, 400)
        self.assertEqual(len(os.listdir(pm.om.store_dir())), before)
        self.assertEqual(self.delivered, [])

    def test_unknown_report(self):
        code, _ = pm.review("ffffffffffffffff", {"overall": "x"}, self.deliver)
        self.assertEqual(code, 400)
        with self.assertRaises(pm.MailViewError):
            pm.read("ffffffffffffffff")


class LinkTest(unittest.TestCase):
    """決策 ↔ 報告（Leon：「報告和決策應該要一起」）。"""

    def setUp(self):
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        self.meta, self.path, _ = pm.om.put(REPORT, "report", AUTHOR, "orch-work", "測試報告", ref="#8190")

    def test_explicit_mail_link_wins(self):
        d = {"id": "aaaaaaaaaaaa", "links": [f"~/.claude/orch-mail/{self.meta['id']}.md"], "session": "", "ref": ""}
        self.assertEqual(pm.link_for(d), (self.meta["id"], "link"))

    def test_md_path_link_is_filed_into_store_once(self):
        home = os.path.realpath(os.path.expanduser("~"))
        work = tempfile.mkdtemp(prefix="link-", dir=home if os.access(home, os.W_OK) else None)
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        report = os.path.join(work, "PROPOSAL-x.md")
        with open(report, "w", encoding="utf-8") as handle:
            handle.write("# 提案\n\n內容。\n")
        d = {"id": "bbbbbbbbbbbb", "links": [report], "session": "abcd1234", "ref": ""}
        mid, how = pm.link_for(d)
        self.assertEqual(how, "path")
        meta, body = pm.om.read(mid)
        self.assertEqual((body, meta["from"], meta["ref"]), ("# 提案\n\n內容。\n", "abcd1234", "bbbbbbbbbbbb"))
        before = len(os.listdir(pm.om.store_dir()))
        self.assertEqual(pm.link_for(d)[0], mid)                                  # 再連一次：同一封、不多一份
        self.assertEqual(len(os.listdir(pm.om.store_dir())), before)

    def test_path_outside_home_or_not_md_ignored(self):
        for link in ("/etc/hosts", "/tmp/x.md", "~/nope-does-not-exist.md"):
            with self.subTest(link=link):
                self.assertEqual(pm.link_for({"id": "c" * 12, "links": [link], "session": "", "ref": ""}), (None, ""))

    def test_session_and_ref_fallback(self):
        d = {"id": "d" * 12, "links": [], "session": AUTHOR, "ref": "#8190"}
        self.assertEqual(pm.link_for(d), (self.meta["id"], "session+ref"))
        self.assertEqual(pm.link_for({**d, "ref": "#9999"}), (None, ""))          # 對照：ref 不同就連不上

    def test_link_decisions_adds_fields(self):
        rows = pm.link_decisions([{"id": "e" * 12, "links": [], "session": AUTHOR, "ref": "#8190"},
                                  {"id": "f" * 12, "links": [], "session": "", "ref": ""}])
        self.assertEqual([r["mail"] for r in rows], [self.meta["id"], None])

    def test_check_comments(self):
        self.assertEqual(pm.check_comments(self.meta["id"], []), [])
        ok = pm.check_comments(self.meta["id"], [{"anchor": anchor(4, "最後一段"), "text": "改"}])
        self.assertEqual(ok[0]["text"], "改")
        with self.assertRaises(pm.MailViewError):
            pm.check_comments(self.meta["id"], [{"anchor": anchor(4, "不存在"), "text": "改"}])



class StateTest(unittest.TestCase):
    """報告生命週期在面板這一側：決策引用 → attached、手動 relayed/closed、補登。"""

    def setUp(self):
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        self.mid = pm.om.put(REPORT, "report", AUTHOR, "orch-work", "報告甲", ref="#1")[0]["id"]
        self.other = pm.om.put(REPORT + "乙", "report", AUTHOR, "orch-work", "報告乙")[0]["id"]

    def state(self, mid):
        return pm.om.get_state(mid)

    def test_listing_carries_state(self):
        rows = {m["id"]: m for m in pm.listing()["mails"]}
        self.assertEqual(rows[self.mid]["state"], "delivered")

    def test_attach_links_from_decision_add(self):
        res = pm.attach_links("aaaaaaaaaaaa", [f"~/.claude/orch-mail/{self.mid}.md", "https://x/y"])
        self.assertEqual(res, [(self.mid, "attached")])
        self.assertEqual(self.state(self.mid)["decision"], "aaaaaaaaaaaa")
        self.assertEqual(self.state(self.other)["state"], "delivered")                 # 負對照

    def test_decision_add_cli_attaches_report(self):
        import subprocess
        env = dict(os.environ, PANEL_DECISIONS_PATH=os.path.join(_TMP, "cli-d.json"), CLAUDE_JOB_DIR="")
        run = subprocess.run([sys.executable, os.path.join(HERE, "..", "panel_decisions.py"), "add", "--title", "t",
                              "--question", "q", "--context-link", f"~/.claude/orch-mail/{self.mid}.md"],
                             capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        did = run.stdout.strip()
        self.assertRegex(did, r"^[0-9a-f]{12}$")                                       # stdout 仍只有決策 id
        self.assertEqual((self.state(self.mid)["state"], self.state(self.mid)["decision"]), ("attached", did))
        self.assertIn(f"報告 {self.mid}：attached", run.stderr)

    def test_link_decisions_marks_attached_but_never_reopens_closed(self):
        pm.om.set_state(self.other, "closed", "x")
        pm.link_decisions([{"id": "bbbbbbbbbbbb", "links": [f"mail:{self.mid}"], "session": "", "ref": ""},
                           {"id": "cccccccccccc", "links": [f"mail:{self.other}"], "session": "", "ref": ""}])
        self.assertEqual((self.state(self.mid)["state"], self.state(self.mid)["decision"]), ("attached", "bbbbbbbbbbbb"))
        self.assertEqual(self.state(self.other)["state"], "closed")
        pm.link_decisions([{"id": "dddddddddddd", "links": [f"mail:{self.mid}"], "session": "", "ref": ""}])
        self.assertEqual(self.state(self.mid)["decision"], "bbbbbbbbbbbb")            # 不在兩則之間來回改

    def test_panel_set_state_only_manual_states(self):
        self.assertEqual(pm.set_state(self.mid, {"state": "closed"})[0], 200)
        self.assertEqual(self.state(self.mid)["state"], "closed")
        for bad in ({"state": "attached"}, {"state": "x"}, {}, "nope"):
            with self.subTest(bad=bad):
                self.assertEqual(pm.set_state(self.mid, bad)[0], 400)
        self.assertEqual(pm.set_state("ffffffffffffffff", {"state": "closed"})[0], 400)

    def test_backfill_attached_if_referenced_else_relayed_dry_run_first(self):
        review = pm.review(self.mid, {"overall": "ok"}, lambda *a: (True, "ok"))[1]["review"]["id"]
        done = pm.om.put(REPORT + "丙", "report", AUTHOR, "orch-work", "已有狀態")[0]["id"]
        pm.om.set_state(done, "closed", "x")
        decisions = [{"id": "eeeeeeeeeeee", "links": [f"mail:{self.mid}"], "session": "", "ref": "", "status": "answered"}]
        plan = pm.backfill_states(decisions)
        self.assertEqual(sorted(plan), sorted([(self.mid, "attached", "eeeeeeeeeeee"), (self.other, "relayed", "")]))
        self.assertNotIn(review, [p[0] for p in plan])                                  # 評論信不補
        self.assertFalse(os.path.exists(pm.om.state_path(self.other)))                  # dry-run 不寫
        pm.backfill_states(decisions, apply=True)
        self.assertEqual(self.state(self.other)["state"], "relayed")
        self.assertEqual(self.state(done)["state"], "closed")                            # 已有狀態的不動
        self.assertEqual(pm.backfill_states(decisions), [])                              # 再跑一次沒事做

    def test_backfill_dry_run_never_imports_paths(self):
        home = os.path.realpath(os.path.expanduser("~"))
        work = tempfile.mkdtemp(prefix="bf-", dir=home if os.access(home, os.W_OK) else None)
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        report = os.path.join(work, "REPORT-x.md")
        with open(report, "w", encoding="utf-8") as handle:
            handle.write("# 路徑報告\n")
        decisions = [{"id": "ffffffffffff", "links": [report], "session": AUTHOR, "ref": ""}]
        before = sorted(os.listdir(pm.om.store_dir()))
        pm.backfill_states(decisions)
        self.assertEqual(sorted(os.listdir(pm.om.store_dir())), before)                 # dry-run：倉庫一個檔都沒多
        plan = pm.backfill_states(decisions, apply=True)
        self.assertIn("ffffffffffff", [p[2] for p in plan])                              # --apply：放進去並 attached


if __name__ == "__main__":
    unittest.main()
