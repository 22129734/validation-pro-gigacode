import json
import threading
import unittest
from urllib.request import Request, urlopen

from app.loopback import ProgressState, create_loopback_server


class LoopbackTests(unittest.TestCase):
    def setUp(self):
        self.state = ProgressState()
        self.server = create_loopback_server(self.state)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, method="GET"):
        request = Request(self.base + path, method=method)
        with urlopen(request, timeout=3) as response:
            return response.status, response.headers, json.loads(response.read())

    def test_progress_stop_and_resume_are_local_only(self):
        self.state.start(3)
        self.state.advance()
        _, headers, progress = self.request("/progress")
        self.assertEqual((progress["status"], progress["completed"], progress["total"]), ("RUNNING", 1, 3))
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'none'")
        self.assertEqual(self.request("/stop", "POST")[2]["status"], "STOPPED")
        self.assertEqual(self.request("/resume", "POST")[2]["status"], "RUNNING")
        self.state.advance(2)
        self.assertEqual(self.request("/health")[2]["status"], "COMPLETED")

    def test_unknown_path_is_rejected(self):
        with self.assertRaises(Exception):
            self.request("/external")


if __name__ == "__main__":
    unittest.main()
