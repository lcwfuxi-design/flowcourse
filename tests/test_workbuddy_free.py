from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dashboard
from api import free_check, workbuddy_review


class FreeCatalogueTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name)
        self.real_cache_dirs = free_check._cache_dirs
        dirs = patch.object(free_check, "_cache_dirs", return_value=[self.cache])
        dirs.start()
        self.addCleanup(dirs.stop)
        self.now = datetime.now(timezone.utc)
        self.path = self.cache / "acc-product-config-test.json"
        self.model = {"id": "example-free", "credits": "x0.00"}
        self.promotion = {
            "enabled": True,
            "modelIds": ["example-free"],
            "discount": {"factor": 0},
            "schedule": {
                "validFrom": (self.now - timedelta(days=1)).isoformat(),
                "validUntil": (self.now + timedelta(days=1)).isoformat(),
            },
        }

    def catalogue(self, *, models=None, promotions=None, path=None):
        output = path or self.path
        output.write_text(json.dumps({
            "models": [self.model] if models is None else models,
            "modelPromotions": [self.promotion] if promotions is None else promotions,
        }), encoding="utf-8")
        modified = (self.now - timedelta(seconds=2)).timestamp()
        os.utime(output, (modified, modified))
        return output

    def test_only_selected_model_with_active_free_promotion(self):
        self.catalogue()
        self.assertTrue(free_check.check("example-free")[0])
        self.assertFalse(free_check.check("other-model")[0])
        self.promotion["schedule"]["validUntil"] = self.now.isoformat()
        self.catalogue()
        self.assertFalse(free_check.check("example-free")[0])

    def test_stale_or_future_cache_does_not_allow_request(self):
        self.catalogue()
        for offset in (timedelta(days=-45), timedelta(seconds=2), timedelta(days=1)):
            with self.subTest(offset=offset):
                date = (self.now + offset).timestamp()
                os.utime(self.path, (date, date))
                self.assertFalse(free_check.check("example-free")[0])

    def test_small_file_clock_skew_does_not_reject_fresh_cache(self):
        self.catalogue()
        modified = (self.now + timedelta(milliseconds=500)).timestamp()
        os.utime(self.path, (modified, modified))
        self.assertEqual(free_check._fresh_catalogue(self.now), self.path)

    def test_malformed_values_fail_closed(self):
        for credits in (False, {}, [], "x1.00"):
            with self.subTest(credits=credits):
                self.model["credits"] = credits
                self.catalogue()
                self.assertFalse(free_check.check("example-free")[0])
        self.model["credits"] = 0
        self.promotion["discount"]["factor"] = False
        self.catalogue()
        self.assertFalse(free_check.check("example-free")[0])
        self.promotion["discount"]["factor"] = 0
        self.promotion["modelIds"] = "another-example-free"
        self.catalogue()
        self.assertFalse(free_check.check("example-free")[0])

    def test_multiple_default_profiles_require_selection(self):
        self.catalogue()
        other = self.cache / "second-profile"
        other.mkdir()
        self.catalogue(path=other / self.path.name)
        with patch.object(free_check, "_cache_dirs", return_value=[self.cache, other]):
            self.assertFalse(free_check.check("example-free")[0])
        cache = other / "cache"
        cache.mkdir()
        self.catalogue(path=cache / self.path.name)
        with patch.dict(os.environ, {"CODEBUDDY_CONFIG_DIR": str(other)}), \
             patch.object(free_check, "_cache_dirs", self.real_cache_dirs):
            self.assertEqual(free_check._cache_dirs(), [cache.resolve()])
            self.assertTrue(free_check.check("example-free")[0])

    def test_bad_newest_cache_does_not_fall_back_to_older_price(self):
        self.catalogue()
        older = (self.now - timedelta(minutes=1)).timestamp()
        os.utime(self.path, (older, older))
        newest = self.cache / "acc-product-config-new.json"
        newest.write_text("{", encoding="utf-8")
        modified = self.now.timestamp()
        os.utime(newest, (modified, modified))
        self.assertFalse(free_check.check("example-free")[0])


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cli = self.root / "codebuddy.exe"
        self.cli.touch()
        self.node = self.root / "node.exe"
        self.model = "example-free"
        self.receipt = {
            "type": "result", "result": "test result", "is_error": False,
            "responseModelId": self.model, "credit": 0,
        }
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(workbuddy_review, "selected_model", return_value=self.model))
        self.stack.enter_context(patch.object(workbuddy_review, "_runtime_paths",
                                             return_value=(self.cli, self.node)))
        self.stack.enter_context(patch.object(workbuddy_review, "_block_message", return_value=""))
        self.stack.enter_context(patch.object(workbuddy_review, "_block"))

    def test_preflight_request_and_receipt_use_the_same_new_model(self):
        with patch.object(free_check, "snapshot", return_value={"free": True}) as preflight, \
             patch.object(workbuddy_review.subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps(self.receipt), "")) as run:
            result = workbuddy_review._ask_workbuddy("offline fixture")
        preflight.assert_called_once_with(self.model)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--model") + 1], self.model)
        self.assertEqual(result["model"], self.model)
        self.assertEqual(result["credits"], 0)

    def test_no_dispatch_without_free_confirmation(self):
        with patch.object(free_check, "snapshot", return_value={"free": False, "reason": "old cache"}), \
             patch.object(workbuddy_review.subprocess, "run") as run:
            with self.assertRaises(workbuddy_review.StopReview):
                workbuddy_review._ask_workbuddy("offline fixture")
        run.assert_not_called()

    def test_reject_paid_missing_or_wrong_receipts(self):
        changes = ({"credit": 1}, {"credit": None}, {"credit": False},
                   {"responseModelId": "other-model"})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(workbuddy_review.StopReview):
                workbuddy_review.read_receipt(json.dumps(self.receipt | change))
        event = self.receipt.copy()
        event.pop("responseModelId")
        event["requestModelId"] = self.model
        with self.assertRaises(workbuddy_review.StopReview):
            workbuddy_review.read_receipt(json.dumps(event))

    def test_known_default_receipt_alias_still_works(self):
        event = self.receipt | {"responseModelId": "hy4-flash"}
        result = workbuddy_review.read_receipt(json.dumps(event), model="hy4flash-free")
        self.assertEqual(result["model"], "hy4flash-free")


class DashboardReadinessTests(unittest.TestCase):
    def test_stale_cache_saves_path_without_enabling(self):
        with TemporaryDirectory() as directory:
            cli = Path(directory) / "codebuddy.exe"
            cli.touch()
            config = Path(directory) / "config.ini"
            config.write_text("[tiku]\nprovider=TikuLocal\n", encoding="utf-8")
            failure = {"model": "example-free", "free": False, "reason": "cache too old"}
            with patch.object(dashboard, "CONFIG_PATH", str(config)), \
                 patch.object(dashboard, "_find_cli", return_value=str(cli)), \
                 patch.object(workbuddy_review, "readiness", return_value=([], failure)):
                client = dashboard.app.test_client()
                data = client.post("/api/answer/save", json={"enable": True, "path": str(cli)}).get_json()
                self.assertTrue(data["saved"])
                self.assertFalse(data["enabled"])
                self.assertFalse(data["ready"])
                self.assertNotIn("WorkBuddy", config.read_text(encoding="utf-8"))
                state = client.get("/api/answer/status").get_json()
                self.assertEqual(state["message"], "cache too old")
                self.assertFalse(state["ready"])


if __name__ == "__main__":
    unittest.main()
