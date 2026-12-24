"""Tests for generate_ref.py against a loopback fake server. No real API is called."""
import base64
import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import generate_ref  # noqa: E402

KEY = "FAKE_TEST_KEY_0123456789abcdef"
PNG = b"\x89PNG\r\n\x1a\nrest"


class Fake(http.server.BaseHTTPRequestHandler):
    reply = None  # what POST answers: a JSON value or a mode name
    hits = []

    def log_message(self, *args):
        pass

    def send(self, status, body, headers=(), extra=0):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body) + extra))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/v1/"):
            return self.send(200, json.dumps({"data": {"total_credits": 9}}).encode())
        Fake.hits.append((self.path, self.headers.get("Authorization")))
        self.send(200, PNG)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Fake.hits.append((self.path, self.headers.get("Authorization")))
        mode = Fake.reply
        if mode == "redirect":
            self.send(302, b"", [("Location", "/elsewhere")])
        elif mode == "cut":
            self.send(200, b'{"data": [', extra=500)
        elif mode == "hangup":
            self.close_connection = True
        elif mode == "slow":
            time.sleep(1)
        elif mode == "not json":
            self.send(200, b"<html>")
        elif mode == "echo":
            self.send(400, json.dumps({"error": {"message": "bad key " + KEY}}).encode())
        else:
            self.send(200, json.dumps(mode).encode())


def picture(data=PNG, **more):
    return dict({"data": [{"b64_json": base64.b64encode(data).decode()}], "usage": {"cost": 0.04}}, **more)


class GenerateRefTests(unittest.TestCase):
    def setUp(self):
        Fake.reply, Fake.hits = picture(), []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_port
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.out = os.path.join(self.dir, "refs", "a.png")
        self.ledger_file = os.path.join(self.dir, "ledger.jsonl")
        for patch in (mock.patch.dict(os.environ, {"COSTS_TEST_BASE_URL": self.base, "OPENROUTER_API_KEY": KEY,
                                                   "COSTS_LEDGER": self.ledger_file}),
                      mock.patch.object(generate_ref, "API_URL", self.base + "/images"),
                      mock.patch.object(generate_ref, "TIMEOUT_S", 0.3)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, *args):
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            try:
                code = generate_ref.main(["--type", "map", "--prompt", "a harbour", "--out", self.out] + list(args))
            except SystemExit as stop:
                code = stop.code
        self.assertNotIn(KEY, text.getvalue())
        return code, text.getvalue()

    def rows(self):
        if not os.path.exists(self.ledger_file):
            return []
        with open(self.ledger_file) as fh:
            text = fh.read()
        self.assertNotIn(KEY, text)
        return [json.loads(line) for line in text.splitlines()]

    def posts(self):
        return [path for path, _ in Fake.hits if path == "/images"]

    def assert_failed_once(self, output):
        self.assertEqual(self.posts(), ["/images"])
        self.assertEqual([(r["status"], r["cost"]) for r in self.rows()], [("failed", None)], output)

    def test_success(self):
        code, output = self.run_main()
        self.assertEqual(code, 0, output)
        self.assertEqual([(r["status"], r["cost"]) for r in self.rows()], [("ok", 0.04)])
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), PNG)

    def test_redirect_is_not_followed(self):
        Fake.reply = "redirect"
        code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(Fake.hits, [("/images", "Bearer " + KEY)])
        self.assert_failed_once(output)

    def test_lost_answers_are_an_unknown_outcome(self):
        for mode in ("cut", "hangup", "slow"):
            with self.subTest(mode=mode):
                Fake.reply, Fake.hits = mode, []
                if os.path.exists(self.ledger_file):
                    os.unlink(self.ledger_file)
                code, output = self.run_main()
                self.assertEqual(code, 1)
                self.assertIn("outcome is unknown", output)
                self.assertIn("may be billed", output)
                self.assert_failed_once(output)

    def test_unusable_replies_are_logged_as_failed(self):
        for reply in ("not json", [], {"data": "x"}, {"data": [{"b64_json": 5}]}, {"data": [{}]}):
            with self.subTest(reply=reply):
                Fake.reply, Fake.hits = reply, []
                if os.path.exists(self.ledger_file):
                    os.unlink(self.ledger_file)
                code, output = self.run_main()
                self.assertEqual(code, 1, output)
                self.assert_failed_once(output)

    def test_server_text_is_redacted(self):
        Fake.reply = "echo"
        code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("bad key [redacted]", output)
        Fake.reply = picture(usage={"cost": KEY})
        self.assertEqual(self.run_main()[0], 0)

    def test_picture_url_must_be_https(self):
        secret = os.path.join(self.dir, "private.png")
        with open(secret, "wb") as fh:
            fh.write(PNG)
        for url in (self.base + "/pic", "file://" + secret, "https:///pic", "ftp://127.0.0.1/pic", 7):
            with self.subTest(url=url):
                Fake.reply = {"data": [{"url": url}], "usage": {"cost": 0.04}}
                Fake.hits = []
                code, output = self.run_main()
                self.assertEqual(code, 1, output)
                self.assertEqual(self.posts(), ["/images"])
                self.assertEqual(len(Fake.hits), 1)
                self.assertFalse(os.path.exists(self.out))
                self.assertEqual((self.rows()[-1]["status"], self.rows()[-1]["cost"]), ("failed", 0.04))

    def test_picture_download_does_not_follow_a_redirect_to_http(self):
        handler = generate_ref.costs.HttpsRedirect()
        request = generate_ref.urllib.request.Request("https://example.com/pic")
        for url, followed in ((self.base + "/pic", False), ("https://example.org/pic", True)):
            result = handler.redirect_request(request, None, 302, "Found", {}, url)
            self.assertEqual(result is not None, followed, url)

    def test_unwritable_output_is_found_before_paying(self):
        blocker = os.path.join(self.dir, "refs")
        open(blocker, "w").close()
        code, output = self.run_main()
        self.assertEqual(code, 1, output)
        self.assertEqual(Fake.hits, [])
        self.assertEqual(self.rows(), [])

    def test_fallback_file_gets_an_unused_name(self):
        os.makedirs(os.path.dirname(self.out))
        earlier = os.path.splitext(self.out)[0] + ".jpg"
        with open(earlier, "wb") as fh:
            fh.write(b"earlier")
        Fake.reply = picture(b"\xff\xd8\xffnew")
        code, output = self.run_main("--force")
        self.assertEqual(code, 2, output)
        with open(earlier, "rb") as fh:
            self.assertEqual(fh.read(), b"earlier")
        self.assertTrue(self.rows()[-1]["file"].endswith("a_2.jpg"))
        self.assertTrue(os.path.exists(os.path.splitext(self.out)[0] + "_2.jpg"))


if __name__ == "__main__":
    unittest.main()
