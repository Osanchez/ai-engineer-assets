"""Tests for costs.py against a loopback fake server. No real API is called."""
import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import costs  # noqa: E402

KEY = "FAKE_TEST_KEY_0123456789abcdef"


class Fake(http.server.BaseHTTPRequestHandler):
    mode = "ok"
    hits = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Fake.hits.append(self.path)
        if Fake.mode == "redirect" and self.path != "/elsewhere":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            return
        body = json.dumps({"character_limit": 10, "character_count": 0, "tier": "echo " + KEY,
                           "credit": 3, "data": {"balance": 5, "total_credits": 5}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body) + (50 if Fake.mode == "cut" else 0)))
        self.end_headers()
        self.wfile.write(body)


class CostsTests(unittest.TestCase):
    def setUp(self):
        Fake.mode, Fake.hits = "ok", []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        env = {"COSTS_TEST_BASE_URL": "http://127.0.0.1:%d" % self.server.server_port,
               "COSTS_ENV_FILE": os.path.join(self.dir, "none")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def test_redirects_are_refused_for_every_provider(self):
        Fake.mode = "redirect"
        for provider in costs.KEY_VARS:
            with self.subTest(provider=provider):
                self.assertIsNone(costs.check_balance(provider, key=KEY)["amount"])
        self.assertNotIn("/elsewhere", Fake.hits)

    def test_cut_off_reply_is_an_unknown_balance(self):
        Fake.mode = "cut"
        for provider in costs.KEY_VARS:
            with self.subTest(provider=provider):
                balance = costs.check_balance(provider, key=KEY)
                self.assertIsNone(balance["amount"])
                self.assertIn("network error", balance["note"])

    def test_server_text_is_redacted(self):
        balance = costs.check_balance("elevenlabs", key=KEY)
        self.assertEqual(balance["amount"], 10)
        self.assertNotIn(KEY, balance["note"])

    def test_malformed_keys_are_refused_without_echo(self):
        for bad in ("SECRET part", "SECRET\npart", "SECRET\x01part", "SECRET\u00a0part"):
            with self.subTest(key=repr(bad)), mock.patch.dict(os.environ, {"TRIPO_API_KEY": bad}):
                with self.assertRaises(costs.CostError) as cm:
                    costs.load_key("tripo")
                self.assertNotIn("SECRET", str(cm.exception))
                self.assertIn("TRIPO_API_KEY", str(cm.exception))
        path = os.path.join(self.dir, "env")
        with open(path, "w") as fh:
            fh.write("FISH_AUDIO_API_KEY='SECRET part'\nTRIPO_API_KEY=" + KEY + "\n")
        os.chmod(path, 0o600)
        with mock.patch.dict(os.environ, {"COSTS_ENV_FILE": path}):
            self.assertEqual(costs.load_key("tripo"), KEY)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(costs.main(["balance", "--provider", "fish"]), 1)
            self.assertNotIn("SECRET", err.getvalue())

    def test_prepare_output_proves_the_target_is_writable(self):
        target = os.path.join(self.dir, "new", "folder", "a.png")
        costs.prepare_output(target)
        self.assertEqual(os.listdir(os.path.dirname(target)), [])
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        for bad in (os.path.join(blocker, "a.png"), self.dir):
            with self.subTest(target=bad), self.assertRaises(costs.CostError):
                costs.prepare_output(bad)

    def test_write_unused_never_overwrites(self):
        path = os.path.join(self.dir, "a.jpg")
        self.assertEqual(costs.write_unused(path, b"1"), path)
        second = costs.write_unused(path, b"2")
        self.assertEqual(os.path.basename(second), "a_2.jpg")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"1")


if __name__ == "__main__":
    unittest.main()
