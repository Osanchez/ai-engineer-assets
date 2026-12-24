"""Tests for tripo.py against a loopback fake server and a stub. No real API is called."""
import contextlib
import functools
import http.server
import io
import json
import os
import shlex
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import tripo  # noqa: E402

KEY = "FAKE_TEST_KEY_0123456789abcdef"
GENERATE = "/generation/image-to-model"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 512, 512) + b"\0" * 8


class Fake(http.server.BaseHTTPRequestHandler):
    mode = "ok"
    hits = []

    def log_message(self, *args):
        pass

    def send(self, status, data, extra=0, headers=()):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body) + extra))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Fake.hits.append(self.path)
        if self.path == "/account/balance":
            return self.send(200, {"data": {"balance": 200}})
        if self.path == "/tasks/t1" and Fake.mode == "poll cut":
            return self.send(200, b"{", extra=50)
        self.send(200, {"data": {"status": "running", "progress": 1}})

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Fake.hits.append(self.path)
        if self.path == "/files":
            return self.send(200, {"data": {"file_token": "f1"}})
        if Fake.mode == "redirect":
            return self.send(302, b"", headers=[("Location", "/elsewhere")])
        if Fake.mode == "cut":
            return self.send(200, b'{"data"', extra=50)
        if Fake.mode == "hangup":
            self.close_connection = True
            return
        if Fake.mode == "error 502":
            return self.send(502, {"message": "bad gateway " + KEY})
        if Fake.mode == "not json":
            return self.send(200, b"<html>")
        self.send(200, {"code": 0, "data": {"task_id": "t1"}})


class StubHttp:
    """Answers a finished task; result files fail to download until `files` is True."""

    def __init__(self):
        self.files, self.paid = False, 0

    def request(self, method, url, headers=None, body=None, timeout=0, redirects=False):
        def answer(data):
            return tripo.Response(200, json.dumps({"data": data}).encode())
        if url.endswith("/account/balance"):
            return answer({"balance": 200})
        if url.endswith("/files"):
            return answer({"file_token": "f1"})
        if url.endswith(GENERATE):
            self.paid += 1
            return answer({"task_id": "t1"})
        if "/tasks/" in url:
            return answer({"status": "success", "credits_consumed": 50,
                           "output": {"model_url": "https://files.example.com/m.glb"}})
        return tripo.Response(200, b"glTF....") if self.files else tripo.Response(500, b"")


class TripoTests(unittest.TestCase):
    def setUp(self):
        Fake.mode, Fake.hits = "ok", []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.out = os.path.join(self.dir, "my models")
        self.image = os.path.join(self.dir, "a.png")
        with open(self.image, "wb") as fh:
            fh.write(PNG)
        self.ledger_file = os.path.join(self.dir, "ledger.jsonl")
        base = "http://127.0.0.1:%d" % self.server.server_port
        for patch in (mock.patch.dict(os.environ, {"TRIPO_API_KEY": KEY, "COSTS_LEDGER": self.ledger_file}),
                      mock.patch.object(tripo, "Client", functools.partial(tripo.Client, base=base))):
            patch.start()
            self.addCleanup(patch.stop)

    def run_main(self, *args, http=None):
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            try:
                code = tripo.main(list(args), http=http, sleep=lambda s: None)
            except SystemExit as stop:
                code = stop.code
        self.assertNotIn(KEY, text.getvalue())
        return code, text.getvalue()

    def generate(self, *more, http=None, cap="50"):
        return self.run_main("image-to-model", "--image", self.image, "--model", "P1-20260311", "--face-limit",
                             "1800", "--slug", "a crate", "--out", self.out, "--max-credits", cap, *more, http=http)

    def rows(self):
        if not os.path.exists(self.ledger_file):
            return []
        with open(self.ledger_file) as fh:
            text = fh.read()
        self.assertNotIn(KEY, text)
        return [json.loads(line) for line in text.splitlines()]

    def test_redirect_is_not_followed(self):
        Fake.mode = "redirect"
        code, output = self.generate()
        self.assertEqual(code, 1, output)
        self.assertEqual(Fake.hits, ["/account/balance", "/files", GENERATE])

    def test_lost_answers_are_an_unknown_outcome(self):
        for mode in ("cut", "hangup", "error 502", "not json"):
            with self.subTest(mode=mode):
                Fake.mode, Fake.hits = mode, []
                if os.path.exists(self.ledger_file):
                    os.unlink(self.ledger_file)
                code, output = self.generate()
                self.assertEqual(code, 2, output)
                self.assertIn("OUTCOME UNKNOWN", output)
                self.assertIn("may be billed", output)
                self.assertEqual(Fake.hits.count(GENERATE), 1)
                self.assertEqual([(r["status"], r["cost"]) for r in self.rows()], [("failed", None)])

    def test_task_lost_while_polling_is_logged_and_can_be_downloaded(self):
        for mode, more in (("ok", ["--timeout", "-1"]), ("poll cut", [])):
            with self.subTest(mode=mode):
                Fake.mode, Fake.hits = mode, []
                if os.path.exists(self.ledger_file):
                    os.unlink(self.ledger_file)
                code, output = self.generate(*more)
                self.assertEqual(code, 2, output)
                self.assertIn("may be billed", output)
                self.assertEqual(Fake.hits.count(GENERATE), 1)
                self.assertEqual([(r["status"], r["cost"]) for r in self.rows()], [("failed", None)])
                stub = StubHttp()
                stub.files = True
                code, output = self.run_main(*self.printed_download(output), http=stub)
                self.assertEqual(code, 0, output)
                self.assertEqual([(r["status"], r["cost"]) for r in self.rows()], [("failed", None), ("ok", 50)])

    def printed_download(self, output):
        """The arguments of the `tripo.py download ...` command shown to the user."""
        commands = [part for part in output.split("`") if part.startswith("tripo.py download")]
        self.assertTrue(commands, output)
        args = shlex.split(commands[0])[1:]
        self.assertEqual(args, ["download", "t1", "--out", self.out, "--slug", "a crate"])
        return args

    def test_failed_download_prints_a_command_that_works(self):
        stub = StubHttp()
        code, output = self.generate(http=stub)
        self.assertEqual(code, 1, output)
        stub.files = True
        code, output = self.run_main(*self.printed_download(output), http=stub)
        self.assertEqual(code, 0, output)
        self.assertEqual(stub.paid, 1)
        self.assertEqual([r["status"] for r in self.rows()], ["ok"])

    def test_unwritable_output_is_found_before_paying(self):
        open(self.out, "w").close()
        code, output = self.generate()
        self.assertEqual(code, 1, output)
        self.assertNotIn(GENERATE, Fake.hits)

    def test_price_cap_must_be_finite(self):
        for cap in ("nan", "inf", "-1", "x"):
            with self.subTest(cap=cap):
                self.assertEqual(self.generate(cap=cap)[0], 2)
        self.assertEqual(Fake.hits, [])

    def test_rig_model_needs_a_known_price(self):
        rig = ["rig", "--task-id", "t1", "--slug", "a", "--out", self.out, "--max-credits", "25", "--dry-run"]
        self.assertEqual(self.run_main(*rig)[0], 0)
        self.assertEqual(self.run_main(*rig, "--rig-model", "v9.9-20990101")[0], 2)
        self.assertNotIn("/animations/rig", Fake.hits)

    def test_unreadable_balance_is_refused(self):
        stub = StubHttp()
        with mock.patch.object(stub, "request", return_value=tripo.Response(200, b'{"data": {"balance": NaN}}')):
            code, output = self.generate(http=stub)
        self.assertEqual(code, 1)
        self.assertIn("balance cannot be read", output)

    def test_result_files_only_follow_https(self):
        with self.assertRaises(tripo.TripoError):
            tripo.Client(KEY).fetch("http://127.0.0.1/m.glb")
        with mock.patch.object(tripo.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = OSError
            with self.assertRaises(tripo.TripoError):
                tripo.Client(KEY, sleep=lambda s: None).fetch("https://files.example.com/m.glb")
        opener.assert_called_with(tripo.costs.HttpsRedirect)


if __name__ == "__main__":
    unittest.main()
