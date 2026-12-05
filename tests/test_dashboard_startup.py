import json
import os
import unittest
from unittest.mock import Mock, patch

import dashboard


class DashboardStartupTests(unittest.TestCase):
    def health_response(self, pid, status=200):
        return Mock(status=status, read=Mock(return_value=json.dumps({
            "ok": True, "runtime": {"pid": pid},
        }).encode()))

    def test_open_browser_after_own_health_is_ready(self):
        with patch("http.client.HTTPConnection") as connection, \
             patch("webbrowser.open", return_value=True) as open_browser:
            connection.return_value.getresponse.return_value = self.health_response(os.getpid())
            self.assertTrue(dashboard._open_browser_when_ready(8842))
        connection.assert_called_once_with("127.0.0.1", 8842, timeout=0.6)
        connection.return_value.request.assert_called_once_with("GET", "/api/health")
        connection.return_value.close.assert_called_once()
        open_browser.assert_called_once_with("http://127.0.0.1:8842")
        self.assertEqual(dashboard.app.test_client().get("/api/health").get_json()["runtime"]["pid"], os.getpid())

    def test_do_not_open_another_instance(self):
        with patch("http.client.HTTPConnection") as connection, \
             patch("webbrowser.open") as open_browser, \
             patch("time.monotonic", side_effect=[0, 0, 41]), \
             patch("time.sleep"), patch("builtins.print"):
            connection.return_value.getresponse.return_value = self.health_response(os.getpid() + 1)
            self.assertFalse(dashboard._open_browser_when_ready(8842))
        open_browser.assert_not_called()

    def test_browser_error_keeps_manual_url(self):
        with patch("http.client.HTTPConnection") as connection, \
             patch("webbrowser.open", side_effect=OSError), patch("builtins.print") as output:
            connection.return_value.getresponse.return_value = self.health_response(os.getpid())
            self.assertFalse(dashboard._open_browser_when_ready(8842))
        self.assertIn("http://127.0.0.1:8842", output.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
