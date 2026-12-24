"""listen.py: request shape, key never leaked, limits before any network call, raw kept for a
non-JSON reply, --dry-run sends nothing. The HTTP call and the balance check are stubbed; nothing is sent."""
import base64, contextlib, http.server, io, json, math, os, shutil, struct, sys, tempfile, threading, time, unittest, wave
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "scripts")))
import listen  # noqa: E402

KEY = "TESTKEY-must-never-appear-0123456789"
MAC = bool(shutil.which("afinfo") and shutil.which("afconvert"))


def tone_wav(path, rate=16000, secs=0.5, channels=1, freq=330):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate))) * channels
                               for i in range(int(rate * secs))))


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def reply(text, cost=0.0123):
    return {"id": "gen-x", "status": "completed", "usage": {"input_tokens": 300, "output_tokens": 200, "cost": cost},
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]}


GOOD = {"words": "", "what_it_is": "A soft cartoon puff.", "resembles": ["balloon", "raspberry"],
        "events": [{"t_start": 0, "t_end": 0.05, "description": "attack"}, {"t_start": 0.05, "t_end": 0.6, "description": "body"}],
        "pitch": "falls", "rhythm": "one burst", "texture": "airy, wet", "mood": "silly", "seconds": 0.6,
        "confidence": "fairly sure"}


@unittest.skipUnless(MAC, "afinfo/afconvert (macOS) are not available")
class TestListen(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.secret_name = "private-file-name"
        self.wav = os.path.join(self.dir, self.secret_name + ".wav")
        tone_wav(self.wav)
        self.env = mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": KEY, "COSTS_LEDGER": os.path.join(self.dir, "costs", "ledger.jsonl")})
        self.env.start()
        self.pre = mock.patch.object(listen.costs, "preflight", return_value=(True, {}))
        self.pre_mock = self.pre.start()
        self.sent = []

    def tearDown(self):
        self.pre.stop(); self.env.stop()
        shutil.rmtree(self.dir)

    def run_main(self, *args, result=None, exc=None):
        def fake_post(body, key):
            self.sent.append((body, key))
            if exc:
                raise exc
            return result
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(listen, "post", side_effect=fake_post), \
                mock.patch.object(listen.OPENER, "open", side_effect=AssertionError("network")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = listen.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def ledger(self):
        p = os.path.join(self.dir, "costs", "ledger.jsonl")
        return read(p) if os.path.exists(p) else ""

    def test_body_is_audio_and_instruction_only(self):
        code, out, _ = self.run_main(self.wav, result=reply(json.dumps(GOOD)))
        self.assertEqual(code, 0, out)
        body, key = self.sent[0]
        self.assertEqual(key, KEY)
        self.assertEqual(set(body), {"model", "input", "max_output_tokens"})
        self.assertEqual(body["model"], listen.MODEL)
        self.assertEqual(len(body["input"]), 1)
        msg = body["input"][0]
        self.assertEqual(set(msg), {"role", "content"})
        self.assertEqual(len(msg["content"]), 2)
        text, audio = msg["content"]
        self.assertEqual(text, {"type": "input_text", "text": listen.INSTRUCTION})
        self.assertEqual(set(audio), {"type", "input_audio"})
        self.assertEqual(audio["type"], "input_audio")
        self.assertEqual(set(audio["input_audio"]), {"data", "format"})
        self.assertEqual(audio["input_audio"]["format"], "wav")
        wav = base64.b64decode(audio["input_audio"]["data"])
        self.assertEqual(wav[:4], b"RIFF")
        self.assertNotIn(self.secret_name, json.dumps(body))
        self.assertNotIn(self.dir, json.dumps(body))
        notes = json.loads(out)
        self.assertTrue(notes["parsed"])
        for f in listen.FIELDS:
            self.assertIn(f, notes)
        self.assertNotIn("answer", notes)
        self.assertEqual(notes["cost_usd"], 0.0123)
        self.assertEqual(notes["usage"], {"input_tokens": 300.0, "output_tokens": 200.0})
        line = json.loads(self.ledger().strip())
        self.assertEqual((line["provider"], line["model"], line["cost"], line["status"]), ("openrouter", listen.MODEL, 0.0123, "ok"))

    def test_question_is_appended_and_answered(self):
        g = dict(GOOD, answer="yes, a puff")
        code, out, _ = self.run_main(self.wav, "--question", "Is it a puff?", result=reply(json.dumps(g)))
        self.assertEqual(code, 0)
        self.assertEqual(self.sent[0][0]["input"][0]["content"][0]["text"], listen.INSTRUCTION + "\n\nQuestion: Is it a puff?")
        self.assertEqual(json.loads(out)["answer"], "yes, a puff")

    def test_key_never_in_output_errors_or_ledger(self):
        exc = listen.ListenError(f"HTTP 401 from OpenRouter: bad key {KEY}", status=401)
        # The real post() redacts; this checks the outer layers too.
        code, out, err = self.run_main(self.wav, exc=exc)
        self.assertEqual(code, 1)
        self.assertIn("401", out)
        self.assertIn("Not retried", out)
        self.assertIn(listen.ACTIVITY_URL, out)
        for text in (out, err, self.ledger()):
            self.assertNotIn(KEY, text)
            self.assertNotIn(KEY[:12], text)
        self.assertEqual(json.loads(self.ledger().strip())["status"], "failed")
        # And a successful run.
        code, out, err = self.run_main(self.wav, result=reply(json.dumps(GOOD)))
        for text in (out, err, self.ledger()):
            self.assertNotIn(KEY[:12], text)

    def test_unsafe_env_file_is_a_clean_error(self):
        env_file = os.path.join(self.dir, "env")
        with open(env_file, "w") as f:
            f.write("OPENROUTER_API_KEY=" + KEY)
        os.chmod(env_file, 0o644)
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "", "COSTS_ENV_FILE": env_file}):
            code, out, _ = self.run_main(self.wav, result=reply("{}"))
        self.assertEqual((code, self.sent), (1, []))
        self.assertIn("refusing to read", json.loads(out)["error"])
        self.assertNotIn(KEY, out)

    def test_real_post_redacts_http_error(self):
        import urllib.error
        payload = io.BytesIO(json.dumps({"error": {"message": "invalid key " + KEY}}).encode())
        err = urllib.error.HTTPError(listen.API_URL, 401, "Unauthorized", {}, payload)
        with mock.patch.object(listen.OPENER, "open", side_effect=err):
            with self.assertRaises(listen.ListenError) as cm:
                listen.post({"model": "x"}, KEY)
        self.assertEqual(cm.exception.status, 401)
        self.assertNotIn(KEY, str(cm.exception))

    def test_limits_before_any_network_call(self):
        big = os.path.join(self.dir, "big.wav")
        with open(big, "wb") as f:
            f.write(b"\0" * (listen.MAX_INPUT_BYTES + 1))
        three = os.path.join(self.dir, "three.wav"); tone_wav(three, channels=3)
        long = os.path.join(self.dir, "long.wav"); tone_wav(long, rate=8000, secs=121)
        low = os.path.join(self.dir, "low.wav"); tone_wav(low, rate=4000)
        text = os.path.join(self.dir, "notes.txt")
        with open(text, "w") as f:
            f.write("not audio")
        for path in (big, three, long, low, text, os.path.join(self.dir, "missing.wav"), self.dir):
            code, out, _ = self.run_main(path, result=reply("{}"))
            self.assertEqual(code, 2, (path, out))
            self.assertTrue(json.loads(out)["refused_before_sending"], path)
        self.assertEqual(self.sent, [])
        self.pre_mock.assert_not_called()
        self.assertEqual(self.ledger(), "")
        code, out, _ = self.run_main(self.wav, "--question", "x" * 501, result=reply("{}"))
        self.assertEqual((code, self.sent), (2, []))

    def test_non_json_reply_kept_raw(self):
        code, out, _ = self.run_main(self.wav, result=reply("It sounds like a little puff of air, I think."))
        self.assertEqual(code, 3)
        notes = json.loads(out)
        self.assertFalse(notes["parsed"])
        self.assertEqual(notes["raw"], "It sounds like a little puff of air, I think.")
        self.assertIn("reply not JSON", json.loads(self.ledger().strip())["note"])

    def test_fenced_or_odd_json_is_normalised_and_capped(self):
        odd = dict(GOOD, resembles="a balloon", what_it_is="x" * 5000, events=[{"t_start": "0.1", "t_end": None,
                   "description": "pop"}, "junk"], seconds="n/a", extra={"cmd": "rm -rf /"})
        code, out, _ = self.run_main(self.wav, result=reply("```json\n" + json.dumps(odd) + "\n```"))
        notes = json.loads(out)
        self.assertTrue(notes["parsed"])
        self.assertEqual(notes["resembles"], ["a balloon"])
        self.assertTrue(notes["what_it_is"].endswith(listen.TRUNC))
        self.assertEqual(notes["events"], [{"t_start": 0.1, "t_end": None, "description": "pop"}])
        self.assertIsNone(notes["seconds"])
        self.assertNotIn("extra", notes)

    def test_dry_run_sends_nothing(self):
        code, out, _ = self.run_main(self.wav, "--dry-run")
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual((d["model"], d["sent"]), (listen.MODEL, False))
        self.assertAlmostEqual(d["audio_seconds"], 0.5, places=2)
        self.assertLess(d["estimated_cost_usd_at_most"], 0.25)
        self.assertEqual(self.sent, [])
        self.pre_mock.assert_not_called()
        self.assertEqual(self.ledger(), "")

    def test_cost_falls_back_to_estimate_marked(self):
        r = reply(json.dumps(GOOD)); r["usage"] = {}
        code, out, _ = self.run_main(self.wav, result=r)
        notes = json.loads(out)
        self.assertIn("estimate", notes["cost_source"])
        self.assertIn("estimate", json.loads(self.ledger().strip())["note"])

    def test_lost_answers_are_an_unknown_outcome(self):
        hits = []

        class Lost(http.server.BaseHTTPRequestHandler):
            mode = "cut"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                hits.append(self.path)
                if self.mode == "slow":
                    time.sleep(1)
                if self.mode == "cut":
                    self.send_response(200)
                    self.send_header("Content-Length", "500")
                    self.end_headers()
                    self.wfile.write(b"{")
                self.close_connection = True

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Lost)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for i, mode in enumerate(("cut", "hangup", "slow"), 1):
                Lost.mode, out = mode, io.StringIO()
                hits.clear()
                with mock.patch.object(listen, "API_URL", "http://127.0.0.1:%d/start" % server.server_port), \
                        mock.patch.object(listen, "HTTP_TIMEOUT", 0.3), contextlib.redirect_stdout(out):
                    self.assertEqual(listen.main([self.wav]), 1)
                self.assertIn("outcome is unknown", out.getvalue())
                self.assertIn("may be billed", out.getvalue())
                self.assertEqual(hits, ["/start"])
                rows = [json.loads(line) for line in self.ledger().splitlines()]
                self.assertEqual([(r["status"], r["cost"]) for r in rows], [("failed", None)] * i)
        finally:
            server.shutdown()
            server.server_close()

    def test_reply_text_is_redacted(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps(reply("heard " + KEY)).encode()
        with mock.patch.object(listen.OPENER, "open", return_value=answer):
            result = listen.post({"model": "x"}, KEY)
        self.assertEqual(listen.output_text(result), "heard [redacted]")

    def test_unwritable_notes_file_is_found_before_paying(self):
        code, out, _ = self.run_main(self.wav, "--out", os.path.join(self.wav, "notes.json"), result=reply("{}"))
        self.assertEqual((code, self.sent), (2, []))
        self.assertIn("cannot write", json.loads(out)["error"])

    def test_redirect_is_not_followed(self):
        hits = []

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with mock.patch.object(listen, "API_URL", "http://127.0.0.1:%d/start" % server.server_port):
                with self.assertRaises(listen.ListenError) as cm:
                    listen.post({"model": "x"}, KEY)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(cm.exception.status, 302)
        self.assertEqual(hits, ["/start"])


if __name__ == "__main__":
    unittest.main()
