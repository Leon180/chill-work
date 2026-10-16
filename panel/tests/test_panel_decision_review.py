"""決策＋報告一次送出（panel._answer_with_review）。決策檔、指標倉、jobs 全在暫存目錄；panel_decisions.answer 用替身記錄呼叫。

    python3 -m unittest tests/test_panel_decision_review.py -v
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="panel-dec-review-")
for key, sub in (("PANEL_ORCH_REGISTRY", "reg"), ("PANEL_DECISIONS_PATH", "d.json"), ("PANEL_TRACKING_DIR", "tracking"),
                 ("PANEL_JOBS_DIR", "jobs"), ("PANEL_PROJECTS_DIR", "projects"), ("PANEL_NOTES_PATH", "notes.json"),
                 ("PANEL_VERIFY_DIR", "verify"), ("ORCH_MAIL_DIR", "store")):
    os.environ.setdefault(key, os.path.join(_TMP, sub))
os.environ["PANEL_HEADLESS"] = "1"
sys.path.insert(0, os.path.join(HERE, ".."))
import panel  # noqa: E402

REPORT = "# 報告\n\n第一段。\n\n第二段要改。\n"
AUTHOR = "abcd1234"


class AnswerWithReviewTest(unittest.TestCase):
    def setUp(self):
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        meta, _, _ = panel.panel_mail.om.put(REPORT, "report", AUTHOR, "orch-work", "報告")
        self.mid = meta["id"]
        self.answers, self.delivered = [], []

        def fake_answer(did, body, **_kw):
            self.answers.append((did, dict(body)))
            return 200, {"ok": True, "message": "已回覆"}

        patches = [mock.patch.object(panel.panel_decisions, "answer", side_effect=fake_answer),
                   mock.patch.object(panel, "_deliver", side_effect=lambda sid, text, tag: (self.delivered.append((sid, text)) or (True, "ok"))),
                   mock.patch.object(panel, "_orchestrator_ids", return_value=set()),
                   mock.patch.object(panel, "ORCH_ENTRY_ENABLED", True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def comment(self, exact="第二段要改", block=2):
        return {"anchor": {"block": block, "quote": {"exact": exact}}, "text": "這段請改寫"}

    def post(self, body):
        return panel._decision_post("/api/decisions/0123456789ab/answer", body)

    def test_one_submit_answers_and_reviews(self):
        code, payload = self.post({"choice": "run", "text": "照做", "also_session": False,
                                   "review": {"mail": self.mid, "comments": [self.comment()]}})
        self.assertEqual(code, 200, payload)
        self.assertEqual(len(self.answers), 1)
        self.assertNotIn("review", self.answers[0][1], "review 不應傳進 panel_decisions.answer")
        self.assertEqual(self.delivered[0][0], AUTHOR)
        self.assertRegex(self.delivered[0][1], r"^\[mail [0-9a-f]{16}\] review from leon")
        _meta, body = panel.panel_mail.om.read(payload["review"]["id"])
        self.assertIn("照做（選擇：run）", body)                        # 整體說明＝決策的回覆＋選項
        self.assertIn("這段請改寫", body)
        self.assertIn("評論：", payload["message"])

    def test_bad_comments_block_the_whole_submit(self):
        code, payload = self.post({"choice": "run", "text": "", "review": {"mail": self.mid,
                                                                          "comments": [self.comment("不存在的字")]}})
        self.assertEqual(code, 400)
        self.assertIn("決策沒有送出", payload["message"])
        self.assertEqual(self.answers, [])                               # 決策沒有被回覆
        self.assertEqual(self.delivered, [])

    def test_no_comments_answers_only(self):
        before = len(os.listdir(panel.panel_mail.om.store_dir()))
        code, _ = self.post({"choice": "run", "text": "", "review": {"mail": self.mid, "comments": []}})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.answers), 1)
        self.assertEqual(len(os.listdir(panel.panel_mail.om.store_dir())), before)   # 沒有多一封評論信

    def test_bad_mail_id_rejected(self):
        code, _ = self.post({"choice": "run", "review": {"mail": "../../etc", "comments": []}})
        self.assertEqual(code, 400)
        self.assertEqual(self.answers, [])

    def test_without_review_unchanged(self):
        code, _ = self.post({"choice": "run", "text": ""})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.answers), 1)
        self.assertEqual(self.delivered, [])


class ReviewDeliveryTest(unittest.TestCase):
    """§5.7（Leon 決策 37d70c8b0072）：留言預設 interrupt、可切 inbox；永遠送一行指標給該實例的 orchestrator。"""
    def setUp(self):
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        meta, _, _ = panel.panel_mail.om.put(REPORT, "report", AUTHOR, "orch-work", "報告")
        self.mid, self.calls = meta["id"], []

    def deliver(self, sid, text, tag):
        self.calls.append((sid, text, tag))
        return True, "ok"

    def review(self, body, orch=("e0c40000", "")):
        return panel.panel_mail.review(self.mid, {"overall": "整體", **body}, self.deliver,
                                       current_orch=(lambda: orch) if orch is not None else None)

    def test_default_interrupt_and_orchestrator_pointer(self):
        code, payload = self.review({})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["delivery"], "interrupt")
        (a_sid, a_text, a_tag), (o_sid, o_text, o_tag) = self.calls
        self.assertEqual((a_sid, a_tag), (AUTHOR, "mail-review-int"))
        self.assertEqual((o_sid, o_tag), ("e0c40000", "mail-review-int"))
        self.assertTrue(o_text.startswith(f"[Leon 評論 {AUTHOR} 的報告] [mail "), o_text)
        self.assertNotIn("\n", o_text)                                     # 一行
        self.assertTrue(payload["orchestrator_notified"])

    def test_inbox_choice_respected(self):
        _code, payload = self.review({"delivery": "inbox"})
        self.assertEqual([c[2] for c in self.calls], ["mail-review", "mail-review"])
        self.assertEqual(payload["delivery"], "inbox")

    def test_bad_delivery_rejected_nothing_sent(self):
        code, _ = self.review({"delivery": "shout"})
        self.assertEqual(code, 400)
        self.assertEqual(self.calls, [])

    def test_author_is_orchestrator_not_sent_twice(self):
        _code, payload = self.review({}, orch=(AUTHOR, ""))
        self.assertEqual([c[0] for c in self.calls], [AUTHOR])
        self.assertTrue(payload["orchestrator_notified"])

    def test_no_orchestrator_reported_not_hidden(self):
        _code, payload = self.review({}, orch=(None, "登記檔裡沒有還在的 orchestrator"))
        self.assertFalse(payload["orchestrator_notified"])
        self.assertIn("沒通知到", payload["message"])

    def test_interrupt_file_name_matches_hook_rule(self):
        sys.path.insert(0, panel.panel_mail.ORCH_DIR)
        import delivery
        box = tempfile.mkdtemp(prefix="inbox-", dir=_TMP)
        name = panel._write_new(box, "20261015T000000Z-" + delivery.tag_for("mail-review", "interrupt"), "x\n")
        again = panel._write_new(box, "20261015T000000Z-" + delivery.tag_for("mail-review", "interrupt"), "y\n")
        plain = panel._write_new(box, "20261015T000000Z-mail-review", "z\n")
        self.assertEqual([delivery.is_interrupt(n) for n in (name, again, plain)], [True, True, False])


class FeedMailTest(unittest.TestCase):
    """變更 feed 的一封批次：存進指標倉（fyi、寄件者 tracking-feed）＋一行指標寫進現任 orchestrator 的 inbox。"""

    def test_mail_and_pointer(self):
        os.environ["ORCH_MAIL_DIR"] = tempfile.mkdtemp(prefix="store-", dir=_TMP)
        orch = "0c0c0c0c"
        os.makedirs(os.path.join(os.environ["PANEL_JOBS_DIR"], orch), exist_ok=True)
        with mock.patch.object(panel, "_current_orchestrator", return_value=(orch, "")):
            ok, msg = panel._feed_mail("ClickUp 異動 1 張單：CU-a1", ["CU-a1 退款：新單"], "# ClickUp 異動\n\n## TL;DR\n- x\n")
        self.assertTrue(ok, msg)
        box = os.path.join(os.environ["PANEL_JOBS_DIR"], orch, "inbox")
        [name] = [n for n in os.listdir(box) if "feed" in n]
        with open(os.path.join(box, name), encoding="utf-8") as handle:
            pointer = handle.read()
        self.assertRegex(pointer, r"^\[mail [0-9a-f]{16}\] fyi from tracking-feed")
        mid = pointer.split("]")[0].split()[-1]
        meta, _body = panel.panel_mail.om.read(mid)
        self.assertEqual((meta["kind"], meta["from"], meta["to"], meta["tldr"]), ("fyi", "tracking-feed", orch, ["CU-a1 退款：新單"]))

    def test_no_orchestrator_reported(self):
        with mock.patch.object(panel, "_current_orchestrator", return_value=(None, "登記檔裡沒有還在的 orchestrator")):
            ok, msg = panel._feed_mail("s", ["x"], "body\n")
        self.assertFalse(ok)
        self.assertIn("orchestrator", msg)


class WriteNewTest(unittest.TestCase):
    """同一秒、同一個 tag 的兩則投遞不能互蓋（舊寫法 open(…, "w")）。"""

    def test_same_name_gets_suffix_not_overwritten(self):
        box = tempfile.mkdtemp(prefix="inbox-", dir=_TMP)
        first = panel._write_new(box, "20261014T000000Z-mail-review", "一\n")
        second = panel._write_new(box, "20261014T000000Z-mail-review", "二\n")
        self.assertEqual((first, second), ("20261014T000000Z-mail-review-panel.md", "20261014T000000Z-mail-review-2-panel.md"))
        with open(os.path.join(box, first), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "一\n")                  # 第一則還在
        self.assertTrue(all(n.endswith("-panel.md") for n in os.listdir(box)))   # deliver-inbox 的 glob 照舊對得到


if __name__ == "__main__":
    unittest.main()
