#!/usr/bin/env python3
"""Written listening notes for one short audio file, from a model that can hear.

Usage:
  python3 listen.py FILE [--question "..."] [--out notes.json] [--dry-run]
                                [--allow-unknown-balance]

Sends ONE request to OpenRouter's Responses API (POST /api/v1/responses) holding only the audio, converted
locally to mono 16-bit 16 kHz WAV with macOS `afconvert` (this also drops any tags or metadata), and a fixed
instruction (plus the --question text when given). Prints JSON notes: words, what_it_is, resembles, events,
pitch, rhythm, texture, mood, seconds, confidence, and answer when a question was given. A reply that is not
valid JSON is kept under "raw" with "parsed": false.

Limits (refused before anything is sent): a local regular file of at most 8 MB, at most 120 s, at most 2
channels, sample rate 8-192 kHz.

Never retries. With COSTS_LEDGER set, every real call appends one line to that cost ledger. The key comes from
the environment or the .env file in the folder you run this from, and is never printed or logged.
Exit codes: 0 notes parsed, 3 notes not parsed (raw kept), 2 file refused, 1 request failed or refused.
"""
import argparse
import base64
import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import costs  # noqa: E402  (costs.py beside this file: key loader, balance preflight, cost ledger)

# --- The model: one config value. Read from https://openrouter.ai/api/v1/models on 2026-12-18:
# "openai/gpt-6.3-astra" (OpenAI: GPT-6.3 Astra), input_modalities file/image/text/audio, output text.
MODEL = "openai/gpt-6.3-astra"
# Listed pricing (usd per token) for that model on 2026-12-18. It lists no separate "audio" price, so audio
# input is estimated at the prompt price. Prompts over 272,000 tokens cost more; a 120 s clip is far below.
PRICE_PROMPT = 0.000008
PRICE_COMPLETION = 0.00004
# Not published for this model: a deliberately high guess of audio tokens per second, so the estimate is an
# upper bound rather than a likely figure.
AUDIO_TOKENS_PER_S = 50
MAX_OUTPUT_TOKENS = 2500
API_URL = "https://openrouter.ai/api/v1/responses"
ACTIVITY_URL = "https://openrouter.ai/activity"
HTTP_TIMEOUT = 180

# --- File bounds, checked before anything is converted or sent.
MIN_RATE, MAX_RATE = 8000, 192000
MAX_SECONDS = 120.0
MAX_CHANNELS = 2
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_DECODED_BYTES = 8 * 1024 * 1024
TARGET_RATE = 16000
TOOL_TIMEOUT = 60
MAX_QUESTION_CHARS = 500

# --- Caps on the model's text (it is untrusted data): keeps saved notes small.
MAX_TEXT = 600
MAX_ITEMS = 10
MAX_ITEM_TEXT = 200
MAX_EVENTS = 24
MAX_EVENT_TEXT = 300
MAX_RAW = 6000
TRUNC = " [truncated]"

STRING_FIELDS = ("words", "what_it_is", "pitch", "rhythm", "texture", "mood", "confidence")
FIELDS = ("words", "what_it_is", "resembles", "events", "pitch", "rhythm", "texture", "mood", "seconds",
          "confidence")

INSTRUCTION = (
    "You are listening to one short audio clip. It is either a sound effect for a video game or a "
    "person imitating such a sound with their voice. Describe what you hear; do not judge whether it is good "
    "or bad. When you cannot tell something, say so in that field instead of guessing.\n"
    "Reply with one JSON object only (no prose, no code fences) with exactly these keys:\n"
    '"words": anything spoken, verbatim, or "" if there are no words;\n'
    '"what_it_is": one plain sentence saying what the sound is;\n'
    '"resembles": a list of up to 5 short phrases naming things it sounds like;\n'
    '"events": a list of {"t_start": seconds, "t_end": seconds, "description": text} covering the attack, '
    "the body, the release and anything else distinct, in time order;\n"
    '"pitch": how the pitch moves, in plain words;\n'
    '"rhythm": the rhythm or timing pattern;\n'
    '"texture": for example noisy, tonal, wet, dry, airy, crunchy, buzzy;\n'
    '"mood": the feeling it gives;\n'
    '"seconds": the length of the clip in seconds, as a number;\n'
    '"confidence": how sure you are of this description, in your own words;\n'
    '"answer": your answer to the question below, or "" if there is no question.'
)


class ListenError(Exception):
    """The file was refused or the request failed. `limit` is True for a refused file (nothing was sent)."""

    def __init__(self, msg, limit=False, status=None):
        super().__init__(msg)
        self.limit = limit
        self.status = status


# ---------------------------------------------------------------- local checks and conversion

def _tool(name):
    path = shutil.which(name)
    if not path:
        raise ListenError(f"{name} (macOS) is not available", limit=True)
    return path


def probe(path):
    """(channels, sample rate, seconds) from macOS afinfo."""
    try:
        p = subprocess.run([_tool("afinfo"), path], capture_output=True, text=True, timeout=TOOL_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ListenError("afinfo took too long", limit=True)
    fmt = re.search(r"Data format:\s+(\d+) ch,\s+([\d.]+) Hz", p.stdout)
    dur = re.search(r"estimated duration:\s+([\d.]+) sec", p.stdout)
    if p.returncode != 0 or not fmt or not dur:
        raise ListenError("not a readable audio file (afinfo cannot read its format)", limit=True)
    return int(fmt.group(1)), float(fmt.group(2)), float(dur.group(1))


def check_bounds(channels, rate, seconds):
    if not MIN_RATE <= rate <= MAX_RATE:
        raise ListenError(f"sample rate {rate:g} Hz is outside {MIN_RATE}-{MAX_RATE} Hz", limit=True)
    if channels < 1 or channels > MAX_CHANNELS:
        raise ListenError(f"{channels} channels (at most {MAX_CHANNELS})", limit=True)
    if seconds > MAX_SECONDS:
        raise ListenError(f"{seconds:.1f} s is longer than {MAX_SECONDS:.0f} s", limit=True)
    if seconds <= 0:
        raise ListenError("the file has no audio", limit=True)


def wav_data_seconds(buf):
    """Seconds of a mono 16-bit TARGET_RATE WAV (as afconvert writes it), following the RIFF chunks."""
    if buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise ListenError("conversion did not produce a WAV", limit=True)
    pos = 12
    while pos + 8 <= len(buf):
        cid, size = buf[pos:pos + 4], int.from_bytes(buf[pos + 4:pos + 8], "little")
        if cid == b"data":
            return min(size, len(buf) - pos - 8) / (TARGET_RATE * 2)
        pos += 8 + size + (size & 1)
    raise ListenError("converted WAV has no data", limit=True)


def prepare(path):
    """(wav bytes, seconds) for one local audio file, after every bound is checked. Raises ListenError."""
    path = os.path.abspath(path)  # never hand a tool something that starts with "-"
    if not os.path.isfile(path):
        raise ListenError(f"not a local file: {os.path.basename(path)}", limit=True)
    if os.path.getsize(path) > MAX_INPUT_BYTES:
        raise ListenError(f"file is larger than {MAX_INPUT_BYTES // (1024 * 1024)} MB", limit=True)
    channels, rate, seconds = probe(path)
    check_bounds(channels, rate, seconds)
    tmp = tempfile.mkdtemp(prefix="listen-")
    try:
        out = os.path.join(tmp, "clip.wav")
        try:
            p = subprocess.run([_tool("afconvert"), "-f", "WAVE", "-c", "1", "-d", f"LEI16@{TARGET_RATE}", path, out],
                               capture_output=True, text=True, timeout=TOOL_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ListenError("afconvert took too long", limit=True)
        if p.returncode != 0 or not os.path.exists(out):
            raise ListenError("cannot convert this format with afconvert", limit=True)
        if os.path.getsize(out) > MAX_DECODED_BYTES:
            raise ListenError("converted audio is too large", limit=True)
        with open(out, "rb") as f:
            wav = f.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    secs = wav_data_seconds(wav)
    if secs > MAX_SECONDS + 1:
        raise ListenError(f"converted audio is longer than {MAX_SECONDS:.0f} s", limit=True)
    return wav, secs


# ---------------------------------------------------------------- request

def instruction_text(question):
    if question:
        return INSTRUCTION + "\n\nQuestion: " + question
    return INSTRUCTION


def build_body(wav, question=None):
    """The whole request body: the model, one user message (instruction + audio), and an output cap."""
    return {
        "model": MODEL,
        "input": [{
            "role": "user",
            "content": [
                {"type": "input_text", "text": instruction_text(question)},
                {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode("ascii"),
                                                         "format": "wav"}},
            ],
        }],
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }


def estimate_usd(seconds, question=None):
    """Upper-bound estimate from the listed pricing: audio + instruction at the prompt price, the full output
    cap at the completion price."""
    prompt_tokens = math.ceil(seconds * AUDIO_TOKENS_PER_S) + len(instruction_text(question)) // 3 + 50
    return round(prompt_tokens * PRICE_PROMPT + MAX_OUTPUT_TOKENS * PRICE_COMPLETION, 6)


_redact = costs.redact
OPENER = urllib.request.build_opener(costs.NoRedirect)  # the key must not reach another host


def post(body, key):
    """POST the body; returns the parsed JSON response. Raises ListenError with the HTTP status. No retry."""
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                          "User-Agent": "listen-tool/1"})
    try:
        with OPENER.open(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
            err = payload.get("error", payload) if isinstance(payload, dict) else payload
            detail = err.get("message", "") if isinstance(err, dict) else str(err)
        except Exception:
            pass
        raise ListenError(f"HTTP {exc.code} from OpenRouter: {_redact(detail or exc.reason, key)[:300]}",
                          status=exc.code)
    except costs.LOST_ANSWER as exc:
        raise ListenError(f"no complete answer ({_redact(getattr(exc, 'reason', exc), key)[:200]}); the outcome "
                          "is unknown and the call may be billed", status=0)
    try:
        # Decoded and written out again first, so an escaped key is caught too.
        return json.loads(_redact(json.dumps(json.loads(raw.decode("utf-8")), ensure_ascii=False), key))
    except ValueError:
        raise ListenError("OpenRouter returned a response that is not JSON", status=200)


# ---------------------------------------------------------------- reply

def output_text(result):
    """The model's text from a Responses API result."""
    if not isinstance(result, dict):
        return ""
    if isinstance(result.get("output_text"), str) and result["output_text"]:
        return result["output_text"]
    parts = []
    for item in result.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") in ("output_text", "text") and isinstance(c.get("text"), str):
                    parts.append(c["text"])
    return "".join(parts)


def clip(value, n):
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + TRUNC


def num(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 3) if math.isfinite(f) else None


def parse_reply(text):
    """The JSON object in the reply, or None. Accepts a code-fenced object or one surrounded by prose."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    for candidate in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t and "}" in t else ""):
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def normalise(obj, question):
    """Every field, typed and capped. Unknown keys from the model are dropped."""
    notes = {}
    for k in STRING_FIELDS:
        v = obj.get(k)
        notes[k] = "" if v is None else clip(v, MAX_TEXT)
    res = obj.get("resembles")
    if isinstance(res, str):
        res = [res]
    notes["resembles"] = [clip(x, MAX_ITEM_TEXT) for x in (res if isinstance(res, list) else [])[:MAX_ITEMS]
                          if isinstance(x, (str, int, float)) and not isinstance(x, bool)]
    events = []
    for e in (obj.get("events") if isinstance(obj.get("events"), list) else [])[:MAX_EVENTS]:
        if isinstance(e, dict):
            events.append({"t_start": num(e.get("t_start")), "t_end": num(e.get("t_end")),
                           "description": clip(e.get("description") or "", MAX_EVENT_TEXT)})
    notes["events"] = events
    notes["seconds"] = num(obj.get("seconds"))
    if question:
        notes["answer"] = clip(obj.get("answer") or "", MAX_TEXT)
    missing = [k for k in FIELDS + (("answer",) if question else ()) if k not in obj]
    if missing:
        notes["missing_fields"] = missing
    return notes


def reported_cost(result):
    """(usd, source): the cost OpenRouter reports, else computed from the token counts, else (None, None)."""
    usage = result.get("usage") if isinstance(result, dict) else None
    if isinstance(usage, dict):
        for k in ("cost", "total_cost"):
            c = num(usage.get(k)) if usage.get(k) is not None else None
            if c is not None:
                return float(usage[k]), "reported by OpenRouter"
        i, o = num(usage.get("input_tokens")), num(usage.get("output_tokens"))
        if i is not None and o is not None:
            return round(i * PRICE_PROMPT + o * PRICE_COMPLETION, 6), "computed from token counts and listed prices"
    return None, None


def usage_counts(result):
    """Token counts from the response (numbers only), so audio tokens per second can be read off real calls:
    input/output/reasoning tokens and any audio-token detail OpenRouter reports."""
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return None
    out = {}
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        if num(usage.get(k)) is not None:
            out[k] = num(usage.get(k))
    for group in ("input_tokens_details", "output_tokens_details"):
        d = usage.get(group)
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(k, str) and len(k) <= 40 and num(v) is not None:
                    out[f"{group}.{k}"] = num(v)
    return out or None


def _ledger(path, cost, status, note):
    costs.record("other", "listening notes (hearing model)", "openrouter", MODEL, cost, "usd", status,
                 os.path.abspath(path), note)


# ---------------------------------------------------------------- the whole run

def listen_file(path, question=None, allow_unknown_balance=False, log=sys.stderr):
    """Notes dict for one file: one paid request, logged in the ledger. Raises ListenError when the file is
    refused (nothing sent, nothing logged) or the request fails (logged as failed). Messages go to `log`."""
    if question is not None and len(question) > MAX_QUESTION_CHARS:
        raise ListenError(f"--question is longer than {MAX_QUESTION_CHARS} characters", limit=True)
    wav, secs = prepare(path)
    est = estimate_usd(secs, question)
    try:
        key = costs.load_key("openrouter")
    except costs.CostError as e:
        raise ListenError(str(e))
    if not key:
        raise ListenError("no OPENROUTER_API_KEY in the environment or .env")
    with contextlib.redirect_stdout(log):
        ok, _ = costs.preflight("openrouter", est, "usd", allow_unknown_balance, key=key)
    if not ok:
        raise ListenError("balance preflight refused; nothing was sent")
    body = build_body(wav, question)
    try:
        result = post(body, key)
    except ListenError as e:
        _ledger(path, None, "failed", f"{_redact(e, key)[:200]}; not retried; check {ACTIVITY_URL} "
                                      f"for whether it was billed")
        raise ListenError(f"{_redact(e, key)}. Not retried. To see whether it was billed, check {ACTIVITY_URL} "
                          f"or run: costs.py balance", status=e.status)
    cost, source = reported_cost(result)
    if cost is None:
        cost, source = est, "estimate (upper bound), not reported by OpenRouter"
    text = output_text(result)
    obj = parse_reply(text) if text else None
    meta = {"model": MODEL, "audio_seconds": round(secs, 3), "cost_usd": cost, "cost_source": source,
            "usage": usage_counts(result)}
    if obj is None:
        notes = dict(parsed=False, raw=clip(text, MAX_RAW), **meta)
        if isinstance(result, dict) and result.get("status") not in (None, "completed"):
            notes["response_status"] = clip(result.get("status"), 40)
    else:
        notes = dict(parsed=True, **normalise(obj, question), **meta)
    _ledger(path, cost, "ok", f"seconds={secs:.2f}; cost {source}" + ("" if obj is not None else "; reply not JSON"))
    return notes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", help="local audio file (wav, mp3, m4a, aac, ...)")
    ap.add_argument("--question", help="one question about the sound, answered in 'answer'")
    ap.add_argument("--out", help="also write the notes to this file (refuses to overwrite)")
    ap.add_argument("--dry-run", action="store_true", help="check the file and print the estimate; send nothing")
    ap.add_argument("--allow-unknown-balance", action="store_true",
                    help="go ahead when the OpenRouter balance cannot be read")
    a = ap.parse_args(argv)
    if a.out and os.path.lexists(a.out):
        print(json.dumps({"error": f"{a.out} already exists; not overwriting it"}))
        return 2
    if a.out and not a.dry_run:
        try:
            costs.prepare_output(a.out)
        except costs.CostError as e:
            print(json.dumps({"error": str(e)}))
            return 2
    if a.question is not None and len(a.question) > MAX_QUESTION_CHARS:
        print(json.dumps({"error": f"--question is longer than {MAX_QUESTION_CHARS} characters"}))
        return 2
    if a.dry_run:
        try:
            _, secs = prepare(a.file)
        except ListenError as e:
            print(json.dumps({"error": str(e), "sent": False}))
            return 2
        print(json.dumps({"dry_run": True, "sent": False, "model": MODEL, "audio_seconds": round(secs, 3),
                          "estimated_cost_usd_at_most": estimate_usd(secs, a.question),
                          "pricing": {"prompt_per_token": PRICE_PROMPT, "completion_per_token": PRICE_COMPLETION,
                                      "audio_tokens_per_s_assumed": AUDIO_TOKENS_PER_S,
                                      "max_output_tokens": MAX_OUTPUT_TOKENS}}))
        return 0
    try:
        notes = listen_file(a.file, a.question, a.allow_unknown_balance)
    except ListenError as e:
        print(json.dumps({"error": str(e), "status": e.status, "refused_before_sending": e.limit}))
        return 2 if e.limit else 1
    text = json.dumps(notes, indent=1)
    print(text)
    if a.out:
        used = costs.write_unused(a.out, (text + "\n").encode("utf-8"))
        if used != a.out:
            print(f"{a.out} was taken meanwhile; notes saved as {used}", file=sys.stderr)
    return 0 if notes.get("parsed") else 3


if __name__ == "__main__":
    sys.exit(main())
