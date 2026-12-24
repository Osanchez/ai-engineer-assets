#!/usr/bin/env python3
"""Generate game audio through the ElevenLabs or Fish Audio REST APIs.

Standard library only. Keys come from the environment (ELEVENLABS_API_KEY,
FISH_AUDIO_API_KEY) or, failing that, from the .env file in the folder you run
this from (COSTS_ENV_FILE names another file). A key is never printed, logged, or
put in an error. Set COSTS_LEDGER to a file to keep a cost ledger.

Every paid call is made at most once: no automatic retries.

Subcommands:
  sfx     ElevenLabs sound effects        (paid)
  music   ElevenLabs music                (paid)
  voice   text to speech, elevenlabs|fish (paid)
  voices  list voices / voice models      (free)
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import costs  # noqa: E402  (costs.py beside this file: balance preflight and cost ledger)

HOSTS = {
    "elevenlabs": "https://api.elevenlabs.io",
    "fish": "https://api.fish.audio",
}
KEY_VARS = {"elevenlabs": "ELEVENLABS_API_KEY", "fish": "FISH_AUDIO_API_KEY"}
# Response headers worth showing: cost, usage, request ids.
USAGE_HEADER_RE = re.compile(r"(cost|character|usage|credit|quota|request-id|ratelimit)", re.I)


class AudioError(Exception):
    pass


class NotAudio(AudioError):
    """A billed reply that is not audio; `path` is where it was kept."""

    def __init__(self, msg, path):
        super().__init__(msg)
        self.path = path


# ---------------------------------------------------------------- settings

def base_url(provider):
    """Official HTTPS host. Tests may point at a loopback fake server only."""
    override = os.environ.get("GAA_TEST_BASE_URL")
    if override:
        parsed = urllib.parse.urlparse(override)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
            raise AudioError("GAA_TEST_BASE_URL must be an http://127.0.0.1 test server")
        return override.rstrip("/")
    return HOSTS[provider]


def allowed_netloc(provider):
    return urllib.parse.urlparse(base_url(provider)).netloc


# ---------------------------------------------------------------- keys

def load_key(provider):
    key = costs.load_key(provider)
    if not key:
        raise AudioError("%s is not set in the environment or in .env" % KEY_VARS[provider])
    return key


# ---------------------------------------------------------------- HTTP

def redact(text, key):
    if key:
        text = text.replace(key, "[REDACTED]")
    return text


STATUS_HINTS = {
    401: "unauthorized: the key is wrong, revoked, or lacks a permission this endpoint needs",
    402: "payment required: the plan or balance does not cover this request",
    403: "forbidden: the key lacks a permission or the plan does not allow this option",
    422: "the API rejected the request parameters",
    429: "rate or concurrency limit reached; wait and run again yourself (no automatic retry)",
}


def http(provider, method, path, key, query=None, body=None, extra_headers=None, timeout=180):
    url = base_url(provider) + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Accept": "*/*", "User-Agent": "game-asset-audio/1"}
    if provider == "elevenlabs":
        headers["xi-api-key"] = key
    else:
        headers["Authorization"] = "Bearer " + key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    headers.update(extra_headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(costs.NoRedirect)  # a 3xx surfaces as an HTTPError
    try:
        resp = opener.open(req, timeout=timeout)
        return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        try:
            payload = err.read()
        except costs.LOST_ANSWER:
            payload = b""
        hdrs = dict(err.headers.items()) if err.headers else {}
        if 300 <= err.code < 400:
            target = hdrs.get("Location", "")
            netloc = urllib.parse.urlparse(urllib.parse.urljoin(url, target)).netloc
            where = "another host (%s)" % netloc if netloc != allowed_netloc(provider) else "the same host"
            raise AudioError(redact("HTTP %d redirect to %s refused; redirects are never followed"
                                    % (err.code, where), key))
        detail = redact(payload.decode("utf-8", "replace"), key)[:600]
        hint = STATUS_HINTS.get(err.code, "request failed")
        raise AudioError(redact("HTTP %d %s. Server said: %s" % (err.code, hint, detail), key))
    except costs.LOST_ANSWER as err:
        msg = "network error: %s" % getattr(err, "reason", err)
        if method == "POST":
            msg += (". No complete answer came back: the outcome is unknown and the call may be billed. "
                    "It was not retried; check the usage page at %s first" % provider)
        raise AudioError(redact(msg, key))


def print_usage_headers(headers, key):
    shown = {k: v for k, v in headers.items() if USAGE_HEADER_RE.search(k)}
    for k, v in sorted(shown.items()):
        print(redact("  response header %s: %s" % (k, v), key))
    if not shown:
        print("  (no cost or usage header returned)")


# ---------------------------------------------------------------- audio checks

def sniff_audio(data):
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    return None


def audio_seconds(path):
    """Duration from the WAV header, else via macOS afinfo; None if unavailable."""
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError, ZeroDivisionError):
        pass  # not a plain PCM WAV
    try:
        out = subprocess.run(["/usr/bin/afinfo", path], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"estimated duration:\s*([0-9.]+)", out)
    return float(m.group(1)) if m else None


def save_audio(data, out, expect_raw_pcm=False):
    kind = sniff_audio(data)
    if kind is None and not expect_raw_pcm:
        failed = costs.write_unused(out + ".failed", data)
        raise NotAudio("response is not audio (%d bytes); kept as %s for inspection"
                       % (len(data), failed), failed)
    with open(out, "wb") as fh:
        fh.write(data)
    seconds = audio_seconds(out) if kind else None
    return kind or "pcm", seconds


# ---------------------------------------------------------------- log

def log_path(out):
    """sound-log.md in the nearest parent folder called "sounds", else beside the file."""
    folder = os.path.dirname(os.path.abspath(out))
    probe = folder
    while os.path.dirname(probe) != probe:
        if os.path.basename(probe) == "sounds":
            return os.path.join(probe, "sound-log.md")
        probe = os.path.dirname(probe)
    return os.path.join(folder, "sound-log.md")


def append_log(out, kind, prompt, provider, model, voice, seconds):
    log = log_path(out)
    new = not os.path.exists(log)
    rel = os.path.relpath(os.path.abspath(out), os.path.dirname(log))
    cell = lambda s: str(s if s not in (None, "") else "-").replace("|", "\\|").replace("\n", " ")
    length = "%.2f s" % seconds if seconds else "-"
    with open(log, "a", encoding="utf-8") as fh:
        if new:
            fh.write("# Generated sounds\n\n| file | kind | prompt | provider | model | voice | length | date |\n"
                     "|---|---|---|---|---|---|---|---|\n")
        fh.write("| %s |\n" % " | ".join(cell(x) for x in (
            rel, kind, prompt, provider, model, voice, length, datetime.date.today().isoformat())))
    return log


# ---------------------------------------------------------------- commands

def estimate(args, provider, body):
    """(cost, unit) from what the docs state, else (None, unit).

    ElevenLabs text to speech: 1 credit per character (multilingual/v2/v3 models),
    0.5 per character for flash/turbo models. SFX, music and Fish are not stated
    plainly, so they are unknown."""
    if provider == "elevenlabs":
        if args.cmd == "voice":
            per = 0.5 if any(w in body.get("model_id", "") for w in ("flash", "turbo")) else 1.0
            return len(args.text) * per, "credits"
        return None, "credits"
    return None, "usd"


def ledger_record(args, provider, body, extra, out, status, headers, note=None):
    cost = None
    for k, v in (headers or {}).items():
        if k.lower() == "character-cost":
            try:
                cost = float(v)
            except ValueError:
                pass
    unit = "credits" if provider == "elevenlabs" else "usd"
    prompt = getattr(args, "text", None) or getattr(args, "prompt", None) or ""
    model = body.get("model_id") if provider == "elevenlabs" else extra.get("model")
    costs.record(args.cmd, prompt[:80], provider, model, cost, unit, status,
                 out, note)


def build_request(args):
    """Return (provider, method, path, query, body, extra_headers, summary)."""
    if args.cmd == "sfx":
        body = {"text": args.text, "model_id": args.model, "loop": args.loop,
                "prompt_influence": args.prompt_influence, "duration_seconds": args.duration}
        return ("elevenlabs", "POST", "/v1/sound-generation", {"output_format": args.format}, body, {},
                "requested %s seconds of sound effect" % (args.duration if args.duration else "auto"))
    if args.cmd == "music":
        body = {"prompt": args.prompt, "music_length_ms": args.length_ms, "model_id": args.model,
                "force_instrumental": args.instrumental}
        return ("elevenlabs", "POST", "/v1/music", {"output_format": args.format}, body, {},
                "requested %.1f seconds of music" % (args.length_ms / 1000.0))
    if args.cmd == "voice":
        chars = "requested %d characters of speech" % len(args.text)
        if args.provider == "elevenlabs":
            if not args.voice:
                raise AudioError("--voice VOICE_ID is required (list them with: voices)")
            body = {"text": args.text, "model_id": args.model or "eleven_multilingual_v2"}
            return ("elevenlabs", "POST", "/v1/text-to-speech/" + urllib.parse.quote(args.voice, safe=""),
                    {"output_format": args.format or "mp3_44100_128"}, body, {}, chars)
        body = {"text": args.text, "format": args.format or "mp3"}
        if args.voice:
            body["reference_id"] = args.voice
        return ("fish", "POST", "/v1/tts", None, body, {"model": args.model or "s3-pro"}, chars)
    if args.cmd == "voices":
        if args.provider == "elevenlabs":
            return ("elevenlabs", "GET", "/v1/voices", None, None, {}, "free listing")
        q = {"page_size": args.limit}
        if args.mine:
            q["self"] = "true"
        return ("fish", "GET", "/model", q, None, {}, "free listing")
    raise AudioError("unknown command")


def run(args):
    provider, method, path, query, body, extra, summary = build_request(args)
    paid = args.cmd != "voices"
    if paid:
        out = os.path.abspath(args.out)
        if os.path.exists(out) and not args.force:
            raise AudioError("%s exists; pass --force to overwrite" % out)
    if args.dry_run:
        url = base_url(provider) + path + ("?" + urllib.parse.urlencode(query) if query else "")
        print("DRY RUN (no request sent, key not shown)")
        print("  %s %s" % (method, url))
        auth = "xi-api-key: <%s>" % KEY_VARS[provider] if provider == "elevenlabs" \
            else "Authorization: Bearer <%s>" % KEY_VARS[provider]
        print("  header %s" % auth)
        for k, v in extra.items():
            print("  header %s: %s" % (k, v))
        if body is not None:
            print("  body " + json.dumps(body))
        print("  " + summary)
        if paid:
            est, unit = estimate(args, provider, body)
            costs.preflight(provider, est, unit, args.allow_unknown_balance,
                            base=os.environ.get("GAA_TEST_BASE_URL") or None)
        return 0
    key = load_key(provider)
    if paid:
        est, unit = estimate(args, provider, body)
        ok, _ = costs.preflight(provider, est, unit, args.allow_unknown_balance, key=key,
                                base=os.environ.get("GAA_TEST_BASE_URL") or None)
        if not ok:
            raise AudioError("preflight refused; nothing was sent")
        costs.prepare_output(out)
    print("%s %s %s: %s" % (provider, method, path, summary))
    try:
        status, headers, data = http(provider, method, path, key, query, body, extra)
    except AudioError as err:
        if paid:
            ledger_record(args, provider, body, extra, None, "failed", None, str(err)[:200])
        raise
    print_usage_headers(headers, key)
    if not paid:
        try:
            listing = json.loads(data.decode("utf-8"))
            items = listing.get("voices") if provider == "elevenlabs" else listing.get("items")
            for v in items or []:
                if provider == "elevenlabs":
                    line = "%s  %s  %s" % (v.get("voice_id"), v.get("name"), v.get("category", ""))
                else:
                    line = "%s  %s" % (v.get("_id") or v.get("id"), v.get("title"))
                print(redact(line, key))
        except (AttributeError, TypeError, ValueError):
            raise AudioError("%s returned a listing this script cannot read" % provider)
        return 0
    raw_pcm = str(getattr(args, "format", "") or "").startswith("pcm")
    try:
        kind, seconds = save_audio(data, out, expect_raw_pcm=raw_pcm)
    except NotAudio as err:
        ledger_record(args, provider, body, extra, err.path, "failed", headers,
                      "billed response was not audio")
        raise
    ledger_record(args, provider, body, extra, out, "ok", headers)
    print("saved %s (%s, %d bytes, %s)" % (out, kind, len(data),
                                            "%.2f s" % seconds if seconds else "length unknown"))
    if args.cmd == "sfx" and args.duration and seconds and abs(seconds - args.duration) > 0.5:
        print("WARNING: length %.2f s differs from the requested %.2f s" % (seconds, args.duration))
    prompt = getattr(args, "text", None) or getattr(args, "prompt", None)
    model = body.get("model_id") if provider == "elevenlabs" else extra.get("model")
    log = append_log(out, args.cmd, prompt, provider, model, getattr(args, "voice", None), seconds)
    print("logged in %s" % log)
    print("Listening gate: a person must hear and approve this file before it goes into a game.")
    return 0


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--out", required=True, help="output file (.mp3 by default)")
        sp.add_argument("--dry-run", action="store_true", help="print the request, send nothing")
        sp.add_argument("--force", action="store_true", help="overwrite an existing output file")
        sp.add_argument("--allow-unknown-balance", action="store_true",
                        help="go ahead when the balance cannot be read")

    s = sub.add_parser("sfx", help="ElevenLabs sound effect (paid)")
    s.add_argument("text")
    s.add_argument("--duration", type=float, default=None, help="0.5 to 30 seconds; omit for auto")
    s.add_argument("--loop", action="store_true")
    s.add_argument("--prompt-influence", type=float, default=0.3, help="0 to 1")
    s.add_argument("--model", default="eleven_text_to_sound_v2",
                   choices=["eleven_text_to_sound_v2", "eleven_text_to_sound_v3"])
    s.add_argument("--format", default="mp3_44100_128", help="wav_44100/pcm_44100 need the Pro plan")
    s.add_argument("--provider", choices=["elevenlabs"], default="elevenlabs")
    common(s)

    m = sub.add_parser("music", help="ElevenLabs music (paid)")
    m.add_argument("prompt")
    m.add_argument("--length-ms", type=int, default=30000, help="3000 to 600000")
    m.add_argument("--model", default="music_v1", choices=["music_v1", "music_v2", "music_v2_5"])
    m.add_argument("--instrumental", action="store_true", help="force_instrumental")
    m.add_argument("--format", default="mp3_44100_128")
    m.add_argument("--provider", choices=["elevenlabs"], default="elevenlabs")
    common(m)

    v = sub.add_parser("voice", help="text to speech (paid)")
    v.add_argument("text")
    v.add_argument("--provider", choices=["elevenlabs", "fish"], default="elevenlabs")
    v.add_argument("--voice", help="ElevenLabs voice_id or Fish reference_id")
    v.add_argument("--model", help="ElevenLabs model_id (default eleven_multilingual_v2) or Fish model header (default s3-pro)")
    v.add_argument("--format", help="ElevenLabs output_format (default mp3_44100_128) or Fish format mp3|wav|opus|pcm")
    common(v)

    l = sub.add_parser("voices", help="list voices (free)")
    l.add_argument("--provider", choices=["elevenlabs", "fish"], default="elevenlabs")
    l.add_argument("--mine", action="store_true", help="Fish: only your own voice models")
    l.add_argument("--limit", type=int, default=20, help="Fish page size")
    l.add_argument("--dry-run", action="store_true")
    return p


def validate(args):
    if args.cmd == "sfx":
        if args.duration is not None and not 0.5 <= args.duration <= 30:
            raise AudioError("--duration must be between 0.5 and 30")
        if not 0 <= args.prompt_influence <= 1:
            raise AudioError("--prompt-influence must be between 0 and 1")
    if args.cmd == "music" and not 3000 <= args.length_ms <= 600000:
        raise AudioError("--length-ms must be between 3000 and 600000")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        validate(args)
        return run(args)
    except (AudioError, costs.CostError) as err:
        msg = str(err)
        for var in KEY_VARS.values():  # last line of defence
            msg = redact(msg, os.environ.get(var, ""))
        print("ERROR: " + msg, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
