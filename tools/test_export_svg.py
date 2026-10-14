"""tools/export-svg.cjs：每個內建角色都匯出、每個檔都是能單獨開的 SVG（XML 可解析、有 xmlns）。

  python3 tools/test_export_svg.py
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
SVG_NS = "{http://www.w3.org/2000/svg}svg"


@unittest.skipUnless(shutil.which("node"), "沒有 node")
class ExportSvgTest(unittest.TestCase):
    def test_exports_every_actor_as_valid_svg(self):
        with tempfile.TemporaryDirectory() as out:
            run = subprocess.run(["node", os.path.join(HERE, "export-svg.cjs"), "--out", out],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            with open(os.path.join(out, "manifest.json"), encoding="utf-8") as handle:
                manifest = json.load(handle)
            ids = {a["id"] for a in manifest["actors"]}
            self.assertTrue({"classic-cat", "soft-cat", "bold-pup"} <= ids, ids)
            files = [f for a in manifest["actors"] for f in a["files"]]
            self.assertGreater(len(files), 20)
            for entry in files:
                root = ET.parse(os.path.join(out, entry["file"])).getroot()   # 解析失敗＝不是合法 XML
                self.assertEqual(root.tag, SVG_NS, entry["file"])
            actions = {f["action"] for f in files}
            self.assertTrue({"asking", "blocked", "working", "sleeping"} <= actions, actions)

    def test_missing_out_is_usage_error(self):
        run = subprocess.run(["node", os.path.join(HERE, "export-svg.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 2)
        self.assertIn("用法", run.stderr)


if __name__ == "__main__":
    unittest.main()
