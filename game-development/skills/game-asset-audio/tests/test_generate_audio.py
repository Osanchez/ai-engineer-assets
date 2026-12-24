"""Tests for generate_audio.py against a local fake server. No real API is called."""
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import wave

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_audio.py")
FAKE_KEY = "FAKE_TEST_KEY_0123456789abcdef"


def wav_bytes(seconds=1.5, rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


class Fake(http.server.BaseHTTPRequestHandler):
    mode = "ok"
    calls = []
    balance = "ok"  # ok | low | 403

    def _balance(self):
        if Fake.balance == "403":
            body = b'{"detail": "missing_permissions"}'
            self.send_response(403)
        else:
            left = 5 if Fake.balance == "low" else 9000
            data = {"character_limit": 10000, "character_count": 10000 - left, "credit": left}
            body = json.dumps(data).encode()
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

    def _reply(self):
        if self.path.startswith(("/v1/user/subscription", "/wallet/self/api-credit")):
            return self._balance()
        length = int(self.headers.get("Content-Length") or 0)
        Fake.calls.append((self.path, {k.lower(): v for k, v in self.headers.items()}, self.rfile.read(length)))
        m = Fake.mode
        if m == "ok":
            body = wav_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("character-cost", "42")
        elif m == "html":
            body = b"<html>not audio</html>"
            self.send_response(200)
        elif m in ("401", "402", "429"):
            # Echo the key back to make sure it is redacted.
            body = ('{"detail": "bad %s"}' % self.headers.get("xi-api-key", "")).encode()
            self.send_response(int(m))
        elif m == "redirect":
            body = b""
            self.send_response(302)
            self.send_header("Location", "https://evil.example.com/steal")
        elif m == "loop redirect":
            if self.path == "/elsewhere":
                body = wav_bytes()
                self.send_response(200)
            else:
                body = b""
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
        elif m == "cut":
            self.send_response(200)
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b"RIFF")
            return
        elif m == "hangup":
            self.close_connection = True
            return
        elif m == "header echo":
            body = wav_bytes()
            self.send_response(200)
            self.send_header("x-usage", FAKE_KEY)
        elif m == "long echo":
            body = b"x" * 590 + FAKE_KEY.encode()
            self.send_response(400)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _reply


class AudioScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Fake.mode = "ok"
        Fake.calls = []
        Fake.balance = "ok"
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "mygame"))
        self.env_file = os.path.join(self.root, ".env")
        with open(self.env_file, "w") as fh:
            fh.write("# test\nELEVENLABS_API_KEY=%s\nFISH_AUDIO_API_KEY='%s'\n" % (FAKE_KEY, FAKE_KEY))
        os.chmod(self.env_file, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        env = {k: v for k, v in os.environ.items() if k not in ("ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY")}
        env.update(GAA_TEST_BASE_URL=self.base, COSTS_ENV_FILE=self.env_file,
                   COSTS_LEDGER=os.path.join(self.root, "costs", "ledger.jsonl"))
        p = subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True, env=env)
        self.assertNotIn(FAKE_KEY, p.stdout + p.stderr)
        return p

    def out(self, name="sfx/a.wav"):
        return os.path.join(self.root, "mygame", "assets", "sounds", name)

    def test_success_writes_audio_and_log(self):
        p = self.run_script("sfx", "BONK soft", "--duration", "1.5", "--out", self.out())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("character-cost: 42", p.stdout)
        self.assertIn("1.50 s", p.stdout)
        self.assertEqual(Fake.calls[0][1].get("xi-api-key"), FAKE_KEY)
        log = open(os.path.join(self.root, "mygame", "assets", "sounds", "sound-log.md")).read()
        self.assertIn("| sfx | BONK soft | elevenlabs | eleven_text_to_sound_v2 | - | 1.50 s |", log)
        self.assertNotIn(FAKE_KEY, log)

    def test_dry_run_makes_no_call(self):
        p = self.run_script("sfx", "BONK", "--out", self.out(), "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("DRY RUN", p.stdout)
        self.assertEqual(Fake.calls, [])
        self.assertFalse(os.path.exists(self.out()))

    def test_dry_run_without_a_key_from_another_folder(self):
        env = {k: v for k, v in os.environ.items() if k not in ("ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY")}
        env.update(GAA_TEST_BASE_URL=self.base, COSTS_ENV_FILE=os.path.join(self.root, "none"))
        p = subprocess.run([sys.executable, os.path.abspath(SCRIPT), "sfx", "BONK", "--out", "a.mp3", "--dry-run"],
                           capture_output=True, text=True, env=env, cwd=os.path.join(self.root, "mygame"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ELEVENLABS_API_KEY is not set", p.stdout)
        self.assertEqual(Fake.calls, [])
        self.assertEqual(os.listdir(os.path.join(self.root, "mygame")), [])

    def test_log_sits_beside_the_file_without_a_sounds_folder(self):
        p = self.run_script("sfx", "BONK", "--out", os.path.join(self.root, "mygame", "a.wav"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.root, "mygame", "sound-log.md")))

    def test_env_permission_refused(self):
        os.chmod(self.env_file, 0o644)
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        self.assertIn("refusing to read", p.stderr)
        self.assertEqual(Fake.calls, [])

    def test_no_overwrite_without_force(self):
        os.makedirs(os.path.dirname(self.out()))
        open(self.out(), "wb").write(b"old")
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        self.assertIn("--force", p.stderr)
        self.assertEqual(Fake.calls, [])
        p = self.run_script("sfx", "BONK", "--out", self.out(), "--force")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_non_audio_response(self):
        Fake.mode = "html"
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        self.assertIn("not audio", p.stderr)
        self.assertFalse(os.path.exists(self.out()))
        self.assertTrue(os.path.exists(self.out() + ".failed"))

    def test_error_statuses_redacted_and_not_retried(self):
        for code, word in (("401", "unauthorized"), ("402", "payment required"), ("429", "rate")):
            Fake.mode = code
            Fake.calls = []
            p = self.run_script("sfx", "BONK", "--out", self.out())
            self.assertEqual(p.returncode, 1)
            self.assertIn("HTTP %s" % code, p.stderr)
            self.assertIn(word, p.stderr)
            self.assertIn("[REDACTED]", p.stderr)
            self.assertEqual(len(Fake.calls), 1)

    def test_redirect_to_other_host_refused(self):
        Fake.mode = "redirect"
        p = self.run_script("music", "calm", "--out", self.out("music/m.wav"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("redirect to another host (evil.example.com) refused", p.stderr)
        self.assertEqual(len(Fake.calls), 1)

    def test_redirect_on_the_same_host_is_not_followed(self):
        Fake.mode = "loop redirect"
        for args in (("sfx", "BONK"), ("voice", "hello", "--provider", "fish")):
            Fake.calls = []
            p = self.run_script(*args, "--out", self.out())
            self.assertEqual(p.returncode, 1)
            self.assertEqual(len(Fake.calls), 1)
            self.assertNotEqual(Fake.calls[0][0], "/elsewhere")

    def test_lost_answers_are_an_unknown_outcome(self):
        for i, mode in enumerate(("cut", "hangup"), 1):
            Fake.mode = mode
            Fake.calls = []
            p = self.run_script("sfx", "BONK", "--out", self.out())
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("Traceback", p.stderr)
            self.assertIn("outcome is unknown", p.stderr)
            self.assertIn("may be billed", p.stderr)
            self.assertEqual(len(Fake.calls), 1)
            rows = self.ledger()
            self.assertEqual(len(rows), i)
            self.assertEqual((rows[-1]["status"], rows[-1]["cost"]), ("failed", None))

    def test_all_server_text_is_redacted(self):
        Fake.mode = "header echo"
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertIn("x-usage: [REDACTED]", p.stdout)
        Fake.mode = "long echo"  # the key straddles the 600 character cut
        p = self.run_script("sfx", "BONK", "--out", self.out("sfx/b.wav"))
        self.assertNotIn(FAKE_KEY[:8], p.stderr)

    def test_unwritable_output_is_found_before_paying(self):
        with open(os.path.join(self.root, "mygame", "assets"), "w"):
            pass
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(Fake.calls, [])

    def test_failed_reply_never_replaces_an_earlier_one(self):
        Fake.mode = "html"
        for _ in range(2):
            self.run_script("sfx", "BONK", "--out", self.out())
        kept = [n for n in os.listdir(os.path.dirname(self.out())) if n.endswith(".failed")]
        self.assertEqual(len(kept), 2)
        self.assertEqual(sorted(os.path.basename(r["file"]) for r in self.ledger()), sorted(kept))

    def test_fish_voice_uses_bearer(self):
        p = self.run_script("voice", "hello", "--provider", "fish", "--out", self.out("vo/h.wav"))
        self.assertEqual(p.returncode, 0, p.stderr)
        path, headers, _ = Fake.calls[0]
        self.assertEqual(path, "/v1/tts")
        self.assertEqual(headers.get("authorization"), "Bearer " + FAKE_KEY)

    def test_non_loopback_override_rejected(self):
        env = dict(os.environ, GAA_TEST_BASE_URL="http://example.com", COSTS_ENV_FILE=self.env_file)
        p = subprocess.run([sys.executable, SCRIPT, "sfx", "x", "--out", self.out(), "--dry-run"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("127.0.0.1", p.stderr)

    def ledger(self):
        path = os.path.join(self.root, "costs", "ledger.jsonl")
        if not os.path.exists(path):
            return []
        return [json.loads(l) for l in open(path) if l.strip()]

    def test_preflight_and_ledger_on_success(self):
        p = self.run_script("sfx", "BONK soft", "--out", self.out())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("PREFLIGHT", p.stdout)
        self.assertIn("9000 credits", p.stdout)
        rows = self.ledger()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["status"], rows[0]["cost"], rows[0]["unit"]), ("ok", 42.0, "credits"))
        for name in os.listdir(os.path.join(self.root, "costs")):
            self.assertNotIn(FAKE_KEY, open(os.path.join(self.root, "costs", name)).read())

    def test_ledger_on_billed_failure(self):
        Fake.mode = "html"
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        rows = self.ledger()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertTrue(rows[0]["file"].endswith(".failed"))

    def test_low_balance_refused(self):
        Fake.balance = "low"
        p = self.run_script("voice", "hello there friend", "--voice", "v1", "--out", self.out("vo/a.wav"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("REFUSED", p.stdout)
        self.assertEqual(Fake.calls, [])
        self.assertEqual(self.ledger(), [])

    def test_unknown_balance_needs_option(self):
        Fake.balance = "403"
        p = self.run_script("sfx", "BONK", "--out", self.out())
        self.assertEqual(p.returncode, 1)
        self.assertIn("user_read", p.stdout)
        self.assertEqual(Fake.calls, [])
        p = self.run_script("sfx", "BONK", "--out", self.out(), "--allow-unknown-balance")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(Fake.calls), 1)

    def test_dry_run_shows_preflight(self):
        p = self.run_script("voice", "hello", "--voice", "v1", "--out", self.out("vo/b.wav"), "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("estimated cost: 5 credits", p.stdout)
        self.assertEqual(Fake.calls, [])


if __name__ == "__main__":
    unittest.main()
