from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import socket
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


    def test_reject_port_used_by_an_ordinary_http_server(self):
        with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as existing:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                dashboard.DashboardServer("127.0.0.1", existing.server_port, dashboard.app)
            self.assertEqual(existing.socket.getsockname()[1], existing.server_port)

    def test_server_uses_exclusive_binding_on_windows(self):
        with dashboard.DashboardServer("127.0.0.1", 0, dashboard.app) as server:
            self.assertGreater(server.server_port, 0)
            if os.name == "nt":
                self.assertEqual(
                    server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE),
                    1,
                )
                self.assertEqual(server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR), 0)


if __name__ == "__main__":
    unittest.main()
