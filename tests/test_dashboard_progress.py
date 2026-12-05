"""Run the dashboard refresh script against synthetic summary responses."""

import json
import re
import shutil
import subprocess
import unittest

import dashboard


NODE = shutil.which("node")
RUN_SCRIPT = """
const vm = require('vm');
const assert = require('node:assert/strict');
const {script, summary, httpStatus} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const elements = new Map();
const document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, {classList: {toggle() {}}});
    return elements.get(id);
  },
};
const context = vm.createContext({
  document,
  fetch: async () => ({ok: httpStatus === 200, json: async () => summary}),
  setInterval() {},
});
(async () => {
  vm.runInContext(script, context);
  await vm.runInContext('tick()', context);
  const text = id => document.getElementById(id).textContent;
  assert.ok(text('eta'));
  console.log(JSON.stringify({
    eta: text('eta'), pending: text('pending'), hours: text('hours'),
    hoursUnit: text('hoursu'), cards: document.getElementById('cards').innerHTML,
  }));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(NODE, "Node.js is needed to run the dashboard JavaScript")
class DashboardProgressTests(unittest.TestCase):
    def render(self, http_status=200, **updates):
        script = re.search(r"<script>(.*?)</script>", dashboard.DASHBOARD, re.S).group(1)
        summary = {
            "courses": [], "courses_failed": [], "courses_ready": False,
            "sum_pending": None, "sum_seconds": 0,
            "run": {"video": False, "quiz": False}, "quiz_ok": False,
            **updates,
        }
        result = subprocess.run(
            [NODE, "-e", RUN_SCRIPT], input=json.dumps({
                "script": script, "summary": summary, "httpStatus": http_status,
            }), text=True, encoding="utf-8", capture_output=True, timeout=5, check=True,
        )
        return json.loads(result.stdout)

    def assert_unknown(self, page, label):
        self.assertEqual(page["eta"], label)
        self.assertEqual(page["pending"], "—")
        self.assertEqual(page["hours"], "—")
        self.assertEqual(page["hoursUnit"], "")

    def test_first_scan_is_not_complete(self):
        self.assert_unknown(self.render(), "正在扫描")

    def test_failed_course_is_not_complete(self):
        page = self.render(
            courses_failed=["<样例课>"],
            courses=[{"name": "<样例课>", "error": "进度读取失败"}],
        )
        self.assert_unknown(page, "扫描失败")
        self.assertIn("&lt;样例课&gt;", page["cards"])
        self.assertIn("进度读取失败", page["cards"])
        self.assertNotIn("已完成", page["cards"])

    def test_ready_with_pending_work_displays_estimate(self):
        page = self.render(
            courses_ready=True, courses=[{"name": "样例课", "pending": 2}],
            sum_pending=2, sum_seconds=600, eta="12-05 21:00",
        )
        self.assertEqual(page["eta"], "12-05 21:00")
        self.assertEqual(page["pending"], 2)
        self.assertEqual(page["hours"], "10")

    def test_confirmed_zero_pending_displays_complete(self):
        page = self.render(
            courses_ready=True, courses=[{"name": "样例课", "pending": 0}],
            sum_pending=0, sum_seconds=0,
        )
        self.assertEqual(page["eta"], "已完成")
        self.assertEqual(page["pending"], 0)
        self.assertIn("已完成", page["cards"])

    def test_ready_flag_without_a_count_is_not_completion(self):
        page = self.render(
            courses_ready=True, courses=[{"name": "样例课", "pending": None}],
        )
        self.assert_unknown(page, "进度待核实")

    def test_scan_error_suppresses_previous_completion(self):
        page = self.render(
            error="模拟刷新失败", courses_ready=True,
            courses=[{"name": "样例课", "pending": 0}], sum_pending=0,
        )
        self.assert_unknown(page, "扫描失败")
        self.assertNotIn("已完成", page["cards"])

    def test_summary_http_error_is_not_completion(self):
        self.assert_unknown(self.render(http_status=500), "扫描失败")


if __name__ == "__main__":
    unittest.main()
